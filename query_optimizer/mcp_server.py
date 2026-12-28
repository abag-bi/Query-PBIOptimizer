"""MCP server (stdio) that lets Claude inspect the monitor's data and the live SQL Server.

Runs as the Windows user who launches it (Claude Desktop), so SQL Server sees *your* account.
Historical data comes from the SQLite file written by the dashboard/collector process;
live details (locks, input buffer, plans, top queries, free diagnostic SQL) go straight to SQL Server.
"""
from __future__ import annotations

import json
import os
import threading
import time

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from . import analytics, job_analysis, selfcheck
from .actions import KillGuard
from .blocking import flatten
from .collector import Collector
from .config import load_config
from .live import LiveSql
from .plan_analysis import summarize_plan
from .storage import Storage

cfg = load_config()
db = Storage(cfg.db_path)
_live: LiveSql | None = None
_guard: KillGuard | None = None

mcp = _Server(
    "query-optimizer",
    instructions=(
        "Tools to analyse load, blocking and slow queries on the Amilon SQL Server (AMLSQLBI). "
        "Start with get_live_snapshot or list_blocking_events; for a specific blocking episode use "
        "analyze_blocking_event. Statements are truncated; use get_session_detail / get_query_plan for more. "
        "Never run anything that modifies data: run_diagnostic_query is read-only by design. After diagnosing, "
        "persist your conclusion with save_analysis so future incidents can be matched (find_similar_incidents). "
        "Killing a session is a two-step, user-approved action (request_kill_session then confirm_kill_session)."
    ),
)


def live() -> LiveSql:
    global _live
    if cfg.demo:
        raise RuntimeError("Live SQL access is not available in demo mode.")
    if _live is None:
        _live = LiveSql(cfg)
    return _live


def _clip(obj, limit: int = 40_000):
    s = json.dumps(obj, default=str, ensure_ascii=False)
    if len(s) <= limit:
        return json.loads(s)
    return {"truncated": True, "note": f"output clipped to {limit} chars", "preview": s[:limit]}


def _loads(rows: list[dict], *fields: str) -> list[dict]:
    for r in rows:
        for f in fields:
            if r.get(f):
                r[f] = json.loads(r[f])
    return rows


# ------------------------------------------------------------------ monitor data
@mcp.tool()
def get_monitor_health() -> dict:
    """Is the monitor itself collecting? Verdict, coverage of the last 24 hours and 7 days, gaps with their reason, space used.
    Use it when data looks old or missing. From the local database only: live details are in the dashboard."""
    return selfcheck.report(db, cfg, collector=None)


@mcp.tool()
def get_live_snapshot(max_statement_chars: int = 400) -> dict:
    """Latest collected snapshot: KPIs, active requests, running jobs, blocking chains, top waits.
    Reports how old the snapshot is (the dashboard/collector process must be running)."""
    snap = db.get_kv("live")
    if not snap:
        return {"error": "No data yet: start the dashboard (python -m query_optimizer)."}
    for r in snap["requests"]:
        r["stmt"] = (r.get("stmt") or "")[:max_statement_chars]
    age = time.time() - snap["ts"]
    snap["age_seconds"] = round(age, 1)
    if age > 30:
        snap["warning"] = "Snapshot is stale: the collector does not appear to be running."
    snap["requests"] = sorted(snap["requests"], key=lambda r: r.get("total_elapsed_time") or 0, reverse=True)
    return _clip(snap)


@mcp.tool()
def explain_load_now() -> dict:
    """Why is the server slow right now? Rules over already collected data: state (calmo, carico, bloccato, dati_vecchi),
    one-line headline, up to 4 facts, up to 3 culprits (CPU share is among the sessions seen in the samples) and what to do next."""
    from . import whynow
    return whynow.explain(db, cfg, time.time())


@mcp.tool()
def list_blocking_events(minutes: int = 1440, open_only: bool = False) -> list[dict]:
    """Blocking episodes recorded by the collector (head blocker, duration, number of blocked sessions)."""
    since = time.time() - minutes * 60
    sql = ("SELECT id, head_session, head_login, head_program, first_seen, last_seen, resolved_at, max_wait_ms, "
           "max_blocked FROM blocking_events WHERE COALESCE(resolved_at,last_seen) >= ?"
           + (" AND resolved_at IS NULL" if open_only else "") + " ORDER BY first_seen DESC LIMIT 100")
    return db.query(sql, (since,))


