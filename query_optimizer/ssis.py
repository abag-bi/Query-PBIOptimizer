"""SSIS support (optional): job steps of type SSIS and, if the SSISDB catalog exists on the server, package executions,
slowest components and errors. Without SSISDB (or without permission) everything degrades to 'not available' with the reason."""
from __future__ import annotations

import re
import statistics
import time

PROBE_SQL = "SET NOCOUNT ON; SELECT DB_ID('SSISDB') AS id;"
EXEC_SQL = """
SET NOCOUNT ON;
SELECT TOP 5000 e.execution_id, e.folder_name, e.project_name, e.package_name, e.status,
       CONVERT(varchar(19), e.start_time, 120) AS start_time,
       DATEDIFF(second, e.start_time, ISNULL(e.end_time, SYSDATETIMEOFFSET())) AS dur_s
FROM SSISDB.catalog.executions e
WHERE e.start_time >= DATEADD(day, -{days}, SYSDATETIMEOFFSET()) ORDER BY e.execution_id DESC;
"""
COMPONENTS_SQL = """
SET NOCOUNT ON;
SELECT TOP 40 e.package_name, s.execution_path, COUNT(*) AS runs, AVG(CONVERT(float, s.execution_duration)) / 1000.0 AS avg_s,
       MAX(s.execution_duration) / 1000.0 AS max_s, SUM(CONVERT(float, s.execution_duration)) / 1000.0 AS total_s
FROM SSISDB.catalog.executable_statistics s JOIN SSISDB.catalog.executions e ON e.execution_id = s.execution_id
WHERE e.start_time >= DATEADD(day, -{days}, SYSDATETIMEOFFSET())
GROUP BY e.package_name, s.execution_path ORDER BY SUM(CONVERT(float, s.execution_duration)) DESC;
"""
ERRORS_SQL = """
SET NOCOUNT ON;
SELECT TOP 40 em.operation_id AS execution_id, em.package_name, em.message_source_name AS source, LEFT(em.message, 400) AS message,
       CONVERT(varchar(19), em.message_time, 120) AS t
FROM SSISDB.catalog.event_messages em
WHERE em.message_type = 120 AND em.message_time >= DATEADD(day, -{days}, SYSDATETIMEOFFSET()) ORDER BY em.event_message_id DESC;
"""
STATUS = {1: "creata", 2: "in corso", 3: "annullata", 4: "fallita", 5: "in sospeso", 6: "terminata in modo imprevisto", 7: "ok", 8: "in arresto", 9: "completata"}
_PKG = re.compile(r"([\w\-. ]+?)\.dtsx", re.I)


def packages_in(command: str | None) -> list[str]:
    out = []
    for m in _PKG.finditer((command or "").replace('\\"', '"')):
        name = m.group(1).split("\\")[-1].split("/")[-1].strip(' "')
        if name and name + ".dtsx" not in out:
            out.append(name + ".dtsx")
    return out


def collect(src, days: int = 30) -> dict:
    """`src` = SqlServerSource. Returns the dict stored in kv 'ssis'."""
    out: dict = {"ts": time.time(), "available": False, "reason": "", "packages": {}, "components": [], "errors": []}
    try:
        probe = src.run_one(PROBE_SQL)
    except Exception as e:  # noqa: BLE001
        out["reason"] = f"{type(e).__name__}: {str(e)[:160]}"
        return out
    if not probe or probe[0].get("id") is None:
        out["reason"] = "il catalogo SSISDB non esiste su questo server (i pacchetti, se ci sono, girano da file o da msdb)"
        return out
    try:
        rows = src.run_one(EXEC_SQL.format(days=days))
        comps = src.run_one(COMPONENTS_SQL.format(days=min(days, 14)))
        errs = src.run_one(ERRORS_SQL.format(days=min(days, 14)))
    except Exception as e:  # noqa: BLE001
        out["reason"] = f"SSISDB presente ma non leggibile (permessi?): {type(e).__name__}: {str(e)[:160]}"
        return out
    out["available"] = True
    out["packages"] = summarize(rows, comps, errs)
    out["components"] = comps[:20]
    out["errors"] = errs[:20]
    return out


