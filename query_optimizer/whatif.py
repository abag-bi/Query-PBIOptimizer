"""Capacity and what-if on the job schedule: "what happens if I move this job to 03:30?" and "when is the best time for it?".

The model is the typical weekday: every enabled schedule is expanded into start times, each run lasts the usual duration of that job
(median for the same weekday/hour, else all runs; the p90 is used for the worst case). From that we get concurrency over the day,
overlaps between jobs that work on the same tables (from the dependency map), runs that would end after their deadline and
consumers that would start before the producer finishes. Everything is an estimate from history and is shown as such."""
from __future__ import annotations

import statistics
import time
from datetime import datetime

from . import baselines, deps, job_history
from .storage import Storage

STEP = 300   # 5-minute bins
HHMM = lambda m: f"{int(m // 60) % 24:02d}:{int(m % 60):02d}"  # noqa: E731


def _mins(spec: str | None) -> int | None:
    try:
        h, m = (int(x) for x in str(spec).split(":"))
        return h * 60 + m if 0 <= h < 24 and 0 <= m < 60 else None
    except (TypeError, ValueError):
        return None


def _starts(s: dict) -> list[int]:
    """Start minutes (of the day) of one schedule on a typical day."""
    a = _mins(s.get("start"))
    if a is None:
        return []
    st, iv = s.get("subday_type"), s.get("subday_interval") or 0
    if st in (4, 8) and iv:
        step = iv if st == 4 else iv * 60
        b = _mins(s.get("end"))
        b = 24 * 60 - 1 if b is None or b <= a else b
        return list(range(a, b + 1, max(step, 1)))
    return [a]


def durations(db: Storage, job: str, minute: int, wd: int) -> tuple[float, float, str]:
    """(median_s, p90_s, basis) for a run of `job` starting at that minute of the day."""
    dyn = baselines.load_job_dynamic(db)
    base = {r["job"]: r for r in db.query("SELECT * FROM job_baselines WHERE job=?", (job,))}
    t = datetime.now().replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
    t = t.replace(day=t.day)  # keep today's date; weekday is passed explicitly below
    ex = baselines.job_expected(dyn, base.get(job), None, job, t.timestamp() - ((t.weekday() - wd) % 7) * 86400)
    if ex:
        return ex["median_s"], ex["p90_s"], ex["basis"]
    rows = [r["dur_s"] for r in db.query("SELECT dur_s FROM job_runs WHERE job=? AND status=1 AND dur_s>0", (job,))]
    if len(rows) >= 3:
        rows.sort()
        return float(statistics.median(rows)), float(rows[min(len(rows) - 1, int(len(rows) * 0.9))]), "tutte le esecuzioni"
    return 600.0, 900.0, "nessuno storico: 10 min presunti"


def _runs(db: Storage, defs: dict, overrides: dict, wd: int) -> list[dict]:
    out = []
    for name, j in defs.items():
        if not j.get("enabled", True):
            continue
        starts = overrides.get(name)
        if starts is None:
            starts = sorted({m for s in j.get("schedules", []) if s.get("enabled") for m in _starts(s)})
        for m in starts:
            med, p90, basis = durations(db, name, m, wd)
            out.append({"job": name, "start": m, "end": m + med / 60, "end_p90": m + p90 / 60, "basis": basis})
    return out