@mcp.tool()
def analyze_blocking_event(event_id: int, include_live: bool = True) -> dict:
    """Everything needed to diagnose a blocking episode: the worst recorded chain (flattened, head first,
    with statements, wait types/resources), and - if still active and include_live - live locks, input buffer
    and the job history of the head blocker. Interpret: the head blocker (level 0) is the root cause."""
    rows = db.query("SELECT * FROM blocking_events WHERE id=?", (event_id,))
    if not rows:
        return {"error": f"blocking event {event_id} not found"}
    ev = _loads(rows, "first_chain", "worst_chain")[0]
    out = {
        "event": {k: ev[k] for k in ("id", "head_session", "head_login", "head_program", "first_seen", "last_seen",
                                       "resolved_at", "max_wait_ms", "max_blocked")},
        "still_open": ev["resolved_at"] is None,
        "worst_chain_flat": flatten(ev["worst_chain"]["head"]),
        "first_chain_flat": flatten(ev["first_chain"]["head"]),
    }
    head = ev["worst_chain"]["head"]
    out["context_requests_at_start"] = db.query(
        "SELECT ts, session_id, command, elapsed_ms, logical_reads, wait_type, db, job_name, obj, "
        "substr(stmt,1,300) AS stmt FROM requests WHERE ts BETWEEN ? AND ? AND session_id = ? ORDER BY ts LIMIT 5",
        (ev["first_seen"] - 5, ev["first_seen"] + 5, ev["head_session"]))
    if include_live and not cfg.demo:
        try:
            if out["still_open"]:
                sets = live().session_detail(ev["head_session"])
                out["live_head"] = {"session": sets[0], "locks": sets[1][:60], "input_buffer": sets[2], "request": sets[3]}
            name = head.get("job_name")
            if name:
                out["head_job_history"] = live().job_history(name, 10)
        except Exception as e:
            out["live_error"] = f"{type(e).__name__}: {e}"
    out["already_diagnosed"] = {"analysis": ev.get("analysis"), "root_cause": ev.get("root_cause"),
                                "resolution": ev.get("resolution")} if ev.get("analysis") else None
    out["signature"] = ev.get("signature")
    out["similar_past_events"] = _similar(ev)
    out["analysis_hints"] = [
        "Level 0 in worst_chain_flat is the head blocker; fix/kill decisions concern that session only.",
        "LCK_M_SCH_M / LCK_M_SCH_S waits = schema locks (DDL such as DROP/CREATE INDEX vs. running queries).",
        "idle_blocker=true means a sleeping session holding an open transaction (missing COMMIT/ROLLBACK).",
        "Compare head elapsed_ms: a long ETL/job holding locks while DDL or reports queue behind it is a scheduling issue.",
    ]
    return _clip(out)


def _similar(ev: dict, limit: int = 10) -> list[dict]:
    rows = db.query(
        "SELECT id, first_seen, resolved_at, max_wait_ms, max_blocked, signature, root_cause, resolution, analysis "
        "FROM blocking_events WHERE id <> ? AND (signature = ? OR (head_program = ? AND head_program IS NOT NULL)) "
        "ORDER BY first_seen DESC LIMIT ?", (ev["id"], ev.get("signature"), ev.get("head_program"), limit))
    for r in rows:
        r["same_signature"] = r.pop("signature") == ev.get("signature")
        if r.get("analysis"):
            r["analysis"] = r["analysis"][:600]
    return rows


@mcp.tool()
def find_similar_incidents(event_id: int) -> dict:
    """Past blocking episodes with the same pattern (same head job/program, same victims and wait types),
    with the diagnosis/resolution saved for them. Use it to say 'this already happened N times, last time cause X'."""
    rows = db.query("SELECT * FROM blocking_events WHERE id=?", (event_id,))
    if not rows:
        return {"error": "event not found"}
    return {"event_id": event_id, "signature": rows[0]["signature"], "similar": _similar(rows[0], 20)}


