"""Aggregations over the collected history, shared by the REST API and the MCP server."""
from __future__ import annotations

import json
import time

from .storage import Storage


def window_top_queries(db: Storage, minutes: int, order: str = "cpu", n: int = 15) -> list[dict]:
    """Top statements within a window = difference between the oldest and newest qstats snapshots in range."""
    col = {"cpu": "worker", "reads": "reads", "elapsed": "elapsed", "execs": "execs"}.get(order, "worker")
    since = time.time() - minutes * 60
    ts = [r["ts"] for r in db.query("SELECT DISTINCT ts FROM qstats WHERE ts >= ? ORDER BY ts", (since,))]
    if len(ts) < 2:
        return []
    first = {(r["h"], r["so"]): r for r in db.query("SELECT * FROM qstats WHERE ts=?", (ts[0],))}
    out = []
    for r in db.query("SELECT * FROM qstats WHERE ts=?", (ts[-1],)):
        p = first.get((r["h"], r["so"]))
        if p and r["execs"] < p["execs"]:
            continue  # plan evicted and recompiled in between
        d = {k: r[k] - (p[k] if p else 0) for k in ("execs", "worker", "reads", "elapsed")}
        if d[col] > 0:
            out.append({"db": r["db"], "obj": r["obj"], "executions": d["execs"], "cpu_ms": d["worker"] / 1000,
                        "logical_reads": d["reads"], "elapsed_ms": d["elapsed"] / 1000,
                        "avg_cpu_ms": d["worker"] / 1000 / max(d["execs"], 1), "stmt": (r["stmt"] or "")[:500],
                        "window_minutes": round((ts[-1] - ts[0]) / 60, 1)})
    key = {"worker": "cpu_ms", "reads": "logical_reads", "elapsed": "elapsed_ms", "execs": "executions"}[col]
    return sorted(out, key=lambda x: -x[key])[:n]


def io_history(db: Storage, minutes: int) -> list[dict]:
    agg: dict[str, dict] = {}
    for row in db.query("SELECT data FROM resources WHERE ts >= ? ORDER BY ts", (time.time() - minutes * 60,)):
        for io in json.loads(row["data"]).get("io_rates", []):
            a = agg.setdefault(io["db"], {"db": io["db"], "reads": 0, "writes": 0, "read_ms": 0.0, "write_ms": 0.0, "peak": 0.0})
            a["reads"] += io["reads"]
            a["writes"] += io["writes"]
            a["read_ms"] += io["avg_read_ms"] * io["reads"]
            a["write_ms"] += io["avg_write_ms"] * io["writes"]
            a["peak"] = max(a["peak"], io["avg_write_ms"])
    out = [{"db": a["db"], "reads": a["reads"], "writes": a["writes"],
            "avg_read_ms": a["read_ms"] / a["reads"] if a["reads"] else 0,
            "avg_write_ms": a["write_ms"] / a["writes"] if a["writes"] else 0, "peak_interval_write_ms": a["peak"]}
           for a in agg.values()]
    return sorted(out, key=lambda x: -x["avg_write_ms"])[:15]


def jobs_overview(db: Storage) -> dict:
    snap = db.get_kv("live") or {}
    bmap = {b["job"]: b for b in db.query("SELECT * FROM job_baselines")}
    running = []
    for r in snap.get("requests", []):
        j = r.get("job_name")
        if j:
            b = bmap.get(j)
            el = (r.get("total_elapsed_time") or 0) / 1000
            running.append({"job": j, "session_id": r["session_id"], "elapsed_s": el,
                            "median_s": b["median_s"] if b else None, "p90_s": b["p90_s"] if b else None,
                            "ratio_vs_median": el / max(b["median_s"], 1) if b else None})
    return {"running": running, "baselines": sorted(bmap.values(), key=lambda b: -b["median_s"])[:60],
            "failures": db.query("SELECT job, run_start, dur_s FROM job_failures ORDER BY run_start DESC LIMIT 20")}


# ------------------------------------------------------------------ time series / history views
def _bucket_s(minutes: float, points: int = 300) -> int:
    return max(5, int(minutes * 60 / points))


