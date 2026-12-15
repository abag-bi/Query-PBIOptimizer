"""Dynamic baselines: what is 'normal' for THIS weekday and THIS hour, for the server metrics and for every job.

Metrics: robust median / MAD / p95 per (metric, weekday, hour) from the retained samples (falls back to the
weekday-vs-weekend class when one weekday has too little data). An alert is raised only when a value stays well
outside the usual range for that slot, so the nightly ETL on a weekday night is not an anomaly but the same load
on a Sunday afternoon is.

Jobs: expected duration per (job, weekday, hour) from job_runs, falling back to the 4-hour slot and then to all runs.
"""
from __future__ import annotations

import json
import statistics
import time
from datetime import datetime

from .storage import Storage

METRICS = ("cpu_sql", "batch_per_sec", "blocked_processes", "active_requests")
WD, WE = 7, 8            # pseudo weekdays: 'any weekday' / 'any weekend day' class
MIN_N = 40               # samples (30 s apart) needed for a slot to be trusted
MIN_DAYS = 3             # days of history before any dynamic alert is raised


def _pct(v: list[float], q: float) -> float:
    s = sorted(v)
    return s[min(len(s) - 1, int(len(s) * q))]


def _stats(v: list[float]) -> dict:
    med = statistics.median(v)
    mad = statistics.median([abs(x - med) for x in v])
    return {"n": len(v), "median": med, "mad": mad, "p95": _pct(v, 0.95)}


def build_metric_baselines(db: Storage, now: float | None = None, days: int = 28) -> int:
    """Recompute the per-slot baselines (sampled every 30 s to stay cheap). Returns the number of slots stored."""
    now = now or time.time()
    rows = db.query("SELECT ts, cpu_sql, batch_per_sec, blocked_processes, active_requests FROM metrics "
                    "WHERE ts >= ? AND rowid % 6 = 0 ORDER BY ts", (now - days * 86400,))
    if not rows:
        return 0
    span = rows[-1]["ts"] - rows[0]["ts"]
    acc: dict[tuple, list[float]] = {}
    for r in rows:
        lt = time.localtime(r["ts"])
        cls = WE if lt.tm_wday >= 5 else WD
        for m in METRICS:
            v = r[m]
            if v is None:
                continue
            acc.setdefault((m, lt.tm_wday, lt.tm_hour), []).append(v)
            acc.setdefault((m, cls, lt.tm_hour), []).append(v)
    out = [(m, d, h, *(lambda s: (s["n"], s["median"], s["mad"], s["p95"]))(_stats(v)), now)
           for (m, d, h), v in acc.items() if len(v) >= 10]
    with db._lock:
        db.conn.execute("DELETE FROM metric_baselines")
        db.conn.executemany("INSERT INTO metric_baselines VALUES(?,?,?,?,?,?,?,?)", out)
        db.conn.commit()
    db.set_kv("baseline_meta", {"ts": now, "span_days": span / 86400, "slots": len(out)})
    return len(out)


def load_metric_baselines(db: Storage) -> dict:
    meta = db.get_kv("baseline_meta") or {}
    return {"span_days": meta.get("span_days", 0),
            "slots": {(r["metric"], r["dow"], r["hour"]): r for r in db.query("SELECT * FROM metric_baselines")}}


def expected(bl: dict, metric: str, ts: float) -> dict | None:
    """Baseline for the weekday/hour of `ts`: the exact slot if trusted, else the weekday/weekend class."""
    lt = time.localtime(ts)
    slots = bl.get("slots") or {}
    for dow, src in ((lt.tm_wday, "giorno e ora"), (WE if lt.tm_wday >= 5 else WD, "feriale/festivo e ora")):
        s = slots.get((metric, dow, lt.tm_hour))
        if s and s["n"] >= MIN_N:
            return {**s, "source": src}
    return None


def threshold(b: dict, k: float = 4.0, floor_ratio: float = 1.15) -> float:
    """Upper limit of 'normal': median + k robust sigmas, never below the observed p95 (+15%)."""
    sigma = 1.4826 * b["mad"]
    return max(b["median"] + k * sigma, b["p95"] * floor_ratio)