@mcp.tool()
def get_incidents(days: int = 7, incident_id: int = 0) -> dict:
    """Incidents (grouped related alerts with probable root cause and event chain). With incident_id: the full chain plus
    similar past incidents and what was done about them. Read-only: actions are only taken by the user in the dashboard."""
    from . import incidents
    if incident_id:
        return incidents.get(db, incident_id) or {"error": "incident not found"}
    return {"incidents": incidents.listing(db, days)}


@mcp.tool()
def get_dependency_impact(node: str = "", query: str = "") -> dict:
    """Dependency map jobs -> procedures/packages -> tables/views -> cubes. With node (e.g. 'job:amilon_dw_load' or
    'table:amilon_dw_v4_0.dbo.dimcliente'): what it uses and who is hit if it fails or is late. With query: search nodes by name."""
    from . import deps
    g = deps.graph_from_db(db, cfg)
    if node:
        return deps.impact(g, node.lower()) or {"error": "node not found, search with query="}
    return {"summary": g.to_dict(), "nodes": deps.find(g, query, limit=40)}


@mcp.tool()
def get_plan_findings() -> dict:
    """Plan regressions from Query Store (slow plan vs best plan, with a readable diff), unused and redundant indexes, missing indexes.
    Read-only: scripts in the result are text for the user to review, never executed."""
    qs = db.get_kv("querystore") or {}
    return {"regressions": qs.get("regressions", []), "indexes": db.get_kv("indexes") or {},
            "missing_indexes": (db.get_kv("maintenance") or {}).get("missing_indexes", [])}


@mcp.tool()
def get_schedule_whatif(job: str, to: str = "") -> dict:
    """What-if on the schedule of a job (typical weekday, from history). With to='HH:MM': effect of moving it there (overlaps on shared tables,
    deadlines, producer/consumer order). Without: the best start times ranked. Nothing is changed."""
    from . import whatif
    try:
        return whatif.simulate(db, cfg, job, to) if to else whatif.suggest(db, cfg, job)
    except (KeyError, ValueError) as e:
        return {"error": str(e)}


@mcp.tool()
def save_analysis(kind: str, item_id: int, analysis: str, root_cause: str = "", resolution: str = "") -> dict:
    """Persist your diagnosis so it shows on the dashboard and is reused for similar incidents.
    kind: 'blocking' (item_id = blocking event id) or 'anomaly' (item_id = anomaly id).
    analysis: concise diagnosis (what happened, why, evidence). root_cause / resolution: one line each (blocking only)."""
    now = time.time()
    if kind == "blocking":
        n = db.execute("UPDATE blocking_events SET analysis=?, root_cause=?, resolution=?, analyzed_at=? WHERE id=?",
                       (analysis[:6000], root_cause[:500], resolution[:500], now, item_id))
    elif kind == "anomaly":
        db.execute("UPDATE anomalies SET analysis=?, analyzed_at=? WHERE id=?", (analysis[:6000], now, item_id))
    else:
        return {"error": "kind must be 'blocking' or 'anomaly'"}
    db.audit("claude", "save_analysis", None, {"kind": kind, "id": item_id})
    return {"ok": True, "kind": kind, "id": item_id}


@mcp.tool()
def list_undiagnosed(limit: int = 20, min_severity: str = "warning") -> dict:
    """Blocking events and anomalies that have no saved analysis yet (work queue for auto-diagnosis)."""
    sev = ("critical",) if min_severity == "critical" else ("warning", "critical")
    q = ",".join("?" * len(sev))
    return {
        "blocking_events": db.query(
            "SELECT id, head_session, head_program, first_seen, resolved_at, max_wait_ms, max_blocked, signature "
            "FROM blocking_events WHERE analysis IS NULL ORDER BY first_seen DESC LIMIT ?", (limit,)),
        "anomalies": db.query(
            f"SELECT id, ts, kind, severity, message FROM anomalies WHERE analysis IS NULL AND blocking_event_id IS NULL "
            f"AND severity IN ({q}) ORDER BY ts DESC LIMIT ?", (*sev, limit)),
    }


