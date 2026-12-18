"""v9.2: job in arrivo nelle prossime ore, per la colonna «Prossime ore» dello Stato di salute.

Usa il next_run di msdb quando c'è; altrimenti lo stima dall'orario della pianificazione
(giornaliera o settimanale, con eventuale ripetizione ogni N minuti/ore). Solo lettura."""
from __future__ import annotations

import time
from datetime import datetime, timedelta

from . import job_history
from .storage import Storage


def _hm(s: str | None) -> tuple[int, int]:
    try:
        h, m = (s or "00:00").split(":")[:2]
        return int(h), int(m)
    except ValueError:
        return 0, 0


def _occurrences(sch: dict, t0: float, t1: float) -> list[float]:
    """Avvii stimati di una pianificazione tra t0 e t1 (epoch)."""
    ft = int(sch.get("freq_type") or 0)
    if ft not in (4, 8):          # solo giornaliere e settimanali: le altre non si stimano
        return []
    sh, sm = _hm(sch.get("start"))
    eh, em = _hm(sch.get("end") or "23:59")
    st = int(sch.get("subday_type") or 1)
    si = max(1, int(sch.get("subday_interval") or 1))
    step = {2: si, 4: si * 60, 8: si * 3600}.get(st)   # 2 = secondi, 4 = minuti, 8 = ore (msdb)
    out: list[float] = []
    day = datetime.fromtimestamp(t0).replace(hour=0, minute=0, second=0, microsecond=0)
    while day.timestamp() <= t1:
        first = day.replace(hour=sh, minute=sm)
        last = day.replace(hour=min(eh, 23), minute=min(em, 59))
        if st == 1 or not step:
            ts = [first.timestamp()]
        else:
            ts, x = [], first
            while x <= last and len(ts) < 2000:
                ts.append(x.timestamp())
                x += timedelta(seconds=step)
        out += [t for t in ts if t0 <= t <= t1]
        day += timedelta(days=1)
    return out


def upcoming(db: Storage, hours: float = 6, limit: int = 12, now: float | None = None) -> list[dict]:
    now = now or time.time()
    end = now + hours * 3600
    out = []
    for name, d in (job_history.definitions(db) or {}).items():
        for s in d.get("schedules") or []:
            if not s.get("enabled", True):
                continue
            nxt = s.get("next_run")
            if nxt and now <= nxt <= end:
                out.append({"job": name, "start": nxt, "schedule": s.get("text") or s.get("name"), "estimated": False})
                continue
            if nxt:
                continue
            occ = _occurrences(s, now, end)
            if occ:
                out.append({"job": name, "start": occ[0], "schedule": s.get("text") or s.get("name"), "estimated": True})
    out.sort(key=lambda x: x["start"])
    seen, res = set(), []
    for x in out:
        if x["job"] in seen:
            continue
        seen.add(x["job"])
        res.append(x)
    return res[:limit]