# ------------------------------------------------------------------ jobs
def build_job_dynamic(db: Storage, now: float | None = None, days: int = 90) -> int:
    now = now or time.time()
    runs = db.query("SELECT job, run_start, dur_s FROM job_runs WHERE run_start >= ? AND status=1 AND dur_s > 0",
                    (now - days * 86400,))
    acc: dict[tuple, list[int]] = {}
    for r in runs:
        d = datetime.fromtimestamp(r["run_start"])
        acc.setdefault((r["job"], d.weekday(), d.hour), []).append(r["dur_s"])
    out = []
    for (job, dow, hour), v in acc.items():
        if len(v) >= 3:
            out.append((job, dow, hour, len(v), statistics.median(v), _pct(v, 0.9), now))
    with db._lock:
        db.conn.execute("DELETE FROM job_baselines_dyn")
        db.conn.executemany("INSERT INTO job_baselines_dyn VALUES(?,?,?,?,?,?,?)", out)
        db.conn.commit()
    return len(out)


def load_job_dynamic(db: Storage) -> dict:
    return {(r["job"], r["dow"], r["hour"]): r for r in db.query("SELECT * FROM job_baselines_dyn")}


def job_expected(dyn: dict, base: dict | None, slot_b: dict | None, job: str, start_ts: float) -> dict | None:
    """Best yardstick for a run of `job` starting at `start_ts`: same weekday+hour (n>=3), else the 4h slot (n>=5), else all runs."""
    d = datetime.fromtimestamp(start_ts)
    for hh in (d.hour, (d.hour - 1) % 24, (d.hour + 1) % 24):   # runs a few minutes early/late belong to the neighbouring hour
        b = dyn.get((job, d.weekday(), hh))
        if b and b["n"] >= 3:
            return {"n": b["n"], "median_s": b["median_s"], "p90_s": b["p90_s"], "basis": "stesso giorno e ora"}
    if slot_b and slot_b["n"] >= 5:
        return {"n": slot_b["n"], "median_s": slot_b["median_s"], "p90_s": slot_b["p90_s"], "basis": "stessa fascia oraria"}
    if base and base["n"] >= 5:
        return {"n": base["n"], "median_s": base["median_s"], "p90_s": base["p90_s"], "basis": "tutte le esecuzioni"}
    return None


class DeviationTracker:
    """Raises 'baseline_deviation' only when a metric stays above its slot threshold for `sustain` consecutive samples."""

    def __init__(self, sustain: int = 6, cooldown: float = 1800.0, k: float = 4.0):
        self.sustain, self.cooldown, self.k = sustain, cooldown, k
        self.run: dict[str, int] = {}
        self.last: dict[str, float] = {}

    def check(self, now: float, metrics: dict, bl: dict, floors: dict) -> list[dict]:
        if (bl.get("span_days") or 0) < MIN_DAYS:
            return []
        out = []
        for m in METRICS:
            v = metrics.get(m)
            b = expected(bl, m, now) if v is not None else None
            if not b:
                self.run[m] = 0
                continue
            limit = threshold(b, self.k)
            if v > limit and v >= floors.get(m, 0):
                self.run[m] = self.run.get(m, 0) + 1
            else:
                self.run[m] = 0
            if self.run[m] >= self.sustain and now - self.last.get(m, 0) >= self.cooldown:
                self.last[m] = now
                lt = time.localtime(now)
                out.append({
                    "kind": "baseline_deviation", "severity": "warning", "key": f"baseline:{m}",
                    "message": (f"{m} = {v:.1f} fuori dal normale per questa fascia (di solito {b['median']:.1f}, "
                                f"limite {limit:.1f}; base: {b['source']}, {b['n']} campioni)"),
                    "details": {"metric": m, "value": v, "median": b["median"], "limit": limit, "p95": b["p95"],
                                "basis": b["source"], "n": b["n"], "weekday": lt.tm_wday, "hour": lt.tm_hour},
                })
        return out


def band(db: Storage, metric: str, t0: float, t1: float, step: int = 300) -> list[dict]:
    """Expected range (median .. threshold) for a chart: one point per `step` seconds over [t0, t1]."""
    bl = load_metric_baselines(db)
    pts = []
    t = t0
    while t <= t1:
        b = expected(bl, metric, t)
        pts.append({"ts": t, "lo": max(0.0, b["median"] - 1.4826 * b["mad"] * 2) if b else None,
                    "mid": b["median"] if b else None, "hi": threshold(b) if b else None})
        t += step
    return pts


def summary(db: Storage) -> dict:
    meta = db.get_kv("baseline_meta") or {}
    return {"ready": (meta.get("span_days") or 0) >= MIN_DAYS, **meta,
            "job_slots": db.query("SELECT COUNT(*) c FROM job_baselines_dyn")[0]["c"]}


def dumps(x) -> str:
    return json.dumps(x, default=str)
