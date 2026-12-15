"""Forecast for the jobs running right now: estimated end time, deadline risk, jobs that will start on top of them,
and a proposed remedy (always a proposal: nothing is executed without the user's explicit confirmation)."""
from __future__ import annotations

import time
from datetime import datetime, timedelta

from . import baselines, eta as _eta, job_history
from .storage import Storage


def _parse(ts) -> float | None:
    try:
        return datetime.fromisoformat(str(ts)[:19].replace("T", " ")).timestamp()
    except ValueError:
        return None


def _hhmm(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M")


def _deadline(spec: str | None, start: float) -> float | None:
    """'06:30' -> the first 06:30 after the run started."""
    try:
        h, m = (int(x) for x in str(spec).split(":"))
    except (TypeError, ValueError):
        return None
    d = datetime.fromtimestamp(start).replace(hour=h, minute=m, second=0, microsecond=0)
    if d.timestamp() <= start:
        d += timedelta(days=1)
    return d.timestamp()


def _free_start_after(db: Storage, t: float) -> str:
    """First quiet hour (from the weekday load profile) that starts at least 10 minutes after `t`."""
    try:
        from . import job_analysis as ja
        free = set(ja.load_profile(db)["free_hours"])
    except Exception:  # noqa: BLE001
        free = set()
    base = datetime.fromtimestamp(t + 600)
    for k in range(0, 24):
        c = (base + timedelta(hours=k)).replace(minute=0, second=0, microsecond=0)
        if c.timestamp() >= t + 600 and (not free or c.hour in free):
            return c.strftime("%H:%M")
    return _hhmm(t + 1800)


def forecast(db: Storage, cfg=None, now: float | None = None) -> dict:
    now = now or time.time()
    live = db.get_kv("live") or {}
    running = live.get("jobs") or []
    reqs = live.get("requests") or []
    chains = live.get("chains") or []
    defs = job_history.definitions(db)
    dyn = baselines.load_job_dynamic(db)
    base = {r["job"]: r for r in db.query("SELECT * FROM job_baselines")}
    slots = {(r["job"], r["slot"]): r for r in db.query("SELECT * FROM job_baselines_slot")}
    from .anomaly import slot_of
    deadlines = dict(getattr(cfg, "job_deadlines", {}) or {})
    out = []
    for j in running:
        name = j.get("name")
        start = _parse(j.get("start_time"))
        if not name or start is None:
            continue
        elapsed = max(0.0, now - start)
        ex = baselines.job_expected(dyn, base.get(name), slots.get((name, slot_of(datetime.fromtimestamp(start).isoformat()))), name, start)
        item: dict = {"job": name, "start": start, "elapsed_s": elapsed, "known": ex is not None}
        sids = [r["session_id"] for r in reqs if r.get("job_name") == name]
        item["session_id"] = sids[0] if sids else None
        if ex is None:
            item.update(status="senza storico", eta=None, eta_late=None, note="Non ci sono abbastanza esecuzioni passate per stimare la fine.")
            out.append(item)
            continue
        med, p90 = ex["median_s"], ex["p90_s"]
        if elapsed < med:
            eta, late, status = start + med, start + p90, "nella norma"
        elif elapsed < p90:
            eta, late, status = start + (med + p90) / 2 + (elapsed - med) * 0.2, start + p90 * 1.2, "più lungo della mediana"
        else:
            eta, late, status = now + max(0.2 * med, 600), now + max(0.6 * med, 1800), "oltre il normale"
        item.update(status=status, eta=eta, eta_late=late, median_s=med, p90_s=p90, basis=ex["basis"], runs=ex["n"],
                    pct_of_median=elapsed / med if med else None)
        est = _eta.estimate_job(db, name, start, now, reqs)
        if est.get("eta") is not None:   # the richer estimate (conditional history, current step, blocks) replaces the simple one
            eta, late = est["eta"], est["eta_high"]
            item.update(eta=eta, eta_late=late, eta_low=est["eta_low"], eta_high=est["eta_high"])
        if est.get("eta") is None:   # no per-run history copied yet: fall back to the job statistics, flagged as a weak estimate
            item.update(eta_low=now + max(0.0, eta - now) * 0.6, eta_high=late)
            est = {**est, "reliability": "bassa", "method": "durata abituale dalle statistiche del job (storico per esecuzione non ancora disponibile)"}
        item.update(reliability=est.get("reliability"), method=est.get("method"), eta_notes=est.get("notes", []), step=est.get("step"),
                    progress=est.get("progress"), score=est.get("score"))
        dl = _deadline(deadlines.get(name), start)
        if dl:
            item["deadline"] = dl
            item["deadline_risk"] = "probabile" if eta > dl else ("possibile" if late > dl else "ok")
        # jobs that will start while this one is still running
        conf = []
        for oname, d in defs.items():
            if oname == name or not d.get("enabled", True):
                continue
            for s in d.get("schedules", []):
                nr = s.get("next_run")
                if s.get("enabled") and nr and now <= nr <= late:
                    conf.append({"job": oname, "next_run": nr, "in_min": (nr - now) / 60, "schedule": s.get("name"),
                                 "schedule_text": s.get("text"), "freq_type": s.get("freq_type"), "start": s.get("start"),
                                 "single_schedule": len([x for x in d.get("schedules", []) if x.get("enabled")]) == 1})
        conf.sort(key=lambda c: c["next_run"])
        item["conflicts"] = conf
        blocked_by_it = any((c.get("head") or {}).get("session_id") == item["session_id"] and item["session_id"] for c in chains)
        item["blocks_others"] = bool(blocked_by_it)
        remedies = []
        for c in conf[:3]:
            to = _free_start_after(db, eta)
            r = {"text": f"{c['job']} parte alle {_hhmm(c['next_run'])} mentre {name} sarà ancora in corso (fine stimata {_hhmm(eta)}, "
                         f"al peggio {_hhmm(late)}): valuta di spostarlo alle {to}."}
            if c["single_schedule"] and c.get("freq_type") == 4:   # daily schedule: safe to describe as 'move the start time'
                r["action"] = {"kind": "job_reschedule", "job": c["job"], "schedule": c["schedule"], "to": to,
                               "label": f"Sposta {c['job']} alle {to}"}
            remedies.append(r)
        if item["blocks_others"]:
            remedies.append({"text": f"{name} sta bloccando altre sessioni: se non è atteso, valuta di fermarla (richiede conferma).",
                             "action": {"kind": "kill", "session_id": item["session_id"], "label": f"Termina sessione {item['session_id']}"}})
        if item.get("deadline_risk") in ("probabile", "possibile") and not remedies:
            remedies.append({"text": f"{name} potrebbe finire dopo le {_hhmm(dl)}: avvisa chi dipende dai suoi dati o anticipa l'avvio."})
        item["remedies"] = remedies
        out.append(item)
    out.sort(key=lambda x: (x.get("deadline_risk") != "probabile", x.get("status") != "oltre il normale", -(x.get("elapsed_s") or 0)))
    return {"ts": now, "jobs": out}


def alerts(fc: dict) -> list[dict]:
    res = []
    for it in fc.get("jobs", []):
        risk = it.get("deadline_risk") == "probabile"
        overdue = it.get("status") == "oltre il normale" and it.get("conflicts")
        if not (risk or overdue):
            continue
        why = (f"fine stimata {_hhmm(it['eta'])} dopo la scadenza {_hhmm(it['deadline'])}" if risk
               else f"oltre il normale e {len(it['conflicts'])} job in partenza")
        res.append({"kind": "job_forecast", "severity": "warning", "key": f"forecast:{it['job']}",
                    "message": f"Job {it['job']}: {why}",
                    "details": {"job": it["job"], "eta": it.get("eta"), "eta_late": it.get("eta_late"), "deadline": it.get("deadline"),
                                "conflicts": [c["job"] for c in it["conflicts"]], "remedies": [r["text"] for r in it["remedies"]]}})
    return res