def summarize(rows: list[dict], comps: list[dict], errs: list[dict]) -> dict:
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["package_name"], []).append(r)
    res = {}
    for pkg, rs in by.items():
        ok = [r["dur_s"] for r in rs if r["status"] == 7]
        fails = [r for r in rs if r["status"] in (4, 6)]
        top = [c for c in comps if c["package_name"] == pkg][:3]
        tot = sum(c["total_s"] for c in comps if c["package_name"] == pkg) or 1
        res[pkg] = {"folder": rs[0].get("folder_name"), "project": rs[0].get("project_name"), "runs": len(rs), "failed": len(fails),
                    "median_s": statistics.median(ok) if ok else None, "max_s": max(ok) if ok else None, "last_start": rs[0]["start_time"],
                    "last_status": STATUS.get(rs[0]["status"], str(rs[0]["status"])),
                    "top_components": [{"path": c["execution_path"], "avg_s": c["avg_s"], "share": c["total_s"] / tot} for c in top],
                    "last_errors": [e for e in errs if e["package_name"] == pkg][:3]}
    return res


def demo() -> dict:
    return {"ts": time.time(), "available": True, "reason": "", "components": [], "errors": [],
            "packages": {"Carica_Voucher.dtsx": {"folder": "DW", "project": "Caricamenti", "runs": 30, "failed": 3, "median_s": 1500, "max_s": 2900,
                                                  "last_start": "2026-12-01 02:00:05", "last_status": "ok",
                                                  "top_components": [{"path": "\\Carica_Voucher\\Data Flow Task\\OLE DB Destination", "avg_s": 1100, "share": 0.74}],
                                                  "last_errors": [{"execution_id": 1, "package_name": "Carica_Voucher.dtsx", "source": "OLE DB Source",
                                                                   "message": "Timeout scaduto", "t": "2026-11-28 02:31:00"}]}}}


def job_view(ssis: dict | None, packages: list[str]) -> dict:
    s = ssis or {}
    return {"available": bool(s.get("available")), "reason": s.get("reason") or ("" if s else "ancora nessuna lettura"),
            "packages": {p: s.get("packages", {}).get(p) for p in packages}}


def recs(job: str, view: dict) -> list[dict]:
    out = []
    for p, st in (view.get("packages") or {}).items():
        if not st:
            continue
        if st["runs"] and st["failed"] / st["runs"] >= 0.2 and st["failed"] >= 2:
            e = (st.get("last_errors") or [{}])[0]
            out.append({"job": job, "kind": "ssis_failures", "severity": "warning", "saving_min_week": None, "sql": None, "evidence": {"package": p},
                        "title": f"Il pacchetto SSIS {p} fallisce {st['failed']} volte su {st['runs']}",
                        "why": f"Ultimo errore{(' in «' + e['source'] + '»') if e.get('source') else ''}: {(e.get('message') or '')[:300]}",
                        "action": "Correggi la causa nel componente indicato (connessione, timeout, schema) e verifica i log in SSISDB."})
        tc = (st.get("top_components") or [None])[0]
        if tc and tc["share"] >= 0.5 and (st.get("median_s") or 0) >= 300:
            out.append({"job": job, "kind": "ssis_slow", "severity": "info", "saving_min_week": None, "sql": None, "evidence": {"package": p},
                        "title": f"In {p} il {tc['share']:.0%} del tempo è in un solo componente",
                        "why": f"{tc['path']} (media {tc['avg_s'] / 60:.0f} min per esecuzione).",
                        "action": "Controlla la query sorgente/destinazione di quel componente (indici, commit a lotti, fast load) o il parallelismo del flusso."})
    return out
