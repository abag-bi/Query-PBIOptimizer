"""Service-level objectives (obiettivi di servizio): rules evaluated on the monitor's own history. Rules only, no Claude."""
from __future__ import annotations

import time
from datetime import datetime

from .storage import Storage

DEFAULTS = [
    {"id": "jobs_ok", "name": "Job riusciti", "type": "job_success", "params": {"target": 98, "days": 30}},
    {"id": "no_block", "name": "Nessun blocco sopra i 2 minuti in orario d'ufficio", "type": "no_block_over",
     "params": {"seconds": 120, "from_h": 8, "to_h": 19, "target": 95, "days": 30}},
    {"id": "backup", "name": "Backup full entro 24 ore", "type": "backup_full", "params": {"hours": 24}},
    {"id": "deadlock", "name": "Deadlock sotto i 3 al giorno", "type": "deadlocks_per_day", "params": {"max": 3, "days": 7}},
]
TYPES = {"job_end_by", "no_block_over", "job_success", "backup_full", "deadlocks_per_day"}


def load(db: Storage) -> tuple[list[dict], bool]:
    v = db.get_kv("slos")
    return (v, False) if isinstance(v, list) else (DEFAULTS, True)


def save(db: Storage, items: list[dict]) -> list[dict]:
    clean = []
    for i, it in enumerate(items[:30]):
        t = str(it.get("type") or "")
        if t not in TYPES:
            continue
        clean.append({"id": str(it.get("id") or f"slo{i}")[:40], "name": str(it.get("name") or t)[:120], "type": t,
                      "params": {k: v for k, v in (it.get("params") or {}).items() if isinstance(v, (int, float, str))}})
    db.set_kv("slos", clean)
    return clean


def _state(pct: float | None, target: float) -> str:
    if pct is None:
        return "nd"
    return "ok" if pct >= target else "risk" if pct >= target - 5 else "miss"


def evaluate_one(db: Storage, s: dict, now: float | None = None) -> dict:
    now = now or time.time()
    p, t = s.get("params") or {}, s["type"]
    out = {"id": s["id"], "name": s["name"], "type": t, "params": p, "state": "nd", "value": None, "target": None, "note": ""}
    days = int(p.get("days", 30))
    since = now - days * 86400
    try:
        if t == "job_success":
            r = db.query("SELECT COUNT(*) n, SUM(status=1) ok FROM job_runs WHERE run_start >= ?", (since,))[0]
            if r["n"]:
                pct = 100.0 * (r["ok"] or 0) / r["n"]
                tg = float(p.get("target", 98))
                out.update(value=round(pct, 1), target=tg, state=_state(pct, tg), note=f"{r['n'] - (r['ok'] or 0)} fallimenti su {r['n']} esecuzioni in {days} giorni")
        elif t == "job_end_by":
            job, hh = str(p.get("job", "")), str(p.get("time", "06:00"))
            lim = int(hh[:2]) * 60 + int(hh[3:5])
            by_day: dict[str, int] = {}
            for r in db.query("SELECT run_end FROM job_runs WHERE job=? AND run_end >= ? AND status=1", (job, since)):
                d = datetime.fromtimestamp(r["run_end"])
                k = d.strftime("%Y-%m-%d")
                by_day[k] = max(by_day.get(k, 0), d.hour * 60 + d.minute)
            if by_day:
                okd = sum(1 for m in by_day.values() if m <= lim)
                pct, tg = 100.0 * okd / len(by_day), float(p.get("target", 95))
                late = [m for m in by_day.values() if m > lim]
                out.update(value=round(pct, 1), target=tg, state=_state(pct, tg), note=f"rispettato {okd} giorni su {len(by_day)}" + (f", ultimo ritardo {max(late) - lim} min" if late else ""))
        elif t == "no_block_over":
            sec, a, b = float(p.get("seconds", 120)), int(p.get("from_h", 8)), int(p.get("to_h", 19))
            rows = db.query("SELECT first_seen, max_wait_ms FROM blocking_events WHERE first_seen >= ?", (since,))
            bad_days = set()
            for r in rows:
                d = datetime.fromtimestamp(r["first_seen"])
                if d.weekday() < 5 and a <= d.hour < b and (r["max_wait_ms"] or 0) / 1000 >= sec:
                    bad_days.add(d.strftime("%Y-%m-%d"))
            workdays = max(1, sum(1 for i in range(days) if datetime.fromtimestamp(now - i * 86400).weekday() < 5))
            pct, tg = 100.0 * (workdays - len(bad_days)) / workdays, float(p.get("target", 95))
            out.update(value=round(pct, 1), target=tg, state=_state(pct, tg), note=f"{len(bad_days)} giorni lavorativi con blocchi lunghi su {workdays}")
        elif t == "backup_full":
            m = db.get_kv("maintenance") or {}
            hrs = float(p.get("hours", 24))
            if m.get("ts"):
                bad = []
                for d in m.get("databases") or []:
                    lf = d.get("last_full")
                    if not lf:
                        bad.append(d["db"] + " (mai)")
                        continue
                    try:
                        age = (now - datetime.fromisoformat(str(lf).replace(" ", "T")).timestamp()) / 3600
                    except ValueError:
                        continue
                    if age > hrs:
                        bad.append(f"{d['db']} ({age / 24:.0f} g)")
                out.update(value=len(bad), target=0, state="ok" if not bad else "miss", note=("tutti i database hanno un full recente" if not bad else "senza full recente: " + ", ".join(bad[:4])))
        elif t == "deadlocks_per_day":
            n = db.query("SELECT COUNT(*) c FROM deadlocks WHERE seen_ts >= ?", (since,))[0]["c"]
            per = n / max(1, days)
            mx = float(p.get("max", 3))
            out.update(value=round(per, 1), target=mx, state="ok" if per <= mx else "miss", note=f"{n} deadlock in {days} giorni")
    except Exception as e:  # noqa: BLE001
        out["note"] = f"non valutabile: {type(e).__name__}"
    return out


def evaluate(db: Storage, now: float | None = None) -> dict:
    items, default = load(db)
    res = [evaluate_one(db, s, now) for s in items]
    return {"default": default, "items": res, "ts": now or time.time()}
