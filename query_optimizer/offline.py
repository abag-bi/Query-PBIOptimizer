"""v9.5 «Mentre QOA era spento»: quando la raccolta riparte dopo una pausa (PC spento o sospeso, server non raggiungibile) ricostruisce
cosa è successo: job (msdb), query lente (Query Store), refresh Power BI, deadlock. Un solo riepilogo, anche sul telefono.
I blocchi di quel periodo non si possono ricostruire (SQL Server non ne tiene lo storico) e il riepilogo lo dice."""
from __future__ import annotations

import time
from datetime import datetime, timezone

from .storage import Storage


def gap(prev: float | None, now: float, min_minutes: int) -> bool:
    return bool(min_minutes and prev and now - prev >= min_minutes * 60)


def _hm(ts: float, now: float) -> str:
    fmt = "%H:%M" if time.localtime(ts)[:3] == time.localtime(now)[:3] else "%d/%m alle %H:%M"
    return time.strftime(fmt, time.localtime(ts))


def dur(s: float) -> str:
    s = max(0, s or 0)
    if s < 90:
        return f"{s:.0f} s"
    if s < 5400:
        return f"{s / 60:.0f} min"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h".replace(".", ",").replace(",0 h", " h")
    return f"{s / 86400:.0f} giorni"


def _names(xs: list[str], n: int = 3) -> str:
    return ", ".join(xs[:n]) + (f" e altri {len(xs) - n}" if len(xs) > n else "")


def _pbi(db: Storage, t0: float, t1: float) -> dict | None:
    try:
        mon = {r["dataset_id"]: r["dataset_name"] for r in db.query("SELECT dataset_id, dataset_name FROM pbi_datasets WHERE monitored=1")}
        if not mon:
            return None
        rows = [r for r in db.query("SELECT dataset_id, status, start_ts, error_message FROM pbi_refreshes WHERE COALESCE(end_ts,start_ts) >= ? AND start_ts <= ? ORDER BY start_ts",
                                    (t0, t1)) if r["dataset_id"] in mon]
    except Exception:  # noqa: BLE001  (sezione Power BI mai usata: le tabelle non ci sono)
        return None
    last = {r["dataset_id"]: r["status"] for r in rows if r["status"] != "Unknown"}
    failed = [{"recovered": last.get(r["dataset_id"]) == "Completed", "dataset": mon[r["dataset_id"]], "dataset_id": r["dataset_id"], "ts": r["start_ts"], "error": (r["error_message"] or "")[:240]}
              for r in rows if r["status"] in ("Failed", "Disabled")]
    return {"ok": sum(1 for r in rows if r["status"] == "Completed"), "failed": failed}


def _deadlocks(db: Storage, t0: float, t1: float) -> list[dict]:
    out = []
    for r in db.query("SELECT key, ts, summary FROM deadlocks"):
        try:
            t = datetime.fromisoformat(str(r["ts"])[:26].rstrip("Z")).replace(tzinfo=timezone.utc).timestamp()   # system_health è in UTC
        except ValueError:
            continue
        if t0 <= t <= t1:
            out.append({"key": r["key"], "ts": t, "summary": r["summary"]})
    return out