def window(minutes: float, t0: float | None = None, t1: float | None = None) -> tuple[float, float]:
    """(start, end) epoch seconds: explicit t0/t1 (zoom) or the last `minutes` minutes."""
    now = time.time()
    end = t1 if t1 else now + 30  # small slack for clock skew between collector and API
    start = t0 if t0 else (t1 if t1 else now) - minutes * 60
    return start, end


def metrics_window(db: Storage, minutes: float, t0=None, t1=None, points: int = 400) -> list[dict]:
    """Raw samples when they fit, otherwise per-bucket avg (+max for CPU/batch) so wide ranges stay readable."""
    a, b = window(minutes, t0, t1)
    bs = (b - a) / points
    if bs <= 5.5:
        return db.query("SELECT * FROM metrics WHERE ts BETWEEN ? AND ? ORDER BY ts", (a, b))
    return db.query(
        "SELECT CAST(ts/?1 AS INTEGER)*?1 + ?1/2.0 AS ts, AVG(cpu_sql) AS cpu_sql, MAX(cpu_sql) AS cpu_max, AVG(cpu_idle) AS cpu_idle, "
        "AVG(batch_per_sec) AS batch_per_sec, MAX(batch_per_sec) AS batch_max, AVG(user_connections) AS user_connections, "
        "MIN(ple) AS ple, MAX(blocked_processes) AS blocked_processes, AVG(active_requests) AS active_requests, "
        "MAX(running_jobs) AS running_jobs, AVG(memory_gb) AS memory_gb, AVG(target_gb) AS target_gb, "
        "MAX(grants_pending) AS grants_pending FROM metrics WHERE ts BETWEEN ?2 AND ?3 GROUP BY 1 ORDER BY 1", (bs, a, b))


def series_waits(db: Storage, minutes: float, top: int = 5, t0=None, t1=None) -> dict:
    """Wait time per second (ms of waiting per wall-clock second) for the top wait types, bucketed over time."""
    since, until = window(minutes, t0, t1)
    bs = _bucket_s((until - since) / 60)
    tops = [r["wait_type"] for r in db.query(
        "SELECT wait_type FROM waits WHERE ts BETWEEN ? AND ? GROUP BY wait_type ORDER BY SUM(delta_ms) DESC LIMIT ?", (since, until, top))]
    if not tops:
        return {"bucket_s": bs, "ts": [], "series": {}}
    ph = ",".join("?" * len(tops))
    rows = db.query(f"SELECT CAST(ts/? AS INTEGER) AS b, wait_type, SUM(delta_ms) AS ms FROM waits "
                    f"WHERE ts BETWEEN ? AND ? AND wait_type IN ({ph}) GROUP BY b, wait_type", (bs, since, until, *tops))
    # anche gli istanti in cui la raccolta girava senza attese: valgono zero, non «nessun dato»
    alive = db.query("SELECT DISTINCT CAST(ts/? AS INTEGER) AS b FROM metrics WHERE ts BETWEEN ? AND ?", (bs, since, until))
    buckets = sorted({r["b"] for r in rows} | {r["b"] for r in alive})
    idx = {b: i for i, b in enumerate(buckets)}
    series = {t: [0.0] * len(buckets) for t in tops}
    for r in rows:
        series[r["wait_type"]][idx[r["b"]]] = r["ms"] / bs
    return {"bucket_s": bs, "ts": [b * bs + bs / 2 for b in buckets], "series": series}


