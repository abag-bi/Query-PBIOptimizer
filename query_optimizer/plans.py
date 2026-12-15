"""Execution plans and indexes: why a query got slower, which indexes are unused/redundant/missing. Read-only; every suggestion is
text to review (a script to copy), never executed by the monitor.

* plan regressions come from Query Store (querystore.py); here the slow and the best plan are compared operator by operator
* unused indexes (no seeks/scans/lookups since the last restart, but still maintained on every write) and redundant indexes
  (their key is the leading part of another index on the same table) per database, from the DMVs"""
from __future__ import annotations

import time

from . import plan_analysis

INDEX_SQL = """
SET NOCOUNT ON;
SELECT DB_NAME() AS db, s.name + '.' + o.name AS tbl, i.name AS idx, i.index_id,
       CONVERT(float, SUM(ps.used_page_count) * 8 / 1024.0) AS size_mb,
       CONVERT(bigint, ISNULL(MAX(us.user_seeks + us.user_scans + us.user_lookups), 0)) AS reads,
       CONVERT(bigint, ISNULL(MAX(us.user_updates), 0)) AS updates,
       (SELECT STRING_AGG(c.name, ',') WITHIN GROUP (ORDER BY ic.key_ordinal) FROM sys.index_columns ic
         JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
         WHERE ic.object_id = i.object_id AND ic.index_id = i.index_id AND ic.is_included_column = 0) AS keycols,
       i.is_unique, i.is_primary_key
FROM sys.indexes i
JOIN sys.objects o ON o.object_id = i.object_id AND o.type = 'U' AND o.is_ms_shipped = 0
JOIN sys.schemas s ON s.schema_id = o.schema_id
JOIN sys.dm_db_partition_stats ps ON ps.object_id = i.object_id AND ps.index_id = i.index_id
LEFT JOIN sys.dm_db_index_usage_stats us ON us.object_id = i.object_id AND us.index_id = i.index_id AND us.database_id = DB_ID()
WHERE i.type_desc = 'NONCLUSTERED' AND i.is_disabled = 0 AND i.is_unique_constraint = 0
GROUP BY s.name, o.name, i.name, i.index_id, i.object_id, i.is_unique, i.is_primary_key
HAVING SUM(ps.used_page_count) * 8 / 1024.0 >= 20;
"""
UPTIME_SQL = "SELECT DATEDIFF(hour, sqlserver_start_time, GETDATE()) / 24.0 AS days FROM sys.dm_os_sys_info"
MIN_UPTIME_DAYS = 7      # the usage counters reset at every restart: below this the 'unused' verdict is not reliable


def analyze_indexes(rows: list[dict], uptime_days: float | None) -> dict:
    """Pure function over the rows of INDEX_SQL (all databases): unused and redundant indexes with a review script."""
    reliable = uptime_days is not None and uptime_days >= MIN_UPTIME_DAYS
    unused, redundant = [], []
    by_tbl: dict[tuple, list[dict]] = {}
    for r in rows:
        by_tbl.setdefault((r["db"], r["tbl"]), []).append(r)
        if reliable and not r["reads"] and not r.get("is_unique") and not r.get("is_primary_key"):
            unused.append({**r, "script": f"-- verifica prima che nessuna query/hint lo usi\nDROP INDEX [{r['idx']}] ON {r['tbl']};   -- {r['db']}"})
    for (db, tbl), idxs in by_tbl.items():
        for a in idxs:
            for b in idxs:
                if a is b or not a.get("keycols") or not b.get("keycols") or a.get("is_unique"):
                    continue
                ak, bk = a["keycols"], b["keycols"]
                if ak == bk and a["index_id"] > b["index_id"] or (len(bk) > len(ak) and bk.startswith(ak + ",")):
                    redundant.append({**a, "covered_by": b["idx"], "script": f"-- {a['idx']} ({ak}) è coperto da {b['idx']} ({bk})\nDROP INDEX [{a['idx']}] ON {tbl};   -- {db}"})
                    break
    unused.sort(key=lambda x: -(x["size_mb"] or 0))
    redundant.sort(key=lambda x: -(x["size_mb"] or 0))
    return {"reliable": reliable, "uptime_days": uptime_days, "unused": unused[:40], "redundant": redundant[:40],
            "unused_mb": round(sum(x["size_mb"] or 0 for x in unused), 1), "redundant_mb": round(sum(x["size_mb"] or 0 for x in redundant), 1)}


def collect(conn, databases: list[str], max_dbs: int = 30) -> dict:
    out: dict = {"ts": time.time(), "errors": {}}
    cur = conn.cursor()
    rows: list[dict] = []
    uptime = None
    try:
        cur.execute(UPTIME_SQL)
        uptime = float(cur.fetchone()[0])
    except Exception as e:  # noqa: BLE001
        out["errors"]["uptime"] = f"{type(e).__name__}: {str(e)[:120]}"
    for db in databases[:max_dbs]:
        try:
            cur.execute(f"USE [{db.replace(']', ']]')}]")
            cur.execute(INDEX_SQL)
            cols = [c[0] for c in cur.description]
            rows += [dict(zip(cols, r)) for r in cur.fetchall()]
        except Exception as e:  # noqa: BLE001
            out["errors"][db] = f"{type(e).__name__}: {str(e)[:120]}"
    out.update(analyze_indexes(rows, uptime))
    return out