def _timeline(runs: list[dict], key: str = "end") -> list[int]:
    bins = [0] * (24 * 3600 // STEP * 2)    # 48 h so that runs crossing midnight are not cut
    for r in runs:
        for b in range(int(r["start"] * 60 // STEP), min(len(bins), int(r[key] * 60 // STEP) + 1)):
            bins[b] += 1
    return bins


def _evaluate(db: Storage, cfg, defs: dict, g: deps.Graph, runs: list[dict], focus: str | None) -> dict:
    tl = _timeline(runs)
    wc = _timeline(runs, "end_p90")
    peak = max(tl[:288] + [0])
    shared: dict[str, set[str]] = {}
    for r in runs:
        jid = deps._nid("job", r["job"])
        shared.setdefault(r["job"], {x["id"] for x in g.walk(jid, True) if x["kind"] == "table"} if jid in g.nodes else set())
    conflicts = []
    for i, a in enumerate(runs):
        for b in runs[i + 1:]:
            if a["job"] == b["job"]:
                continue
            common = shared.get(a["job"], set()) & shared.get(b["job"], set())
            if common and a["start"] < b["end_p90"] and b["start"] < a["end_p90"]:
                conflicts.append({"jobs": sorted([a["job"], b["job"]]), "from": HHMM(max(a["start"], b["start"])),
                                  "tables": sorted(g.nodes[c]["label"] for c in common)[:4]})
    seen, uniq = set(), []
    for c in conflicts:
        k = (tuple(c["jobs"]), c["from"])
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    late = []
    for name, dl in (getattr(cfg, "job_deadlines", {}) or {}).items():
        d = _mins(dl)
        for r in runs:
            if r["job"] == name and d is not None and r["end_p90"] > d and r["start"] < d:
                late.append({"job": name, "deadline": dl, "ends_median": HHMM(r["end"]), "ends_p90": HHMM(r["end_p90"]),
                             "risk": "probabile" if r["end"] > d else "possibile"})
    focus_runs = [r for r in runs if r["job"] == focus]
    return {"peak_concurrent": peak, "peak_concurrent_worst": max(wc[:288] + [0]),
            "minutes_with_3plus": sum(1 for v in tl[:288] if v >= 3) * STEP // 60, "conflicts": uniq[:20], "deadline_risks": late,
            "job_runs": [{"start": HHMM(r["start"]), "ends": HHMM(r["end"]), "ends_p90": HHMM(r["end_p90"]), "basis": r["basis"]} for r in focus_runs],
            "profile": [max(tl[h * 12:(h + 1) * 12] or [0]) for h in range(24)]}


def _consumer_order(g: deps.Graph, runs_before: list[dict], runs_after: list[dict], job: str) -> list[dict]:
    """Jobs that used to start after `job` had finished and now start before it ends: they may read data not yet ready."""
    jid = deps._nid("job", job)
    if jid not in g.nodes:
        return []
    mine = {x["id"] for x in g.walk(jid, True) if x["kind"] == "table"}
    ends_old = {r["end_p90"] for r in runs_before if r["job"] == job}
    new = [r for r in runs_after if r["job"] == job]
    out = []
    for r in runs_after:
        if r["job"] == job:
            continue
        oid = deps._nid("job", r["job"])
        if oid not in g.nodes or not (mine & {x["id"] for x in g.walk(oid, True) if x["kind"] == "table"}):
            continue
        after_old = any(r["start"] >= e for e in ends_old)
        inside_new = any(n["start"] <= r["start"] < n["end_p90"] for n in new)
        if after_old and inside_new:
            out.append({"job": r["job"], "starts": HHMM(r["start"]),
                        "note": f"prima partiva dopo la fine di {job}, ora parte mentre {job} è ancora in corso e lavora sulle stesse tabelle"})
    return out


def simulate(db: Storage, cfg, job: str, to: str, wd: int | None = None) -> dict:
    defs = job_history.definitions(db)
    if job not in defs:
        raise KeyError(job)
    m = _mins(to)
    if m is None:
        raise ValueError("orario non valido (usa HH:MM)")
    wd = datetime.now().weekday() if wd is None else wd
    g = deps.graph_from_db(db, cfg)
    cur = _runs(db, defs, {}, wd)
    old = [r["start"] for r in cur if r["job"] == job]
    shift = (m - old[0]) if old else 0
    new_starts = [(s + shift) % (24 * 60) for s in old] or [m]
    after = _runs(db, defs, {job: new_starts}, wd)
    a, b = _evaluate(db, cfg, defs, g, cur, job), _evaluate(db, cfg, defs, g, after, job)
    order = _consumer_order(g, cur, after, job)
    verdict = ("migliora" if (len(b["conflicts"]), len(b["deadline_risks"]), b["peak_concurrent"]) < (len(a["conflicts"]), len(a["deadline_risks"]), a["peak_concurrent"])
               else "peggiora" if (len(b["conflicts"]), len(b["deadline_risks"]), b["peak_concurrent"]) > (len(a["conflicts"]), len(a["deadline_risks"]), a["peak_concurrent"]) or order
               else "invariato")
    if order and verdict == "migliora":
        verdict = "attenzione"
    parents = [g.nodes[x]["label"] for x, rel in g.inn.get(deps._nid("job", job), {}).items() if rel == "avvia"]
    daily = [s for s in defs[job].get("schedules", []) if s.get("enabled")]
    return {"job": job, "from": [HHMM(x) for x in old], "to": [HHMM(x) for x in new_starts], "before": a, "after": b,
            "schedule": daily[0].get("name") if len(daily) == 1 and daily[0].get("freq_type") == 4 else None,
            "started_by_jobs": parents,
            "consumer_order": order, "verdict": verdict, "weekday": wd,
            "note": "Stima sul giorno tipico dallo storico: nulla viene modificato. Per applicare lo spostamento usa l'azione guidata (richiede conferma)."}


def suggest(db: Storage, cfg, job: str, wd: int | None = None, top: int = 5) -> dict:
    defs = job_history.definitions(db)
    if job not in defs:
        raise KeyError(job)
    wd = datetime.now().weekday() if wd is None else wd
    g = deps.graph_from_db(db, cfg)
    cur = _runs(db, defs, {}, wd)
    base = _evaluate(db, cfg, defs, g, cur, job)
    cpu = {h: None for h in range(24)}
    bl = baselines.load_metric_baselines(db)
    for h in range(24):
        b = bl["slots"].get(("cpu_sql", baselines.WE if wd >= 5 else baselines.WD, h))
        cpu[h] = b["median"] if b else None
    old = [r["start"] for r in cur if r["job"] == job]
    if len(old) != 1:
        return {"job": job, "candidates": [], "note": "Il job ha più avvii al giorno: usa la simulazione su un orario preciso."}
    cands = []
    for m in range(0, 24 * 60, 30):
        after = _runs(db, defs, {job: [m]}, wd)
        ev = _evaluate(db, cfg, defs, g, after, job)
        order = _consumer_order(g, cur, after, job)
        c = cpu.get(m // 60)
        score = len(ev["conflicts"]) * 10 + len(ev["deadline_risks"]) * 20 + len(order) * 8 + ev["peak_concurrent"] + (c or 0) / 20
        cands.append({"start": HHMM(m), "score": round(score, 1), "conflicts": len(ev["conflicts"]), "deadline_risks": len(ev["deadline_risks"]),
                      "consumer_issues": len(order), "peak_concurrent": ev["peak_concurrent"], "cpu_typical": round(c, 0) if c is not None else None,
                      "ends_p90": ev["job_runs"][0]["ends_p90"] if ev["job_runs"] else None})
    cands.sort(key=lambda x: (x["score"], x["start"]))
    daily = [s for s in defs[job].get("schedules", []) if s.get("enabled")]
    return {"job": job, "schedule": daily[0].get("name") if len(daily) == 1 and daily[0].get("freq_type") == 4 else None, "current": [HHMM(x) for x in old], "current_score": next((c["score"] for c in cands if c["start"] == HHMM(old[0] // 30 * 30)), None),
            "baseline": {"conflicts": len(base["conflicts"]), "peak_concurrent": base["peak_concurrent"]}, "candidates": cands[:top],
            "note": "Punteggio più basso = meglio (conflitti sulle stesse tabelle, scadenze, ordine produttore/consumatore, concorrenza, CPU tipica)."}


def growth(db: Storage, weeks: int = 8, now: float | None = None) -> list[dict]:
    """Trend of every job's duration (weekly medians): flags the jobs growing fast and projects the duration 90 days ahead."""
    now = now or time.time()
    rows = db.query("SELECT job, run_start, dur_s FROM job_runs WHERE run_start >= ? AND status=1 AND dur_s>0", (now - weeks * 7 * 86400,))
    by: dict[str, dict[int, list[int]]] = {}
    for r in rows:
        by.setdefault(r["job"], {}).setdefault(int((now - r["run_start"]) // (7 * 86400)), []).append(r["dur_s"])
    out = []
    for job, w in by.items():
        pts = sorted((weeks - 1 - k, statistics.median(v)) for k, v in w.items() if len(v) >= 2)
        if len(pts) < 4:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        mx, my = statistics.mean(xs), statistics.mean(ys)
        den = sum((x - mx) ** 2 for x in xs) or 1
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den       # seconds per week
        last = ys[-1]
        proj = max(0.0, my + slope * ((weeks - 1 + 13) - mx))
        pct = (proj / last - 1) if last else 0
        out.append({"job": job, "weeks": len(pts), "now_s": last, "per_week_s": round(slope, 1), "in_90d_s": round(proj), "growth_pct": round(pct * 100)})
    out.sort(key=lambda x: -x["growth_pct"])
    return out