def build(db: Storage, t0: float, t1: float, queries: dict | None = None, now: float | None = None, jobs_ok: bool = True) -> dict:
    now = now or time.time()
    runs = db.query("SELECT job, run_start, run_end, dur_s, status, message FROM job_runs WHERE run_end >= ? AND run_start <= ? ORDER BY run_start", (t0, t1))
    base = {r["job"]: r["median_s"] for r in db.query("SELECT job, median_s FROM job_baselines")}
    failed: dict[str, dict] = {}
    for r in runs:
        if r["status"] == 0:
            f = failed.setdefault(r["job"], {"job": r["job"], "n": 0})
            f.update(n=f["n"] + 1, ts=r["run_start"], message=(r["message"] or "")[:240])
    ok_after = {r["job"]: r["run_start"] for r in runs if r["status"] == 1}
    for f in failed.values():
        f["recovered"] = ok_after.get(f["job"], 0) > f["ts"]       # poi è riuscito: meno urgente
    slow = {}
    for r in runs:
        m = base.get(r["job"])
        if r["status"] == 1 and m and r["dur_s"] > 1.5 * m and r["dur_s"] - m >= 300:
            if r["job"] not in slow or r["dur_s"] > slow[r["job"]]["dur_s"]:
                slow[r["job"]] = {"job": r["job"], "ts": r["run_start"], "dur_s": r["dur_s"], "median_s": m}
    qs = (queries or {}).get("rows") or []
    pbi, dl = _pbi(db, t0, t1), _deadlocks(db, t0, t1)
    fl = sorted(failed.values(), key=lambda f: (f["recovered"], -f["ts"]))
    sl = sorted(slow.values(), key=lambda s: -(s["dur_s"] - s["median_s"]))
    b = []
    if runs:
        b.append(f"{len(runs)} {'esecuzione' if len(runs) == 1 else 'esecuzioni'} di job" + (", nessuna fallita." if not fl else "."))
    elif jobs_ok:
        b.append("Nessun job eseguito.")
    todo = [f for f in fl if not f["recovered"]]
    if todo:
        b.append(f"{'Fallito e non ancora riuscito' if len(todo) == 1 else 'Falliti e non ancora riusciti'}: {_names([f['job'] for f in todo])}.")
    done = [f for f in fl if f["recovered"]]
    if done:
        b.append(f"{'Fallito ma poi riuscito' if len(done) == 1 else 'Falliti ma poi riusciti'}: {_names([f['job'] for f in done])}.")
    if sl:
        b.append("Più lenti del solito: " + _names([f"{s['job']} ({dur(s['dur_s'])} invece di {dur(s['median_s'])})" for s in sl]) + ".")
    if qs:
        q = qs[0]
        b.append(("Una query lenta: " if len(qs) == 1 else f"{len(qs)} query lente, la più pesante ") + f"{q.get('obj') or 'query ' + str(q.get('query_id'))} su {q['db']} (fino a {dur((q.get('max_ms') or 0) / 1000)}).")
    pf = sorted({f["dataset"] for f in (pbi or {}).get("failed", []) if not f["recovered"]})
    pr = sorted({f["dataset"] for f in (pbi or {}).get("failed", []) if f["recovered"]})
    if pf or pr:
        b.append("Power BI: " + "; ".join(x for x in (f"refresh fallito e non ancora riuscito per {_names(pf)}" if pf else "", f"fallito ma poi riuscito per {_names(pr)}" if pr else "") if x) + ".")
    elif pbi and pbi["ok"]:
        b.append(f"Power BI: {pbi['ok']} refresh riusciti, nessun fallimento.")
    if dl:
        b.append(f"{len(dl)} deadlock.")
    limits = ["I blocchi di quel periodo non si possono ricostruire: SQL Server non ne tiene lo storico."]
    if not jobs_ok:
        limits.append("Lo storico dei job non è ancora arrivato da SQL Server.")
    if queries is None or not queries.get("known", True):
        limits.append("Le query lente non sono disponibili: non ho potuto leggere Query Store.")
    elif not queries.get("enabled"):
        limits.append("Le query lente non sono disponibili: Query Store è spento sui database.")
    level = "warn" if (todo or pf) else "info" if (sl or qs or dl or done or pr) else "ok"
    return {"id": int(t0), "t0": t0, "t1": t1, "built": now, "level": level, "title": f"Mentre QOA era spento ({dur(t1 - t0)}, dalle {_hm(t0, now)} alle {_hm(t1, now)})"
            if time.localtime(t0)[:3] == time.localtime(now)[:3] else f"Mentre QOA era spento ({dur(t1 - t0)}, dal {_hm(t0, now)})",
            "bullets": b, "limits": limits, "jobs_n": len(runs), "failed": fl, "slow": sl[:10], "queries": qs[:10], "pbi": pbi, "deadlocks": dl[:20], "seen": False}


def current(db: Storage, now: float | None = None) -> dict | None:
    """Il riepilogo da mostrare: l'ultimo, finché non viene segnato «visto» o non passano 3 giorni."""
    r = db.get_kv("offline_recap")
    return r if r and not r.get("seen") and (now or time.time()) - r["built"] < 3 * 86400 else None


def ack(db: Storage) -> bool:
    r = db.get_kv("offline_recap")
    if not r:
        return False
    r["seen"] = True
    db.set_kv("offline_recap", r)
    return True


def push_payload(r: dict, server: str) -> dict:
    return {"title": f"{server}: mentre QOA era spento", "body": " ".join(r["bullets"])[:240], "tag": "qoa-offline", "kind": "offline",
            "severity": "warning" if r["level"] == "warn" else "info", "url": "/sql#stato", "murl": "/m/"}