@mcp.tool()
def get_powerbi_status(only_problems: bool = False) -> dict:
    """Power BI (sezione PBI Monitor di QOA): stato dell'ultimo refresh di ogni dataset monitorato, falliti e in corso,
    durata rispetto alla mediana. Letto dallo storico locale aggiornato dal poller del monitor."""
    from .pbi.store import PbiStore
    st = PbiStore(db)
    latest = st.latest_refresh()
    out = []
    for d in st.monitored():
        lr = latest.get(d["dataset_id"]) or {}
        if only_problems and lr.get("status") not in ("Failed", "Disabled", "Unknown"):
            continue
        out.append({"dataset_id": d["dataset_id"], "dataset": d["dataset_name"], "workspace": d["workspace_name"], "status": lr.get("status"),
                    "start": lr.get("start_ts"), "end": lr.get("end_ts"), "error": (lr.get("error_message") or "")[:400],
                    "p90_min": st.p90_minutes(d["dataset_id"])})
    return _clip({"poll": db.get_kv("pbi_status"), "datasets": out})


@mcp.tool()
def get_powerbi_dataset(dataset_id: str) -> dict:
    """Dettaglio di un dataset Power BI: storico refresh, tabelle e job SQL Agent che lo alimentano (ultimo stato letto),
    log dell'orchestrazione. Usalo per capire perché un refresh è fallito o lento."""
    from .pbi.store import PbiStore
    st = PbiStore(db)
    d = st.dataset(dataset_id)
    if not d:
        return {"error": "dataset non trovato"}
    return _clip({"dataset": d, "history": st.durations(dataset_id, 30), "tables_jobs": db.get_kv(f"pbi_tj:{dataset_id}"),
                  "linked_tables": st.dataset_tables(dataset_id), "log": st.logs(40, dataset_id=dataset_id)})


@mcp.tool()
def get_powerbi_errors(days: int = 14) -> list[dict]:
    """Errori dei refresh Power BI raggruppati per causa (messaggio normalizzato) negli ultimi N giorni: quante volte,
    quali dataset, primo e ultimo caso, e un suggerimento sul tipo di problema (credenziali, gateway, timeout, memoria...)."""
    from .pbi.insights import error_groups
    return _clip(error_groups(db, max(1, min(90, days)))[:30])


@mcp.tool()
def get_anomalies(minutes: int = 1440, unacknowledged_only: bool = False) -> list[dict]:
    """Detected anomalies (blocking, long_running, spike, memory_pressure), newest first."""
    since = time.time() - minutes * 60
    sql = ("SELECT * FROM anomalies WHERE ts >= ?" + (" AND acknowledged=0" if unacknowledged_only else "")
           + " ORDER BY ts DESC LIMIT 100")
    return _loads(db.query(sql, (since,)), "details")


@mcp.tool()
def get_anomaly(anomaly_id: int) -> dict:
    """One anomaly with its details, plus metrics and requests around the time it was raised."""
    rows = _loads(db.query("SELECT * FROM anomalies WHERE id=?", (anomaly_id,)), "details")
    if not rows:
        return {"error": "anomaly not found"}
    a = rows[0]
    a["metrics_around"] = db.query("SELECT * FROM metrics WHERE ts BETWEEN ? AND ? ORDER BY ts",
                                   (a["ts"] - 300, a["ts"] + 120))[::3]
    a["top_requests_at_time"] = db.query(
        "SELECT session_id, command, elapsed_ms, cpu_time, logical_reads, wait_type, db, job_name, obj, "
        "substr(stmt,1,300) AS stmt FROM requests WHERE ts = (SELECT MAX(ts) FROM requests WHERE ts <= ?) "
        "ORDER BY cpu_time DESC LIMIT 15", (a["ts"],))
    return _clip(a)


