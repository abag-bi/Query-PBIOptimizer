"""Copy of the SQL Agent job history kept by the monitor.

* Every `job_history_refresh_sec` the new rows of msdb.dbo.sysjobhistory (instance_id > last copied) are stored in
  job_runs (one row per execution, step_id = 0) and job_steps (one row per step). The copy survives msdb's own purge.
* When a run finishes, its resource usage is computed from the request samples taken while it was running (CPU,
  reads, writes, waits, time blocked, statements/procedures, sessions it blocked) and saved with the run.
* Job definitions (steps, commands, schedules) are refreshed hourly and kept in kv 'job_defs'.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime

from . import ssis
from .storage import Storage

_INVOKED = re.compile(r"invoked by (Schedule \d+ \(([^)]*)\)|User [^.]+|Job [^.]+|Alerter[^.]*|[A-Za-z]+)", re.I)
_LAST_STEP = re.compile(r"last step to run was step (\d+)", re.I)
_STARTED = re.compile(r"Job '([^']+)' started successfully", re.I)
_EXEC = re.compile(r"\bEXEC(?:UTE)?\s+(?:@\w+\s*=\s*)?((?:\[[^\]]+\]|[\w#$]+)(?:\.(?:\[[^\]]+\]|[\w#$]*)){0,3})", re.I)
_SYS_PROCS = {"sp_start_job", "sp_msforeachdb", "sp_executesql", "sp_send_dbmail", "xp_cmdshell", "sp_msforeachtable"}


def agent_ts(run_date: int, run_time: int) -> float | None:
    """msdb int date (yyyymmdd) + int time (hhmmss) -> epoch seconds (local time of this PC, same as the server)."""
    try:
        d, t = int(run_date), int(run_time)
        return datetime(d // 10000, d // 100 % 100, d % 100, t // 10000, t // 100 % 100, t % 100).timestamp()
    except (TypeError, ValueError):
        return None


def agent_dur(run_duration: int) -> int:
    d = int(run_duration or 0)
    return d // 10000 * 3600 + d // 100 % 100 * 60 + d % 100


def invoked_by(message: str | None) -> str | None:
    m = _INVOKED.search(message or "")
    if not m:
        return None
    if m.group(2):
        return "schedule: " + m.group(2)
    return m.group(1)[:80]


def procedures_in(command: str | None) -> list[str]:
    """Procedure names called by a T-SQL step (EXEC dbo.x / EXEC [db].[dbo].[x]); system helpers are skipped."""
    out = []
    for m in _EXEC.finditer(command or ""):
        name = m.group(1).split(".")[-1].strip("[]")
        if name and name.lower() not in _SYS_PROCS and name not in out and not name.startswith("@"):
            out.append(name)
    return out


def started_jobs(text: str | None) -> list[str]:
    """Jobs started by this one (sp_start_job in the command, or 'Job X started successfully' in the step message)."""
    out = set(_STARTED.findall(text or ""))
    for m in re.finditer(r"sp_start_job\s+(?:@job_name\s*=\s*)?N?'([^']+)'", text or "", re.I):
        out.add(m.group(1))
    return sorted(out)


# ------------------------------------------------------------------ ingestion
def local_rows(db: Storage, a: int, b: int) -> int:
    """Rows of the server history we hold for instance_id in [a, b] (outcome rows + step rows)."""
    return (db.query("SELECT COUNT(*) c FROM job_runs WHERE instance_id BETWEEN ? AND ?", (a, b))[0]["c"]
            + db.query("SELECT COUNT(*) c FROM job_steps WHERE instance_id BETWEEN ? AND ?", (a, b))[0]["c"])


def last_instance(db: Storage) -> int:
    return int(db.get_kv("jobhist_last_instance") or 0)


def ingest(db: Storage, rows: list[dict], now: float, poll_s: float, sample_days: float) -> dict:
    """Store new sysjobhistory rows (ordered by instance_id). Returns {'runs': [...new finished runs], 'steps': n}."""
    new_runs, n_steps = [], 0
    last = last_instance(db)
    for off in range(0, len(rows), 2000):          # chunks: the SQLite lock is released between them (sampling keeps writing)
        with db._lock:
            c = db.conn
            for r in rows[off:off + 2000]:
                iid = int(r["instance_id"])
                last = max(last, iid)
                start = agent_ts(r["run_date"], r["run_time"])
                if start is None:
                    continue
                dur = agent_dur(r["run_duration"])
                msg = (r.get("message") or "")[:1200]
                if int(r["step_id"]) == 0:
                    ls = _LAST_STEP.search(msg)
                    cur = c.execute("INSERT OR IGNORE INTO job_runs(instance_id,job,run_start,run_end,dur_s,status,retries,message,invoked_by,last_step) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (iid, r["job"], start, start + dur, dur, int(r["run_status"]), int(r.get("retries") or 0), msg,
                               invoked_by(msg), int(ls.group(1)) if ls else None))
                    # the steps of this execution are the job's unassigned steps that precede the outcome row
                    c.execute("UPDATE job_steps SET run_id=? WHERE job=? AND run_id IS NULL AND instance_id < ? AND run_start >= ?",
                              (iid, r["job"], iid, start - 1))
                    if cur.rowcount == 1:   # a row already stored (re-read after a resync) is not a new run
                        new_runs.append({"instance_id": iid, "job": r["job"], "run_start": start, "run_end": start + dur,
                                         "dur_s": dur, "status": int(r["run_status"])})
                else:
                    n_steps += 1
                    c.execute("INSERT OR IGNORE INTO job_steps(instance_id,job,run_id,step_id,step_name,run_start,dur_s,status,retries,message) "
                              "VALUES(?,?,NULL,?,?,?,?,?,?,?)",
                              (iid, r["job"], int(r["step_id"]), r.get("step_name"), start, dur, int(r["run_status"]),
                               int(r.get("retries") or 0), msg))
            c.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", ("jobhist_last_instance", json.dumps(last)))
            c.commit()
    # resource usage of the runs that ended while request samples are still available
    horizon = now - sample_days * 86400
    for run in new_runs:
        if run["run_end"] >= horizon:
            st = run_stats(db, run["job"], run["run_start"], run["run_end"], poll_s)
            if st:
                db.execute("UPDATE job_runs SET stats=? WHERE instance_id=?", (json.dumps(st), run["instance_id"]))
    db.set_kv("jobhist_sync", {"ts": now, "rows": len(rows), "runs": len(new_runs), "steps": n_steps, "last_instance": last})
    return {"runs": new_runs, "steps": n_steps}


def run_stats(db: Storage, job: str, start: float, end: float, poll_s: float) -> dict | None:
    """Resources used by one execution, from the 5-second request samples taken while it ran."""
    rows = db.query("SELECT ts, session_id, cpu_time, elapsed_ms, logical_reads, writes, blocking_session_id, wait_type, "
                    "db, obj, stmt FROM requests WHERE job_name=? AND ts BETWEEN ? AND ?", (job, start - 2, end + poll_s * 2))
    if not rows:
        return None
    req: dict[tuple, dict] = {}
    waits: dict[str, int] = {}
    objs: dict[str, int] = {}
    dbs: dict[str, int] = {}
    blocked = 0
    stamps = set()
    for r in rows:
        stamps.add(round(r["ts"]))
        key = (r["session_id"], round(r["ts"] - (r["elapsed_ms"] or 0) / 1000, -1))
        q = req.setdefault(key, {"cpu": 0, "reads": 0, "writes": 0})
        q["cpu"] = max(q["cpu"], r["cpu_time"] or 0)
        q["reads"] = max(q["reads"], r["logical_reads"] or 0)
        q["writes"] = max(q["writes"], r["writes"] or 0)
        if r["wait_type"]:
            waits[r["wait_type"]] = waits.get(r["wait_type"], 0) + 1
        if (r["blocking_session_id"] or 0) > 0:
            blocked += 1
        label = r["obj"] or ((r["stmt"] or "").strip().replace("\n", " ")[:90] or "?")
        objs[label] = objs.get(label, 0) + 1
        if r["db"]:
            dbs[r["db"]] = dbs.get(r["db"], 0) + 1
    n = len(rows)
    ev = db.query("SELECT COUNT(*) n, MAX(max_blocked) mb, MAX(max_wait_ms) mw FROM blocking_events "
                  "WHERE head_program=? AND first_seen BETWEEN ? AND ?", (job, start - 5, end + 5))[0]
    dur = max(end - start, 1)
    return {
        "samples": n, "coverage": min(1.0, len(stamps) * poll_s / dur),
        "cpu_s": round(sum(q["cpu"] for q in req.values()) / 1000, 1),
        "reads": sum(q["reads"] for q in req.values()), "writes": sum(q["writes"] for q in req.values()),
        "blocked_s": round(blocked * poll_s), "waits": {k: v * poll_s for k, v in sorted(waits.items(), key=lambda x: -x[1])[:6]},
        "objects": [{"name": k, "share": round(v / n, 3)} for k, v in sorted(objs.items(), key=lambda x: -x[1])[:6]],
        "dbs": [k for k, _ in sorted(dbs.items(), key=lambda x: -x[1])[:5]],
        "blocked_others": ev["n"] or 0, "max_victims": ev["mb"] or 0, "max_victim_wait_ms": ev["mw"] or 0,
    }


def backfill_stats(db: Storage, now: float, poll_s: float, sample_days: float, limit: int = 300) -> int:
    """Compute stats for finished runs still inside the request retention that do not have them yet (first start)."""
    rows = db.query("SELECT instance_id, job, run_start, run_end FROM job_runs WHERE stats IS NULL AND run_end >= ? "
                    "ORDER BY run_start DESC LIMIT ?", (now - sample_days * 86400, limit))
    done = 0
    for r in rows:
        st = run_stats(db, r["job"], r["run_start"], r["run_end"], poll_s)
        db.execute("UPDATE job_runs SET stats=? WHERE instance_id=?", (json.dumps(st or {"samples": 0}), r["instance_id"]))
        done += 1
    return done


# ------------------------------------------------------------------ definitions (steps, commands, schedules)
_FREQ = {1: "una volta", 4: "giornaliero", 8: "settimanale", 16: "mensile", 32: "mensile (relativo)", 64: "all'avvio di SQL Agent",
         128: "quando la CPU è inattiva"}
_DAYS = ["dom", "lun", "mar", "mer", "gio", "ven", "sab"]


def _hhmm(t: int | None) -> str:
    t = int(t or 0)
    return f"{t // 10000:02d}:{t // 100 % 100:02d}"


def describe_schedule(s: dict) -> str:
    ft = int(s.get("freq_type") or 0)
    txt = _FREQ.get(ft, f"tipo {ft}")
    if ft == 4 and int(s.get("freq_interval") or 1) > 1:
        txt = f"ogni {s['freq_interval']} giorni"
    if ft == 8:
        days = [d for i, d in enumerate(_DAYS) if int(s.get("freq_interval") or 0) & (1 << i)]
        txt += " (" + ",".join(days) + ")"
    if ft == 16:
        txt += f" (giorno {s.get('freq_interval')})"
    sub, every = int(s.get("freq_subday_type") or 1), int(s.get("freq_subday_interval") or 0)
    if sub == 1:
        txt += f" alle {_hhmm(s.get('active_start_time'))}"
    else:
        unit = {2: "s", 4: "min", 8: "h"}.get(sub, "?")
        txt += f" ogni {every} {unit} dalle {_hhmm(s.get('active_start_time'))} alle {_hhmm(s.get('active_end_time'))}"
    if not s.get("enabled"):
        txt += " [disabilitata]"
    return txt


def build_definitions(steps: list[dict], schedules: list[dict], now: float) -> dict:
    jobs: dict[str, dict] = {}
    for r in steps:
        j = jobs.setdefault(r["job"], {"job": r["job"], "enabled": bool(r.get("enabled")), "category": r.get("category"),
                                       "owner": r.get("owner"), "description": r.get("description"), "steps": [],
                                       "schedules": [], "procedures": [], "starts_jobs": []})
        if r.get("step_id") is None:
            continue
        procs = procedures_in(r.get("command")) if (r.get("subsystem") or "").upper() == "TSQL" else []
        pk = ssis.packages_in(r.get("command")) if (r.get("subsystem") or "").upper() == "SSIS" else []
        for x in pk:
            if x not in j.setdefault("packages", []):
                j["packages"].append(x)
        j["steps"].append({"step_id": r["step_id"], "step_name": r.get("step_name"), "subsystem": r.get("subsystem"),
                           "database": r.get("database_name"), "command": r.get("command"), "procedures": procs, "packages": pk,
                           "on_fail": r.get("on_fail_action"), "retry_attempts": r.get("retry_attempts")})
        for p in procs:
            if p not in j["procedures"]:
                j["procedures"].append(p)
        for s in started_jobs(r.get("command")):
            if s not in j["starts_jobs"]:
                j["starts_jobs"].append(s)
    for s in schedules:
        j = jobs.get(s["job"])
        if not j:
            continue
        nxt = agent_ts(s.get("next_run_date") or 0, s.get("next_run_time") or 0) if s.get("next_run_date") else None
        j["schedules"].append({"name": s.get("schedule"), "enabled": bool(s.get("enabled")), "text": describe_schedule(s),
                               "next_run": nxt, "freq_type": s.get("freq_type"), "start": _hhmm(s.get("active_start_time")),
                               "end": _hhmm(s.get("active_end_time")), "subday_type": s.get("freq_subday_type"),
                               "subday_interval": s.get("freq_subday_interval")})
    return {"ts": now, "jobs": jobs}


def definitions(db: Storage) -> dict:
    return (db.get_kv("job_defs") or {}).get("jobs", {})


# ------------------------------------------------------------------ demo history (for the demo source / tests)
def demo_rows(now: float, days: int = 35, start_instance: int = 1) -> list[dict]:
    """Plausible sysjobhistory rows: a nightly DW load that got slower last week, a job that collides with it, a job
    failing every morning, an hourly export."""
    import random
    rnd = random.Random(11)
    out: list[dict] = []
    iid = start_instance
    base = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def emit(job, steps, start, status_fail_step=None, invoked="Schedule 12 (Daily)"):
        nonlocal iid
        t = start
        ok = 1
        for k, (name, dur) in enumerate(steps, 1):
            st = 0 if status_fail_step == k else 1
            d = datetime.fromtimestamp(t)
            out.append({"instance_id": iid, "job": job, "step_id": k, "step_name": name, "run_status": st,
                        "run_date": int(d.strftime("%Y%m%d")), "run_time": int(d.strftime("%H%M%S")),
                        "run_duration": _enc(dur), "retries": 0, "sql_severity": 16 if st == 0 else 0,
                        "message": ("Executed as user: ECRMITALIA\\xlcubedpool. Violation of PRIMARY KEY constraint 'PK_Users'. "
                                    "Cannot insert duplicate key in object 'dbo.SpiikyUsers'. [SQLSTATE 23000] (Error 2627). The step failed.")
                        if st == 0 else "Executed as user: ECRMITALIA\\xlcubedpool. The step succeeded."})
            iid += 1
            t += dur
            if st == 0:
                ok = 0
                break
        d = datetime.fromtimestamp(start)
        out.append({"instance_id": iid, "job": job, "step_id": 0, "step_name": "(Job outcome)", "run_status": ok,
                    "run_date": int(d.strftime("%Y%m%d")), "run_time": int(d.strftime("%H%M%S")),
                    "run_duration": _enc(int(t - start)), "retries": 0, "sql_severity": 0,
                    "message": f"The job {'succeeded' if ok else 'failed'}.  The Job was invoked by {invoked}.  The last step to run was step {k} ({name})."})
        iid += 1

    for day in range(days, -1, -1):
        d0 = base - day * 86400
        recent = day < 7
        # nightly load: step 2 grew ~70% in the last week (and now runs into the 3:30 report)
        s2 = int(3000 * (1.7 if recent else 1.0) * rnd.uniform(0.95, 1.05))
        load = [("Staging", int(900 * rnd.uniform(0.9, 1.1))), ("usp_CaricaFactVoucher", s2), ("usp_AggiornaDimensioni", int(300 * rnd.uniform(0.8, 1.2)))]
        if d0 + 2 * 3600 < now - sum(x[1] for x in load):
            emit("Amilon_DW_Load", load, d0 + 2 * 3600)
        # report job starting at 3:30 -> overlaps the load; slower when it does
        overl = d0 + 3.5 * 3600 < d0 + 2 * 3600 + sum(x[1] for x in load)
        rep = int(1800 * (1.8 if overl else 1.0) * rnd.uniform(0.9, 1.1))
        if d0 + 3.5 * 3600 + rep < now:
            emit("GeneraCheckCliente", [("GeneraCheckCliente", rep)], d0 + 3.5 * 3600)
        if d0 + 6.25 * 3600 + 5 < now:
            emit("Align_Spiiky_Users", [("Allinea utenti", 2)], d0 + 6.25 * 3600, status_fail_step=1 if day % 7 != 3 else None)
        for h in range(7, 20):
            t = d0 + h * 3600
            if t + 120 < now:
                emit("Zucchetti_Export_HOURLY", [("Export", int(60 * rnd.uniform(0.5, 1.6)))], t, invoked="Schedule 29 (Hourly)")
    return out


def _enc(sec: int) -> int:
    sec = int(sec)
    return sec // 3600 * 10000 + sec // 60 % 60 * 100 + sec % 60


def demo_definitions(now: float) -> dict:
    steps = [
        {"job": "Amilon_DW_Load", "enabled": 1, "category": "DW", "owner": "sa", "step_id": 1, "step_name": "Staging", "subsystem": "TSQL",
         "database_name": "Amilon_DW_v4_0", "command": "EXEC dbo.usp_Staging", "on_fail_action": 2, "retry_attempts": 0},
        {"job": "Amilon_DW_Load", "enabled": 1, "category": "DW", "owner": "sa", "step_id": 2, "step_name": "usp_CaricaFactVoucher", "subsystem": "TSQL",
         "database_name": "Amilon_DW_v4_0", "command": "EXEC dbo.usp_CaricaFactVoucher @full = 0", "on_fail_action": 2, "retry_attempts": 0},
        {"job": "Amilon_DW_Load", "enabled": 1, "category": "DW", "owner": "sa", "step_id": 3, "step_name": "usp_AggiornaDimensioni", "subsystem": "TSQL",
         "database_name": "Amilon_DW_v4_0", "command": "EXEC dbo.usp_AggiornaDimensioni\nEXEC msdb.dbo.sp_start_job N'GeneraCheckCliente'", "on_fail_action": 2, "retry_attempts": 0},
        {"job": "GeneraCheckCliente", "enabled": 1, "category": None, "owner": "sa", "step_id": 1, "step_name": "GeneraCheckCliente", "subsystem": "TSQL",
         "database_name": "Amilon_Analisi", "command": "EXEC dbo.GeneraCheckCliente", "on_fail_action": 2, "retry_attempts": 0},
        {"job": "Align_Spiiky_Users", "enabled": 1, "category": None, "owner": "sa", "step_id": 1, "step_name": "Allinea utenti", "subsystem": "TSQL",
         "database_name": "Amilon_MS", "command": "INSERT INTO dbo.SpiikyUsers SELECT * FROM stg.SpiikyUsers", "on_fail_action": 2, "retry_attempts": 0},
        {"job": "Zucchetti_Export_HOURLY", "enabled": 1, "category": None, "owner": "sa", "step_id": 1, "step_name": "Export", "subsystem": "TSQL",
         "database_name": "Amilon_Analisi", "command": "EXEC dbo.usp_ExportZucchetti", "on_fail_action": 2, "retry_attempts": 0},
        {"job": "Zucchetti_Export_HOURLY", "enabled": 1, "category": None, "owner": "sa", "step_id": 2, "step_name": "Carica pacchetto", "subsystem": "SSIS",
         "database_name": "master", "command": '/ISSERVER "\\"\\SSISDB\\DW\\Caricamenti\\Carica_Voucher.dtsx\\"" /SERVER AMLSQLBI', "on_fail_action": 2, "retry_attempts": 0},
    ]
    sch = [{"job": "Amilon_DW_Load", "schedule": "Daily", "enabled": 1, "freq_type": 4, "freq_interval": 1, "freq_subday_type": 1,
            "freq_subday_interval": 0, "active_start_time": 20000, "active_end_time": 235959, "next_run_date": None, "next_run_time": None},
           {"job": "GeneraCheckCliente", "schedule": "Daily", "enabled": 1, "freq_type": 4, "freq_interval": 1, "freq_subday_type": 1,
            "freq_subday_interval": 0, "active_start_time": 33000, "active_end_time": 235959, "next_run_date": None, "next_run_time": None},
           {"job": "Align_Spiiky_Users", "schedule": "Daily", "enabled": 1, "freq_type": 4, "freq_interval": 1, "freq_subday_type": 1,
            "freq_subday_interval": 0, "active_start_time": 61500, "active_end_time": 235959, "next_run_date": None, "next_run_time": None},
           {"job": "Zucchetti_Export_HOURLY", "schedule": "Hourly", "enabled": 1, "freq_type": 4, "freq_interval": 1, "freq_subday_type": 8,
            "freq_subday_interval": 1, "active_start_time": 70000, "active_end_time": 190000, "next_run_date": None, "next_run_time": None}]
    return build_definitions(steps, sch, now)