def series_resources(db: Storage, minutes: float, t0=None, t1=None) -> dict:
    """Log %, tempdb, oldest open transaction, disk IOPS/MB/s/latency over time (from the slow-cycle snapshots)."""
    a, b = window(minutes, t0, t1)
    rows = db.query("SELECT ts, data FROM resources WHERE ts BETWEEN ? AND ? ORDER BY ts", (a, b))
    step = max(1, len(rows) // 600)
    out = {"ts": [], "log_pct": [], "log_db": [], "tempdb_mb": [], "open_tx_min": [], "iops_r": [], "iops_w": [],
           "mb_r": [], "mb_w": [], "lat_r": [], "lat_w": []}
    prev_ts = None
    for i, r in enumerate(rows):
        d = json.loads(r["data"])
        dt = (d.get("io_totals") or {}).get("interval_s") or ((r["ts"] - prev_ts) if prev_ts else 0)
        prev_ts = r["ts"]
        if i % step:
            continue
        logs = d.get("log_pct") or []
        top = max(logs, key=lambda x: x["pct_log_used"]) if logs else None
        io = d.get("io_rates") or []
        tot = d.get("io_totals") or {}
        reads = tot.get("reads", sum(x["reads"] for x in io))
        writes = tot.get("writes", sum(x["writes"] for x in io))
        out["ts"].append(r["ts"])
        out["log_pct"].append(top["pct_log_used"] if top else None)
        out["log_db"].append(top["db"] if top else None)
        out["tempdb_mb"].append(sum(t.get("tempdb_mb") or 0 for t in d.get("tempdb") or []))
        out["open_tx_min"].append(max([t.get("age_s") or 0 for t in d.get("open_tx") or []] or [0]) / 60)
        out["iops_r"].append(reads / dt if dt else None)
        out["iops_w"].append(writes / dt if dt else None)
        out["mb_r"].append(tot["mb_r"] / dt if dt and "mb_r" in tot else None)
        out["mb_w"].append(tot["mb_w"] / dt if dt and "mb_w" in tot else None)
        rr = sum(x["reads"] for x in io)
        ww = sum(x["writes"] for x in io)
        out["lat_r"].append(sum(x["avg_read_ms"] * x["reads"] for x in io) / rr if rr else None)
        out["lat_w"].append(sum(x["avg_write_ms"] * x["writes"] for x in io) / ww if ww else None)
    return out


def compare_metrics(db: Storage, minutes: float, days: int = 7, t0=None, t1=None) -> dict:
    """Same time window one day earlier and the median of the previous days, aligned to the current window."""
    t0, now = window(minutes, t0, t1)
    bs = _bucket_s((now - t0) / 60)
    per_day: dict[int, dict[int, tuple]] = {}
    for k in range(1, days + 1):
        off = k * 86400
        rows = db.query("SELECT CAST((ts+?)/? AS INTEGER) AS b, AVG(cpu_sql) AS cpu, AVG(batch_per_sec) AS batch FROM metrics "
                        "WHERE ts BETWEEN ? AND ? GROUP BY b", (off, bs, t0 - off, now - off))
        if rows:
            per_day[k] = {r["b"]: (r["cpu"], r["batch"]) for r in rows}

    def med(v):
        v = sorted(x for x in v if x is not None)
        return v[len(v) // 2] if v else None
    yest = [{"ts": b * bs + bs / 2, "cpu": c, "batch": bt} for b, (c, bt) in sorted(per_day.get(1, {}).items())]
    allb = sorted({b for d in per_day.values() for b in d})
    typical = [{"ts": b * bs + bs / 2, "cpu": med([d[b][0] for d in per_day.values() if b in d]),
                "batch": med([d[b][1] for d in per_day.values() if b in d]),
                "n": sum(1 for d in per_day.values() if b in d)} for b in allb]
    lw = [{"ts": b * bs + bs / 2, "cpu": c, "batch": bt} for b, (c, bt) in sorted(per_day.get(7, {}).items())]
    return {"bucket_s": bs, "days_available": len(per_day), "yesterday": yest, "typical": typical, "lastweek": lw}


def jobs_timeline(db: Storage, minutes: float, t0=None, t1=None) -> list[dict]:
    since, until = window(minutes, t0, t1)
    last_tick = (db.query("SELECT MAX(ts) AS t FROM metrics") or [{"t": 0}])[0]["t"] or 0
    bmap = {b["job"]: b for b in db.query("SELECT * FROM job_baselines")}
    rows = db.query("SELECT job_name, session_id, MIN(ts - elapsed_ms/1000.0) AS start, MAX(ts) AS end, "
                    "MAX(elapsed_ms) AS elapsed_ms, MAX(login_name) AS login_name FROM requests "
                    "WHERE ts BETWEEN ? AND ? AND job_name IS NOT NULL GROUP BY job_name, session_id ORDER BY start", (since, until))
    out = []
    for r in rows:
        b = bmap.get(r["job_name"])
        dur = r["end"] - r["start"]
        out.append({"job": r["job_name"], "session_id": r["session_id"], "start": r["start"],
                    "end": r["end"], "running": r["end"] >= last_tick - 15, "duration_s": dur,
                    "median_s": b["median_s"] if b else None, "p90_s": b["p90_s"] if b else None,
                    "slow": bool(b and b["p90_s"] and dur > 1.5 * b["p90_s"])})
    # runs the dashboard did not see (monitor off, before it was installed): taken from the server's own job history
    for r in db.query("SELECT job, run_start, run_end, dur_s, status FROM job_runs WHERE run_end >= ? AND run_start <= ?", (since, until)):
        if any(o["job"] == r["job"] and min(o["end"], r["run_end"]) - max(o["start"], r["run_start"]) >= 0.5 * max(r["dur_s"] or 0, 1) for o in out):
            continue
        b = bmap.get(r["job"])
        out.append({"job": r["job"], "session_id": None, "start": r["run_start"], "end": r["run_end"], "running": False,
                    "duration_s": r["dur_s"], "median_s": b["median_s"] if b else None, "p90_s": b["p90_s"] if b else None,
                    "slow": bool(b and b["p90_s"] and (r["dur_s"] or 0) > 1.5 * b["p90_s"]), "from_server": True, "failed": r["status"] == 0})
    out.sort(key=lambda x: x["start"])
    return out


def _usage(db: Storage, since: float, by: str, recent_since: float) -> list[dict]:
    """One pass over the request samples from `since`: totals per user / program / database, plus the CPU of the samples
    from `recent_since` alone (as if the window started there). Only the columns used are read: `stmt` is huge."""
    key = {"user": "login_name", "program": "COALESCE(job_name, program_name)", "db": "db"}.get(by, "login_name")
    return db.query(f"""
        SELECT who, COUNT(DISTINCT session_id) AS sessions, COUNT(DISTINCT ts) AS ticks, COUNT(*) AS samples,
               SUM(CASE WHEN cpu_time >= pcpu THEN cpu_time - pcpu ELSE cpu_time END) AS cpu_ms,
               SUM(CASE WHEN reads >= preads THEN reads - preads ELSE reads END) AS reads,
               SUM(CASE WHEN blocking_session_id > 0 THEN 1 ELSE 0 END) AS blocked_ticks,
               MAX(elapsed_ms) AS longest_ms, MAX(host_name) AS host, MAX(program_name) AS program,
               SUM(ts >= ?) AS recent_samples,
               SUM(CASE WHEN ts >= ? AND pts >= ? THEN CASE WHEN cpu_time >= pcpu THEN cpu_time - pcpu ELSE cpu_time END
                        ELSE 0 END) AS recent_cpu_ms
        FROM (SELECT ts, session_id, {key} AS who, cpu_time, blocking_session_id, elapsed_ms, host_name, program_name,
                     logical_reads AS reads, LAG(ts) OVER w AS pts,
                     COALESCE(LAG(cpu_time) OVER w, cpu_time) AS pcpu, COALESCE(LAG(logical_reads) OVER w, logical_reads) AS preads
              FROM requests WHERE ts >= ? WINDOW w AS (PARTITION BY session_id ORDER BY ts))
        GROUP BY who ORDER BY cpu_ms DESC""", (recent_since, recent_since, recent_since, since))


def by_user(db: Storage, minutes: int, by: str = "user") -> list[dict]:
    """CPU / reads consumed and time active per login (or per program/job), from consecutive request snapshots."""
    since = time.time() - minutes * 60
    poll = (db.query("SELECT (MAX(ts)-MIN(ts))/MAX(COUNT(*)-1,1) AS p FROM metrics WHERE ts >= ?", (since,)) or [{"p": 5}])[0]["p"] or 5
    rows = _usage(db, since, by, since)[:25]
    for r in rows:
        del r["recent_samples"], r["recent_cpu_ms"]
        r["active_s"] = r["ticks"] * poll
        r["blocked_pct"] = round(100 * r["blocked_ticks"] / r["samples"]) if r["samples"] else 0
        r["who"] = r["who"] or "(sconosciuto)"
    return rows


def usage_with_recent(db: Storage, minutes: int, recent_minutes: int, by: str = "user") -> tuple[list[dict], dict]:
    """Top 25 of the window and the CPU of the top 25 of its last `recent_minutes`: one scan instead of two."""
    now = time.time()
    rows = _usage(db, now - minutes * 60, by, now - recent_minutes * 60)
    name = lambda r: r["who"] or "(sconosciuto)"  # noqa: E731
    recent = sorted((r for r in rows if r["recent_samples"]), key=lambda r: -(r["recent_cpu_ms"] or 0))[:25]
    recent_cpu = {name(r): r["recent_cpu_ms"] for r in recent}
    top = rows[:25]
    for r in top:
        r["who"] = name(r)
    return top, recent_cpu


def requests_period(db: Storage, t0: float, t1: float) -> dict:
    reqs = db.query("""
        SELECT session_id, login_name, host_name, program_name, job_name, db, MIN(ts) AS first_ts, MAX(ts) AS last_ts,
               MAX(elapsed_ms) AS elapsed_ms, MAX(cpu_time) AS cpu_time, MAX(logical_reads) AS reads,
               SUM(CASE WHEN blocking_session_id > 0 THEN 1 ELSE 0 END) AS blocked_ticks, COUNT(*) AS ticks,
               MAX(stmt) AS stmt, GROUP_CONCAT(DISTINCT wait_type) AS waits
        FROM requests WHERE ts BETWEEN ? AND ? GROUP BY session_id, login_name, program_name, db
        ORDER BY elapsed_ms DESC LIMIT 200""", (t0, t1))
    m = db.query("SELECT AVG(cpu_sql) AS cpu_avg, MAX(cpu_sql) AS cpu_max, AVG(batch_per_sec) AS batch_avg, "
                 "MAX(blocked_processes) AS blocked_max, MIN(ple) AS ple_min FROM metrics WHERE ts BETWEEN ? AND ?", (t0, t1))
    an = db.query("SELECT id, ts, kind, severity, message FROM anomalies WHERE ts BETWEEN ? AND ? ORDER BY ts", (t0, t1))
    ev = db.query("SELECT id, head_session, head_login, head_program, first_seen, resolved_at, max_blocked FROM blocking_events "
                  "WHERE first_seen <= ? AND COALESCE(resolved_at,last_seen) >= ? ORDER BY first_seen", (t1, t0))
    return {"t0": t0, "t1": t1, "metrics": m[0] if m else {}, "requests": reqs, "anomalies": an, "blocking": ev}


def replay_at(db: Storage, ts: float) -> dict | None:
    from .blocking import build_chains
    row = db.query("SELECT * FROM metrics WHERE ts <= ? ORDER BY ts DESC LIMIT 1", (ts,))
    if not row:
        return None
    t = row[0]["ts"]
    reqs = []
    for r in db.query("SELECT * FROM requests WHERE ts = ?", (t,)):
        r["total_elapsed_time"] = r.pop("elapsed_ms")
        reqs.append(r)
    an = db.query("SELECT id, ts, kind, severity, message FROM anomalies WHERE ts BETWEEN ? AND ? ORDER BY ts", (t - 60, t + 60))
    return {"ts": t, "metrics": row[0], "requests": reqs, "chains": build_chains(reqs, []), "anomalies": an}


def read_suspects(db: Storage, t1: float, window_s: int = 600, limit: int = 3) -> list[dict]:
    """Sessions that read the most (logical reads grown inside the window): the usual cause of a buffer-pool flush / PLE drop."""
    rows = db.query(
        "SELECT session_id, MAX(COALESCE(job_name,'')) job, MAX(COALESCE(obj,'')) obj, MAX(COALESCE(login_name,'')) login, "
        "MAX(COALESCE(db,'')) db, MIN(logical_reads) r0, MAX(logical_reads) r1, MAX(elapsed_ms) el "
        "FROM requests WHERE ts BETWEEN ? AND ? GROUP BY session_id ORDER BY (MAX(logical_reads)-MIN(logical_reads)) DESC LIMIT ?",
        (t1 - window_s, t1 + 30, limit))
    return [{"session_id": r["session_id"], "job": r["job"] or None, "obj": r["obj"] or None, "login": r["login"], "db": r["db"],
             "pages_read": (r["r1"] or 0) - (r["r0"] or 0), "gb_read": ((r["r1"] or 0) - (r["r0"] or 0)) * 8192 / 1e9}
            for r in rows if (r["r1"] or 0) - (r["r0"] or 0) > 100_000]


def hour_profile(db: Storage, min_days: int = 3) -> dict[int, dict]:
    """Typical load for each hour of the day (95th percentile over the retained days). Empty until `min_days` of data exist."""
    rows = db.query("SELECT ts, cpu_sql, batch_per_sec FROM metrics WHERE ts >= ?", (time.time() - 8 * 86400,))
    if not rows or rows[-1]["ts"] - rows[0]["ts"] < min_days * 86400:
        return {}
    by: dict[int, tuple[list, list]] = {}
    for r in rows:
        h = time.localtime(r["ts"]).tm_hour
        c, b = by.setdefault(h, ([], []))
        if r["cpu_sql"] is not None:
            c.append(r["cpu_sql"])
        if r["batch_per_sec"] is not None:
            b.append(r["batch_per_sec"])
    p95 = lambda v: sorted(v)[int(len(v) * 0.95)] if len(v) >= 50 else None  # noqa: E731
    return {h: {"cpu_p95": p95(c), "batch_p95": p95(b)} for h, (c, b) in by.items()}


def recurring(db: Storage, days: int = 7) -> dict:
    """Problems that keep coming back: blocking patterns (same signature), slow jobs, with the usual hour and a suggestion."""
    from collections import Counter
    from .blocking import flatten
    t0 = time.time() - days * 86400
    groups: dict[str, list[dict]] = {}
    for e in db.query("SELECT * FROM blocking_events WHERE first_seen >= ? AND signature IS NOT NULL ORDER BY first_seen", (t0,)):
        groups.setdefault(e["signature"], []).append(e)
    blocks = []
    for sig, evs in groups.items():
        if len(evs) < 2:
            continue
        last = evs[-1]
        try:
            nodes = flatten(json.loads(last["worst_chain"] or "{}").get("head", {}))
        except Exception:  # noqa: BLE001
            nodes = []
        who = lambda n: n.get("job_name") or n.get("program_name") or n.get("login_name") or f"sid{n.get('session_id')}"  # noqa: E731
        head = who(nodes[0]) if nodes else (last["head_program"] or "?")
        victims = sorted({who(n) for n in nodes[1:]} - {head})
        hours = Counter(time.localtime(e["first_seen"]).tm_hour for e in evs)
        top_h, top_n = hours.most_common(1)[0]
        dur = [(e["resolved_at"] or e["last_seen"]) - e["first_seen"] for e in evs]
        item = {"signature": sig, "count": len(evs), "head": head, "victims": victims[:4], "usual_hour": top_h,
                "usual_hour_share": top_n / len(evs), "avg_min": sum(dur) / len(dur) / 60, "last_seen": last["last_seen"],
                "event_id": last["id"], "root_cause": last.get("root_cause"), "resolution": last.get("resolution")}
        if victims:
            item["suggestion"] = (f"Si ripete {len(evs)} volte in {days} g (di solito verso le {top_h:02d}:00, {item['avg_min']:.0f} min in media): "
                                  f"{head} blocca {', '.join(victims[:2])}. Valuta di sfalsare gli orari o di mettere {victims[0]} dopo {head}.")
        else:
            item["suggestion"] = f"Si ripete {len(evs)} volte in {days} g: {head} tiene bloccate altre sessioni. Controlla transazioni lunghe o aperte."
        blocks.append(item)
    blocks.sort(key=lambda x: (-x["count"], -x["avg_min"]))
    jobs = []
    for r in db.query("SELECT json_extract(details,'$.job') job, COUNT(*) n, MAX(ts) last, "
                      "AVG(json_extract(details,'$.ratio_vs_median')) ratio FROM anomalies WHERE kind='job_slow' AND ts >= ? GROUP BY job HAVING n >= 2 ORDER BY n DESC LIMIT 10", (t0,)):
        jobs.append({"job": r["job"], "count": r["n"], "avg_ratio": r["ratio"], "last": r["last"],
                     "suggestion": f"{r['job']} è risultato lento {r['n']} volte in {days} g (in media x{(r['ratio'] or 0):.1f} la mediana): "
                                   f"controlla piano, dimensione dei dati e concorrenza con altri job."})
    return {"days": days, "blocking": blocks[:15], "slow_jobs": jobs}


def annotations(db: Storage, t0: float, t1: float) -> list[dict]:
    return db.query("SELECT id, ts, text, kind, author FROM annotations WHERE ts BETWEEN ? AND ? ORDER BY ts", (t0, t1))