def demo() -> dict:
    rows = [{"db": "Amilon_Analisi", "tbl": "dbo.Vendite", "idx": "IX_Vendite_Old", "index_id": 5, "size_mb": 4200.0, "reads": 0, "updates": 91000, "keycols": "Cliente", "is_unique": 0, "is_primary_key": 0},
            {"db": "Amilon_Analisi", "tbl": "dbo.Vendite", "idx": "IX_Vendite_Cliente_Data", "index_id": 6, "size_mb": 5100.0, "reads": 4400, "updates": 91000, "keycols": "Cliente,Data", "is_unique": 0, "is_primary_key": 0},
            {"db": "Amilon_DW_v4_0", "tbl": "dbo.FactVoucher", "idx": "IX_Fact_Tmp", "index_id": 3, "size_mb": 900.0, "reads": 0, "updates": 5000, "keycols": "DataId", "is_unique": 0, "is_primary_key": 0}]
    return {"ts": time.time(), "errors": {}, **analyze_indexes(rows, 40.0)}


# ------------------------------------------------------------------ plan comparison
def _first(summary: dict) -> dict:
    sts = summary.get("statements") or [{}]
    return max(sts, key=lambda s: s.get("subtree_cost") or 0)


def diff_plans(slow_xml: str, best_xml: str) -> dict:
    """What changed between the slow plan and the best one, in plain words (Italian)."""
    a, b = _first(plan_analysis.summarize_plan(slow_xml)), _first(plan_analysis.summarize_plan(best_xml))
    notes: list[str] = []
    ca, cb = a.get("subtree_cost") or 0, b.get("subtree_cost") or 0
    if ca and cb and (ca / cb >= 1.5 or cb / ca >= 1.5):
        notes.append(f"costo stimato {ca:.1f} (lento) contro {cb:.1f} (migliore)")
    sa = {s["object"] for s in a.get("scans", []) if s.get("object")}
    sb = {s["object"] for s in b.get("scans", []) if s.get("object")}
    if sa - sb:
        notes.append("il piano lento fa scansioni complete su: " + ", ".join(sorted(sa - sb)) + " (il migliore no)")
    ops_a = {o["op"] for o in a.get("operators_by_cost", [])}
    ops_b = {o["op"] for o in b.get("operators_by_cost", [])}
    if ops_a - ops_b:
        notes.append("operatori solo nel piano lento: " + ", ".join(sorted(ops_a - ops_b)))
    if ops_b - ops_a:
        notes.append("operatori solo nel piano migliore: " + ", ".join(sorted(ops_b - ops_a)))
    if a.get("dop") != b.get("dop"):
        notes.append(f"parallelismo diverso: DOP {a.get('dop') or 1} (lento) contro {b.get('dop') or 1}")
    for w in sorted(set(a.get("warnings", [])) - set(b.get("warnings", []))):
        notes.append(f"avviso solo nel piano lento: {w}")
    ga, gb = (a.get("memory_grant_kb") or {}), (b.get("memory_grant_kb") or {})
    try:
        if int(ga.get("GrantedMemory") or 0) > 3 * max(int(gb.get("GrantedMemory") or 0), 1024):
            notes.append(f"concessione di memoria molto più alta nel piano lento ({int(ga['GrantedMemory']) // 1024} MB contro {int(gb.get('GrantedMemory') or 0) // 1024} MB)")
    except (TypeError, ValueError):
        pass
    if a.get("missing_indexes"):
        m = a["missing_indexes"][0]
        notes.append(f"il piano lento segnala un indice mancante su {m['table']} (impatto {m['impact_pct']:.0f}%)")
    return {"notes": notes or ["i due piani hanno la stessa forma: la differenza può dipendere da parametri/statistiche (prova ad aggiornare le statistiche)."],
            "slow": {"cost": ca, "scans": sorted(sa), "dop": a.get("dop")}, "best": {"cost": cb, "scans": sorted(sb), "dop": b.get("dop")}}


def findings(ix: dict | None) -> list[dict]:
    ix = ix or {}
    out = []
    if ix.get("reliable") and ix.get("unused") and ix.get("unused_mb", 0) >= 1024:
        out.append({"kind": "maintenance", "severity": "info", "key": "maint:unusedidx",
                    "message": f"{len(ix['unused'])} indici mai usati dall'ultimo riavvio ({ix['unused_mb'] / 1024:.1f} GB) ma aggiornati a ogni scrittura: valuta di eliminarli (Analisi → Piani e indici)",
                    "details": {"top": ix["unused"][:5]}})
    return out