@mcp.tool()
def get_metrics_history(minutes: int = 60, max_points: int = 120) -> list[dict]:
    """CPU, batch/s, PLE, connections, blocked sessions over time (downsampled)."""
    rows = db.query("SELECT * FROM metrics WHERE ts >= ? ORDER BY ts", (time.time() - minutes * 60,))
    step = max(1, len(rows) // max_points)
    return rows[::step]


@mcp.tool()
def get_wait_stats(minutes: int = 30, top: int = 15) -> list[dict]:
    """Top (non-benign) wait types accumulated over the period."""
    return db.query("SELECT wait_type, SUM(delta_ms) AS total_ms, SUM(delta_tasks) AS tasks FROM waits "
                    "WHERE ts >= ? GROUP BY wait_type ORDER BY total_ms DESC LIMIT ?", (time.time() - minutes * 60, top))


@mcp.tool()
def get_request_history(minutes: int = 15, session_id: int = 0, min_elapsed_seconds: int = 0, limit: int = 100) -> list[dict]:
    """Past samples of active requests (use session_id=0 for all). Statements clipped to 600 chars."""
    sql = ("SELECT ts, session_id, status, command, elapsed_ms, cpu_time, logical_reads, wait_type, wait_time, "
           "blocking_session_id, db, login_name, job_name, obj, substr(stmt,1,600) AS stmt FROM requests "
           "WHERE ts >= ? AND elapsed_ms >= ?" + (" AND session_id = ?" if session_id else "")
           + " ORDER BY ts DESC LIMIT ?")
    params = (time.time() - minutes * 60, min_elapsed_seconds * 1000) + ((session_id,) if session_id else ()) + (limit,)
    return db.query(sql, params)


@mcp.tool()
def get_job_baselines(job_name: str = "") -> dict:
    """Typical duration per SQL Agent job (median / p90 / max, failure rate over the history window),
    currently running jobs vs their baseline, and recent failures."""
    sql = "SELECT job, n, median_s, p90_s, max_s, fail_rate FROM job_baselines" + (" WHERE job = ?" if job_name else " ORDER BY median_s DESC LIMIT 60")
    base = db.query(sql, (job_name,) if job_name else ())
    snap = db.get_kv("live") or {}
    bmap = {b["job"]: b for b in db.query("SELECT * FROM job_baselines")}
    running = []
    for r in snap.get("requests", []):
        j = r.get("job_name")
        if j and (not job_name or j == job_name):
            b = bmap.get(j)
            running.append({"job": j, "session_id": r["session_id"], "elapsed_s": (r.get("total_elapsed_time") or 0) / 1000,
                            "median_s": b and b["median_s"], "ratio_vs_median": b and ((r.get("total_elapsed_time") or 0) / 1000) / max(b["median_s"], 1)})
    fails = db.query("SELECT job, run_start, dur_s FROM job_failures WHERE (? = '' OR job = ?) ORDER BY run_start DESC LIMIT 20", (job_name, job_name))
    return {"baselines": base, "running_now": running, "recent_failures": fails}


@mcp.tool()
def get_deadlocks(limit: int = 5, include_xml: bool = False) -> list[dict]:
    """Recent deadlocks captured from the system_health session (summary; full XML graph if include_xml)."""
    cols = "key, ts, summary" + (", xml" if include_xml else "")
    rows = db.query(f"SELECT {cols} FROM deadlocks ORDER BY ts DESC LIMIT ?", (limit,))
    return _clip(rows)


@mcp.tool()
def get_resource_snapshot() -> dict:
    """Latest resource picture: log % used per DB (+ log_reuse_wait), tempdb top sessions, version store,
    idle sessions with open transactions, memory grants waiting, and I/O latency per DB over the last interval."""
    r = db.get_kv("resources")
    if not r:
        return {"error": "no resource sample yet (slow collector runs every slow_interval_sec)"}
    r["age_seconds"] = round(time.time() - r["ts"], 1)
    r["log_pct"] = sorted(r.get("log_pct", []), key=lambda x: -x["pct_log_used"])[:10]
    return _clip(r)


@mcp.tool()
def get_io_history(minutes: int = 60) -> list[dict]:
    """Average read/write latency per database over the period (weighted by I/O count), worst first."""
    return analytics.io_history(db, minutes)


@mcp.tool()
def get_top_queries_window(minutes: int = 60, order_by: str = "cpu", n: int = 15) -> list[dict]:
    """Heaviest statements *within the last N minutes* (delta of dm_exec_query_stats snapshots taken every 5 min),
    unlike get_top_queries which is cumulative since the plan was cached. order_by: cpu | reads | elapsed | execs."""
    return analytics.window_top_queries(db, minutes, order_by, n)


@mcp.tool()
def get_audit_log(limit: int = 30) -> list[dict]:
    """Audit trail of actions taken through this server (analyses saved, kill requests/refusals/executions)."""
    return db.query("SELECT * FROM audit ORDER BY ts DESC LIMIT ?", (limit,))


# ------------------------------------------------------------------ live SQL Server
@mcp.tool()
def get_session_detail(session_id: int) -> dict:
    """Live: session info, held/waiting locks, input buffer (full batch text) and current request."""
    sets = live().session_detail(session_id)
    return _clip({"session": sets[0], "locks": sets[1], "input_buffer": sets[2], "request": sets[3]})


@mcp.tool()
def get_query_plan(session_id: int, max_chars: int = 60000) -> dict:
    """Live: XML execution plan of the session's current request (may be empty if the request ended)."""
    plan = live().query_plan(session_id)
    return {"session_id": session_id, "plan": (plan or "")[:max_chars], "truncated": bool(plan and len(plan) > max_chars)}


@mcp.tool()
def get_plan_summary(session_id: int) -> dict:
    """Live: compact tuning summary of the session's current plan - warnings (spills, implicit conversions,
    missing stats), missing-index suggestions, scans, costliest operators, DOP and memory grant. Prefer this to get_query_plan."""
    plan = live().query_plan(session_id)
    if not plan:
        return {"error": "no plan available (request finished or plan not cached)"}
    return _clip(summarize_plan(plan))


@mcp.tool()
def request_kill_session(session_id: int, reason: str, force: bool = False) -> dict:
    """Step 1 of 2. Prepares a KILL of a session and returns an impact preview plus a confirmation token.
    Refuses system/own/protected sessions and sessions with a large open transaction (long rollback) unless force.
    Disabled unless allow_kill is true in config.json. NEVER call confirm_kill_session without explicit user approval."""
    return _killguard().request(session_id, reason, force)


@mcp.tool()
def confirm_kill_session(token: str) -> dict:
    """Step 2 of 2. Executes the KILL prepared by request_kill_session. Only after the user explicitly approved
    the preview (target, impact, rollback estimate). Token expires after kill_token_ttl_sec and is single-use."""
    return _killguard().confirm(token)


def _killguard() -> KillGuard:
    global _guard
    if _guard is None:
        _guard = KillGuard(cfg, db, live())
    return _guard


@mcp.tool()
def get_top_queries(n: int = 15, order_by: str = "cpu") -> list[dict]:
    """Live: heaviest cached statements. order_by: cpu | reads | elapsed | avg_cpu."""
    rows = live().top_queries(n, order_by)
    for r in rows:
        r["stmt"] = (r.get("stmt") or "")[:800]
    return rows


@mcp.tool()
def get_job_history(job_name: str = "", n: int = 30) -> list[dict]:
    """Live: SQL Agent job step history (empty job_name = all jobs). run_status: 0 failed, 1 ok, 2 retry, 3 cancelled."""
    return live().job_history(job_name, n)


@mcp.tool()
def run_diagnostic_query(sql: str, database: str = "master", max_rows: int = 200) -> dict:
    """Live: run a read-only diagnostic query (SELECT / WITH / EXEC of safe procs) as the current Windows user.
    Data-modifying statements are rejected. Returns up to max_rows rows per result set."""
    sets = live().run_checked(sql, database, max_rows)
    return _clip({"result_sets": sets})


# ------------------------------------------------------------------ prompts (one-shot workflows)
@mcp.tool()
def get_job_ranking(days: int = 30) -> dict:
    """Job ranking over the monitor's own copy of the SQL Agent history: runs, failure rate, median/p95 duration,
    trend of the last 7 days, outliers, overlap share, CPU/reads/blocked time per run (where request samples exist)."""
    return _clip(job_analysis.ranking(db, days))


@mcp.tool()
def get_job_analysis(job_name: str, days: int = 30) -> dict:
    """Everything known about one job: runs over time (with outliers and overlapping jobs), step durations and trend,
    resources per run, dominant waits, statements, blocking as blocker/victim, schedule, chained jobs and the
    rule-based recommendations ranked by expected saving."""
    d = job_analysis.detail(db, job_name, days)
    d["runs"] = d["runs"][-120:]
    d.pop("step_stack", None)
    return _clip(d)


@mcp.tool()
def get_job_recommendations(days: int = 30, job_name: str = "") -> dict:
    """Rule-based improvement proposals for all jobs (or one), ordered by expected weekly saving in minutes."""
    r = job_analysis.recommendations(db, days)
    if job_name:
        r["items"] = [i for i in r["items"] if i["job"] == job_name]
    return _clip(r)


@mcp.tool()
def get_job_plans(job_name: str, include_plan_summary: bool = True) -> dict:
    """Live: cumulative stats and cached plans of the procedures/statements a job runs (sys.dm_exec_procedure_stats /
    dm_exec_query_stats), with a compact summary of the plan of the most expensive statements (scans, warnings,
    memory grant, estimate errors). Read-only."""
    return _clip(job_analysis.live_plans(live(), db, job_name, include_plan_summary))


@mcp.prompt()
def diagnose_blocking(event_id: int) -> str:
    """Full diagnosis of a blocking episode, saved for future matching."""
    return (f"Diagnose blocking event #{event_id}: call analyze_blocking_event, then if needed get_session_detail / "
            f"get_plan_summary on the head blocker and get_job_baselines for the jobs involved. Explain the root cause, "
            f"who is the head blocker and why it holds locks, whether it already happened (find_similar_incidents), and "
            f"propose a fix (scheduling, index, isolation level, query change). Finish with save_analysis(kind='blocking', "
            f"item_id={event_id}, ...). Do not kill anything unless I ask.")


@mcp.prompt()
def why_is_it_slow(job_or_procedure: str) -> str:
    """Investigate why a job/procedure is slower than usual."""
    return (f"Investigate why '{job_or_procedure}' is slow right now: get_job_baselines(job_name) for its normal duration, "
            f"get_live_snapshot for its current waits, get_session_detail and get_plan_summary for its session, "
            f"get_resource_snapshot / get_io_history for I/O, log or tempdb pressure, and get_top_queries_window for its "
            f"heaviest statements. Conclude with the most likely cause and concrete next steps.")


@mcp.prompt()
def analyze_job(job_name: str) -> str:
    """Analysis of one job and what to do to improve it (history, steps, overlaps, plans)."""
    return (f"Analyze the SQL Agent job '{job_name}': get_job_analysis(job_name) first, then get_job_plans for the procedures it runs, "
            f"and verify the rule-based recommendations with evidence (waits, plans, blocking, overlapping jobs). Explain why it is slow or "
            f"failing, which step/statement costs most, whether another job collides with it and a better schedule, and propose concrete "
            f"fixes with expected saving. Read-only: do not change anything.")


@mcp.prompt()
def health_check() -> str:
    """Overall server health report."""
    return ("Give me a health report of the SQL Server: get_live_snapshot, get_anomalies (last 24h), list_blocking_events, "
            "get_resource_snapshot, get_io_history, get_job_baselines (running vs usual, failures), get_deadlocks and "
            "get_top_queries_window(minutes=240). Summarize what needs attention, ranked by urgency, with evidence.")


@mcp.prompt()
def auto_diagnose() -> str:
    """Work through everything that has no saved diagnosis yet."""
    return ("Call list_undiagnosed. For each blocking event follow the diagnose_blocking workflow; for each anomaly "
            "gather context with get_anomaly and the relevant tools, then persist a short diagnosis with save_analysis. "
            "Finish with a summary of what you found. Read-only: never kill sessions.")


def main():
    if os.environ.get("QOA_MCP_COLLECTOR") == "1" and not cfg.demo:
        Collector(cfg, db).start()  # run the collector inside this process (only if the dashboard is not running)
    mcp.run()


if __name__ == "__main__":
    main()
