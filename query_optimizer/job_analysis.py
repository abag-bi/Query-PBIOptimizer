"""'Analisi job' view: ranking, per-job detail and ranked recommendations, computed from the job history kept by the
monitor (job_runs / job_steps), the resources sampled while each run was going, blocking events and the
maintenance checks. Pure SQLite reads: nothing here touches SQL Server."""
from __future__ import annotations

import json
import statistics
import time
from datetime import datetime

from . import job_history, ssis as ssis_mod
from .storage import Storage

STATUS = {0: "fallito", 1: "ok", 2: "retry", 3: "annullato", 4: "in corso"}
WAIT_CLASS = [
    ("PAGEIOLATCH", "letture da disco", "io"), ("WRITELOG", "scrittura del log", "log"), ("LCK_M", "lock (blocchi)", "lock"),
    ("CXPACKET", "parallelismo", "cx"), ("CXCONSUMER", "parallelismo", "cx"), ("CXSYNC", "parallelismo", "cx"),
    ("RESOURCE_SEMAPHORE", "attesa di memoria", "mem"), ("SOS_SCHEDULER_YIELD", "CPU", "cpu"),
    ("ASYNC_NETWORK_IO", "client lento a leggere", "net"), ("PREEMPTIVE", "chiamate esterne/OLE DB", "ext"),
    ("OLEDB", "linked server / OLE DB", "ext"), ("IO_COMPLETION", "I/O (sort/spill, file)", "io"),
    ("ASYNC_IO_COMPLETION", "I/O (backup/file)", "io"), ("PAGELATCH", "contesa pagine (tempdb?)", "latch"),
]


def wait_class(w: str) -> tuple[str, str]:
    for pref, label, cls in WAIT_CLASS:
        if (w or "").startswith(pref):
            return label, cls
    return w or "?", "other"


def _pct(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _runs(db: Storage, since: float, job: str | None = None) -> list[dict]:
    sql = "SELECT instance_id, job, run_start, run_end, dur_s, status, retries, message, invoked_by, last_step, stats FROM job_runs WHERE run_start >= ?"
    rows = db.query(sql + (" AND job = ?" if job else "") + " ORDER BY run_start", (since, job) if job else (since,))
    for r in rows:
        r["stats"] = json.loads(r["stats"]) if r["stats"] else None
    return rows


def _is_outlier(d: float, med: float | None, p95: float | None) -> bool:
    return bool(med and d >= 60 and d > max(2 * med, (p95 or 0) * 1.05) and d - med >= 120)


def _overlaps(runs: list[dict]) -> dict[int, set]:
    """instance_id -> set of other jobs running at the same time (sweep over start-sorted runs)."""
    out: dict[int, set] = {r["instance_id"]: set() for r in runs}
    act: list[dict] = []
    for r in sorted(runs, key=lambda x: x["run_start"]):
        act = [a for a in act if a["run_end"] > r["run_start"]]
        for a in act:
            if a["job"] != r["job"] and min(a["run_end"], r["run_end"]) - r["run_start"] >= 60:
                out[a["instance_id"]].add(r["job"])
                out[r["instance_id"]].add(a["job"])
        act.append(r)
    return out


def _live_running(db: Storage) -> dict[str, float]:
    live = db.get_kv("live") or {}
    out = {}
    for j in live.get("jobs", []):
        try:
            out[j["name"]] = datetime.fromisoformat(str(j["start_time"])[:19]).timestamp()
        except (KeyError, ValueError):
            continue
    return out


def sync_state(db: Storage) -> dict:
    s = db.get_kv("jobhist_sync") or {}
    agg = db.query("SELECT COUNT(*) n, MIN(run_start) a, MAX(run_start) b, COUNT(DISTINCT job) j FROM job_runs")[0]
    return {**s, "runs_total": agg["n"], "first_run": agg["a"], "last_run": agg["b"], "jobs": agg["j"],
            "definitions_ts": (db.get_kv("job_defs") or {}).get("ts"), "check": db.get_kv("jobhist_check"),
            "resync_pending": bool(db.get_kv("jobhist_resync"))}


# ------------------------------------------------------------------ 1. ranking
def ranking(db: Storage, days: int = 30, now: float | None = None) -> dict:
    now = now or time.time()
    since = now - days * 86400
    runs = _runs(db, since)
    ov = _overlaps(runs)
    by: dict[str, list[dict]] = {}
    for r in runs:
        by.setdefault(r["job"], []).append(r)
    running = _live_running(db)
    defs = job_history.definitions(db)
    week = now - 7 * 86400
    out = []
    for job, rs in by.items():
        ok = [r["dur_s"] for r in rs if r["status"] == 1]
        allr = [r["dur_s"] for r in rs]
        med, p95 = (statistics.median(ok) if ok else None), _pct(ok, 0.95)
        fails = [r for r in rs if r["status"] == 0]
        rec = [r["dur_s"] for r in rs if r["status"] == 1 and r["run_start"] >= week]
        old = [r["dur_s"] for r in rs if r["status"] == 1 and r["run_start"] < week]
        trend = (statistics.mean(rec) / statistics.mean(old) - 1) if rec and old and statistics.mean(old) >= 30 else None
        st = [r["stats"] for r in rs if r["stats"] and r["stats"].get("samples")]
        waits: dict[str, float] = {}
        for s in st:
            for w, ms in (s.get("waits") or {}).items():
                waits[w] = waits.get(w, 0) + ms
        top_wait = max(waits.items(), key=lambda x: x[1])[0] if waits else None
        ovl = [r for r in rs if ov.get(r["instance_id"])]
        last = rs[-1]
        out.append({
            "job": job, "runs": len(rs), "ok": len(ok), "failed": len(fails), "fail_rate": len(fails) / len(rs),
            "avg_s": statistics.mean(allr), "median_s": med, "p95_s": p95, "max_s": max(allr), "total_s": sum(allr),
            "runs_per_day": len(rs) / max(1.0, min(days, (now - rs[0]["run_start"]) / 86400 + 0.5)),
            "trend_pct": trend, "avg_7d_s": statistics.mean(rec) if rec else None, "avg_before_s": statistics.mean(old) if old else None,
            "outliers": sum(1 for r in rs if r["status"] == 1 and _is_outlier(r["dur_s"], med, p95)),
            "last_start": last["run_start"], "last_dur_s": last["dur_s"], "last_status": last["status"],
            "running_since": running.get(job), "overlap_share": len(ovl) / len(rs),
            "with_stats": len(st), "cpu_s": statistics.mean(s.get("cpu_s", 0) for s in st) if st else None,
            "reads": statistics.mean(s.get("reads", 0) for s in st) if st else None,
            "blocked_s": statistics.mean(s.get("blocked_s", 0) for s in st) if st else None,
            "blocked_others": sum(s.get("blocked_others", 0) for s in st),
            "top_wait": top_wait, "top_wait_label": wait_class(top_wait)[0] if top_wait else None,
            "enabled": defs.get(job, {}).get("enabled"),
        })
    for job, t0 in running.items():   # running now but no finished run in the window yet
        if job not in by:
            out.append({"job": job, "runs": 0, "running_since": t0, "total_s": 0, "failed": 0, "fail_rate": 0, "ok": 0, "median_s": None,
                        "p95_s": None, "avg_s": None, "max_s": None, "outliers": 0, "overlap_share": 0, "trend_pct": None,
                        "with_stats": 0, "enabled": defs.get(job, {}).get("enabled")})
    out.sort(key=lambda x: -(x.get("total_s") or 0))
    return {"days": days, "now": now, "jobs": out, "sync": sync_state(db)}


# ------------------------------------------------------------------ 2. detail
def detail(db: Storage, job: str, days: int = 30, now: float | None = None) -> dict:
    now = now or time.time()
    since = now - days * 86400
    all_runs = _runs(db, since - 86400)   # other jobs too: overlaps
    ov = _overlaps(all_runs)
    rs = [r for r in all_runs if r["job"] == job and r["run_start"] >= since]
    ok = [r["dur_s"] for r in rs if r["status"] == 1]
    med, p95 = (statistics.median(ok) if ok else None), _pct(ok, 0.95)
    runs = []
    for r in rs:
        s = r["stats"] or {}
        runs.append({"id": r["instance_id"], "start": r["run_start"], "end": r["run_end"], "dur_s": r["dur_s"], "status": r["status"],
                     "status_text": STATUS.get(r["status"], str(r["status"])), "invoked_by": r["invoked_by"],
                     "outlier": r["status"] == 1 and _is_outlier(r["dur_s"], med, p95), "overlaps": sorted(ov.get(r["instance_id"], [])),
                     "cpu_s": s.get("cpu_s"), "reads": s.get("reads"), "blocked_s": s.get("blocked_s"), "coverage": s.get("coverage"),
                     "blocked_others": s.get("blocked_others"), "message": r["message"] if r["status"] != 1 else None})
    # steps
    srows = db.query("SELECT run_id, step_id, step_name, run_start, dur_s, status, message FROM job_steps WHERE job=? AND run_start >= ? ORDER BY run_start",
                     (job, since))
    steps: dict[int, dict] = {}
    for s in srows:
        x = steps.setdefault(s["step_id"], {"step_id": s["step_id"], "name": s["step_name"], "durs": [], "recent": [], "old": [], "fails": 0, "last_error": None})
        x["name"] = s["step_name"] or x["name"]
        if s["status"] == 1:
            x["durs"].append(s["dur_s"])
            (x["recent"] if s["run_start"] >= now - 7 * 86400 else x["old"]).append(s["dur_s"])
        elif s["status"] == 0:
            x["fails"] += 1
            x["last_error"] = {"ts": s["run_start"], "message": s["message"]}
    tot = sum(sum(x["durs"]) for x in steps.values()) or 1
    step_list = []
    for x in sorted(steps.values(), key=lambda v: v["step_id"]):
        d = x.pop("durs")
        rec, old = x.pop("recent"), x.pop("old")
        step_list.append({**x, "runs": len(d), "avg_s": statistics.mean(d) if d else None, "median_s": statistics.median(d) if d else None,
                          "p95_s": _pct(d, 0.95), "max_s": max(d) if d else None, "share": sum(d) / tot,
                          "trend_pct": (statistics.mean(rec) / statistics.mean(old) - 1) if rec and old and statistics.mean(old) >= 10 else None})
    # step durations per run (stacked chart): last 60 runs
    per_run: dict[int, dict] = {}
    for s in srows:
        if s["run_id"]:
            per_run.setdefault(s["run_id"], {})[s["step_id"]] = s["dur_s"]
    stack = [{"id": r["id"], "start": r["start"], "steps": per_run.get(r["id"], {})} for r in runs[-60:]]
    # overlaps: who runs together with this job and does it hurt?
    others: dict[str, dict] = {}
    for r in rs:
        for o in ov.get(r["instance_id"], []):
            x = others.setdefault(o, {"job": o, "runs": 0, "durs": []})
            x["runs"] += 1
            if r["status"] == 1:
                x["durs"].append(r["dur_s"])
    alone = [r["dur_s"] for r in rs if r["status"] == 1 and not ov.get(r["instance_id"])]
    ovl_list = []
    for x in others.values():
        d = x.pop("durs")
        x["median_with_s"] = statistics.median(d) if d else None
        x["median_alone_s"] = statistics.median(alone) if alone else None
        x["slowdown_pct"] = (x["median_with_s"] / x["median_alone_s"] - 1) if d and len(d) >= 3 and len(alone) >= 3 and x["median_alone_s"] else None
        ovl_list.append(x)
    ovl_list.sort(key=lambda x: (-(x["slowdown_pct"] or 0), -x["runs"]))
    # resources (where request samples exist)
    st = [r["stats"] for r in rs if r["stats"] and r["stats"].get("samples")]
    waits: dict[str, float] = {}
    objs: dict[str, float] = {}
    dbs: dict[str, int] = {}
    for s in st:
        for w, ms in (s.get("waits") or {}).items():
            waits[w] = waits.get(w, 0) + ms
        for o in s.get("objects") or []:
            objs[o["name"]] = objs.get(o["name"], 0) + o["share"]
        for d in s.get("dbs") or []:
            dbs[d] = dbs.get(d, 0) + 1
    wtot = sum(waits.values()) or 1
    resources = {
        "runs_with_data": len(st),
        "cpu_s": statistics.mean(s.get("cpu_s", 0) for s in st) if st else None,
        "reads": statistics.mean(s.get("reads", 0) for s in st) if st else None,
        "writes": statistics.mean(s.get("writes", 0) for s in st) if st else None,
        "blocked_s": statistics.mean(s.get("blocked_s", 0) for s in st) if st else None,
        "waits": [{"wait": w, "label": wait_class(w)[0], "s": ms / max(len(st), 1), "share": ms / wtot}
                  for w, ms in sorted(waits.items(), key=lambda x: -x[1])[:8]],
        "objects": [{"name": k, "share": v / max(len(st), 1)} for k, v in sorted(objs.items(), key=lambda x: -x[1])[:10]],
        "dbs": sorted(dbs, key=lambda k: -dbs[k]),
    }
    # statements seen in the last days (request samples, 7-day retention)
    stmts = db.query("SELECT obj, db, substr(stmt,1,400) AS stmt, COUNT(*) AS samples, MAX(elapsed_ms) AS max_elapsed_ms, "
                     "MAX(logical_reads) AS max_reads, SUM(CASE WHEN blocking_session_id > 0 THEN 1 ELSE 0 END) AS blocked_samples, "
                     "MAX(wait_type) AS a_wait FROM requests WHERE job_name=? AND ts >= ? GROUP BY obj, db, substr(stmt,1,400) "
                     "ORDER BY samples DESC LIMIT 12", (job, since))
    # blocking: as head and as victim
    head = db.query("SELECT id, first_seen, resolved_at, max_wait_ms, max_blocked, root_cause FROM blocking_events "
                    "WHERE head_program=? AND first_seen >= ? ORDER BY first_seen DESC LIMIT 20", (job, since))
    victim = db.query("SELECT id, first_seen, head_program, head_login, max_wait_ms, max_blocked FROM blocking_events "
                      "WHERE first_seen >= ? AND head_program <> ? AND worst_chain LIKE ? ORDER BY first_seen DESC LIMIT 20",
                      (since, job, '%"job_name": ' + json.dumps(job) + '%'))
    defs = job_history.definitions(db).get(job)
    chained_by = sorted(j for j, d in job_history.definitions(db).items() if job in (d.get("starts_jobs") or []))
    started = sorted({n for s in srows if s["message"] for n in job_history.started_jobs(s["message"])})
    running = _live_running(db).get(job)
    return {"job": job, "days": days, "now": now, "median_s": med, "p95_s": p95, "runs": runs, "steps": step_list,
            "step_stack": stack, "overlaps": ovl_list[:12], "alone_runs": len(alone), "resources": resources,
            "statements": stmts, "blocking_as_head": head, "blocking_as_victim": victim, "definition": defs,
            "starts_jobs": sorted(set((defs or {}).get("starts_jobs") or []) | set(started)), "started_by": chained_by,
            "running_since": running,
            "integrations": job_integrations(db, job),
            "recommendations": [r for r in recommendations(db, days, now)["items"] if r["job"] == job],
            "claude": db.get_kv(f"jobanalysis:{job}")}


# ------------------------------------------------------------------ load profile / free windows
def load_profile(db: Storage, days: int = 14, now: float | None = None) -> dict:
    """Average number of jobs running and average SQL CPU for each hour of the day (weekdays vs weekend)."""
    now = now or time.time()
    since = now - days * 86400
    runs = _runs(db, since - 86400)
    occ = {"weekday": [0.0] * 24, "weekend": [0.0] * 24}
    ndays = {"weekday": set(), "weekend": set()}
    t = since
    while t < now:
        d = datetime.fromtimestamp(t)
        ndays["weekend" if d.weekday() >= 5 else "weekday"].add(d.date())
        t += 86400
    for r in runs:
        a, b = max(r["run_start"], since), min(r["run_end"], now)
        while a < b:
            d = datetime.fromtimestamp(a)
            nxt = min(b, d.replace(minute=0, second=0, microsecond=0).timestamp() + 3600)
            occ["weekend" if d.weekday() >= 5 else "weekday"][d.hour] += (nxt - a) / 3600
            a = nxt
    for k in occ:
        n = max(len(ndays[k]), 1)
        occ[k] = [round(v / n, 2) for v in occ[k]]
    cpu = [None] * 24
    for r in db.query("SELECT CAST(strftime('%H', ts, 'unixepoch', 'localtime') AS INTEGER) h, AVG(cpu_sql) c FROM metrics "
                      "WHERE ts >= ? GROUP BY h", (now - 7 * 86400,)):
        if r["h"] is not None:
            cpu[r["h"]] = round(r["c"] or 0, 1)
    score = [occ["weekday"][h] + ((cpu[h] or 0) / 50) for h in range(24)]
    free = sorted(range(24), key=lambda h: score[h])[:6]
    return {"jobs_running": occ, "cpu": cpu, "free_hours": sorted(free), "days": days}


# ------------------------------------------------------------------ 3. recommendations (rule-based, no AI)
def _rec(job, kind, sev, title, why, action, saving_min_week=None, evidence=None, sql=None):
    return {"job": job, "kind": kind, "severity": sev, "title": title, "why": why, "action": action,
            "saving_min_week": round(saving_min_week, 1) if saving_min_week else None, "evidence": evidence or {}, "sql": sql}


def recommendations(db: Storage, days: int = 30, now: float | None = None) -> dict:
    now = now or time.time()
    rk = ranking(db, days, now)
    defs = job_history.definitions(db)
    maint = db.get_kv("maintenance") or {}
    prof = load_profile(db, 14, now)
    since = now - days * 86400
    all_runs = _runs(db, since)
    ov = _overlaps(all_runs)
    by: dict[str, list[dict]] = {}
    for r in all_runs:
        by.setdefault(r["job"], []).append(r)
    items: list[dict] = []
    for j in rk["jobs"]:
        job, rs = j["job"], by.get(j["job"], [])
        if not rs:
            continue
        per_week = j["runs_per_day"] * 7
        # failures
        if j["failed"] and (j["fail_rate"] >= 0.2 or j["failed"] >= 3):
            last_fail = next((r for r in reversed(rs) if r["status"] == 0), None)
            err = db.query("SELECT step_id, step_name, message FROM job_steps WHERE run_id=? AND status=0 LIMIT 1",
                           (last_fail["instance_id"],)) if last_fail else []
            msg = (err[0]["message"] if err else (last_fail or {}).get("message") or "")[:400]
            wasted = statistics.mean([r["dur_s"] for r in rs if r["status"] == 0]) * j["fail_rate"] * per_week / 60
            items.append(_rec(job, "failures", "critical" if j["fail_rate"] >= 0.5 else "warning",
                              f"Fallisce {j['failed']} volte su {j['runs']} ({j['fail_rate']:.0%})",
                              f"Ultimo errore{(' al passo ' + str(err[0]['step_id']) + ' «' + (err[0]['step_name'] or '') + '»') if err else ''}: {msg}",
                              "Correggi la causa dell'errore (dati, vincoli, permessi) o disabilita il job se non serve più: ogni esecuzione fallita "
                              "lascia dati non aggiornati a valle.", wasted, {"last_fail": (last_fail or {}).get("run_start")}))
        # regression in the last week
        if j.get("trend_pct") is not None and j["trend_pct"] >= 0.25 and (j["avg_7d_s"] - j["avg_before_s"]) >= 120:
            st = detail_steps_trend(db, job, now)
            worst = max(st, key=lambda s: s["delta_s"]) if st else None
            newov: dict[str, list[int]] = {}
            for r in rs:
                for o in ov.get(r["instance_id"], []):
                    newov.setdefault(o, [0, 0])[0 if r["run_start"] >= now - 7 * 86400 else 1] += 1
            fresh = [o for o, (a, b) in newov.items() if a >= 3 and b <= a * 0.2]
            items.append(_rec(job, "regression", "warning", f"Più lento del {j['trend_pct']:.0%} nell'ultima settimana",
                              f"Media {fmt_s(j['avg_7d_s'])} contro {fmt_s(j['avg_before_s'])} prima."
                              + (f" La crescita è soprattutto nel passo {worst['step_id']} «{worst['name']}» (+{fmt_s(worst['delta_s'])})." if worst and worst["delta_s"] > 60 else "")
                              + (f" Da una settimana si sovrappone a {', '.join(fresh[:3])}, con cui prima non girava: può essere causa o effetto del rallentamento." if fresh else ""),
                              "Controlla se sono cresciuti i dati o è cambiato il piano: confronta il piano attuale (pulsante «Piani e statistiche») "
                              "con le statistiche delle tabelle coinvolte; un aggiornamento delle statistiche o un indice mirato spesso basta."
                              + (" Se la sovrapposizione è nuova, serializza i due job finché non hai risolto." if fresh else ""),
                              (j["avg_7d_s"] - j["avg_before_s"]) * per_week / 60, {"step": worst}))
        # unstable duration
        if j["median_s"] and j["p95_s"] and j["ok"] >= 8 and j["p95_s"] > 2.5 * j["median_s"] and j["p95_s"] - j["median_s"] >= 300:
            items.append(_rec(job, "variance", "info", f"Durata instabile: tipica {fmt_s(j['median_s'])}, ma il 5% delle volte oltre {fmt_s(j['p95_s'])}",
                              f"{j['outliers']} esecuzioni anomale. Le esecuzioni lente coincidono con altri job nel {j['overlap_share']:.0%} dei casi.",
                              "Guarda nel dettaglio quali esecuzioni sono lente e cosa girava insieme: se coincidono con altri job è contesa "
                              "(spostare o serializzare); se no, è probabile un piano diverso a seconda dei parametri (parameter sniffing).",
                              (j["avg_s"] - j["median_s"]) * per_week / 60 if j["avg_s"] > j["median_s"] else None))
        # contention with another job
        mine = [r for r in rs if r["status"] == 1]
        alone = [r["dur_s"] for r in mine if not ov.get(r["instance_id"])]
        partners: dict[str, list[float]] = {}
        recent_only: dict[str, int] = {}
        for r in mine:
            for o in ov.get(r["instance_id"], []):
                partners.setdefault(o, []).append(r["dur_s"])
                if r["run_start"] >= now - 7 * 86400:
                    recent_only[o] = recent_only.get(o, 0) + 1
        # confounding guard: if the job got slower in the last week and every overlap happened in that same week, the
        # overlap may be the effect (a longer job runs into the next one), not the cause: the regression rule covers it
        trending = (j.get("trend_pct") or 0) >= 0.25
        if trending:
            partners = {o: d for o, d in partners.items() if recent_only.get(o, 0) < 0.8 * len(d)}
        best = None
        for o, d in partners.items():
            if len(d) >= 3 and len(alone) >= 3:
                slow = statistics.median(d) / max(statistics.median(alone), 1) - 1
                gain = (statistics.median(d) - statistics.median(alone)) * len(d) / max(days / 7, 1) / 60
                if slow >= 0.3 and statistics.median(d) - statistics.median(alone) >= 120 and (best is None or gain > best[2]):
                    best = (o, slow, gain, len(d))
        if best:
            o, slow, gain, n = best
            hours = ", ".join(f"{h:02d}:00" for h in prof["free_hours"][:4])
            items.append(_rec(job, "contention", "warning", f"Rallenta del {slow:.0%} quando gira insieme a {o}",
                              f"Successo {n} volte nel periodo: durata mediana {fmt_s(statistics.median(partners[o]))} insieme a {o}, "
                              f"{fmt_s(statistics.median(alone))} da solo.",
                              f"Serializza i due job (uno parte alla fine dell'altro, con sp_start_job nell'ultimo passo) oppure sposta uno dei due "
                              f"in una fascia più libera (ore con meno carico: {hours}).", gain, {"partner": o, "runs": n}))
        # blocking: as head and as victim
        if j.get("blocked_others", 0) >= 2:
            items.append(_rec(job, "blocker", "warning", f"Ha bloccato altre sessioni {j['blocked_others']} volte",
                              "Mentre gira tiene lock che fermano altre query o job (vedi «Blocchi» nel dettaglio).",
                              "Riduci la durata delle transazioni (commit a lotti), evita DROP/ALTER INDEX o TRUNCATE mentre altri leggono, "
                              "oppure spostalo fuori dagli orari in cui girano i job o i report che blocca.", None))
        if j.get("blocked_s") and j["blocked_s"] >= 60 and j.get("avg_s") and j["blocked_s"] / j["avg_s"] >= 0.1:
            items.append(_rec(job, "blocked", "warning", f"Passa il {j['blocked_s'] / j['avg_s']:.0%} del tempo bloccato da altri",
                              f"In media {fmt_s(j['blocked_s'])} per esecuzione in attesa di lock.",
                              "Guarda chi lo blocca nel dettaglio («Blocchi subiti») e spostalo o serializzalo rispetto a quel job.",
                              j["blocked_s"] * per_week / 60))
        # dominant wait
        if j.get("top_wait") and j.get("with_stats", 0) >= 2:
            label, cls = wait_class(j["top_wait"])
            hint = {"io": "Molte letture da disco: di solito mancano indici adatti o le statistiche sono vecchie, oppure la memoria non basta "
                          "(PLE basso). Controlla indici mancanti e statistiche delle tabelle che legge.",
                    "cx": "Molto parallelismo: valuta OPTION (MAXDOP 4) sulle query più pesanti o un cost threshold for parallelism più alto.",
                    "log": "Attese sul log: commit troppo frequenti (righe una alla volta) o disco del log lento. Usa operazioni a lotti.",
                    "mem": "Attende memoria per sort/hash: le stime sono sbagliate (statistiche) o le query chiedono grant enormi.",
                    "ext": "Aspetta un sistema esterno (linked server, OLE DB): il collo di bottiglia è fuori da SQL Server.",
                    "latch": "Contesa su pagine in memoria, spesso tempdb: più file tempdb o meno tabelle temporanee.",
                    "lock": "Attese di lock: è bloccato da altri, vedi sopra."}.get(cls)
            if hint and cls != "lock":
                items.append(_rec(job, "wait", "info", f"Attesa principale: {label} ({j['top_wait']})", hint, hint, None,
                                  {"wait": j["top_wait"]}))
        # maintenance findings on the objects this job uses
        d = defs.get(job) or {}
        text = " ".join([(s.get("command") or "") for s in d.get("steps", [])]).lower()
        dbs = {(s.get("database") or "").lower() for s in d.get("steps", [])}
        for mi in maint.get("missing_indexes", [])[:15]:
            tbl = (mi.get("tbl") or "").split(".")[-1].strip("[]").lower()
            if (mi.get("db") or "").lower() in dbs and tbl and (tbl in text or j.get("with_stats")) and (mi.get("impact_pct") or 0) >= 80:
                cols = ", ".join(x for x in [mi.get("equality_columns"), mi.get("inequality_columns")] if x)
                incl = f" INCLUDE ({mi['included_columns']})" if mi.get("included_columns") else ""
                sql = f"-- verifica prima su copia/fuori orario\nCREATE NONCLUSTERED INDEX IX_{tbl}_qoa ON {mi['tbl']} ({cols}){incl} WITH (ONLINE = ON);"
                items.append(_rec(job, "missing_index", "info", f"Indice mancante su {mi['tbl']} (impatto stimato {mi['impact_pct']:.0f}%)",
                                  f"SQL Server lo suggerisce dopo {mi.get('uses')} ricerche/scansioni; la tabella è nel database usato dal job.",
                                  "Valuta l'indice (verifica che non ne esista già uno simile e l'impatto sui caricamenti).", None, {"index": mi}, sql))
                break
        for ss in maint.get("stale_stats", [])[:30]:
            tbl = (ss.get("tbl") or "").split(".")[-1].lower()
            if tbl and tbl in text:
                items.append(_rec(job, "stale_stats", "info", f"Statistiche obsolete su {ss['db']}.{ss['tbl']}",
                                  f"{ss.get('mods'):,} modifiche su {ss.get('rows'):,} righe dall'ultimo aggiornamento ({ss.get('last_updated') or 'mai'}).",
                                  "Aggiorna le statistiche prima del job (o aggiungi un passo UPDATE STATISTICS dopo il caricamento).", None, {"stat": ss},
                                  f"USE [{ss['db']}];\nUPDATE STATISTICS {ss['tbl']} WITH SAMPLE 25 PERCENT;"))
                break
        # heavy job in a crowded hour
        if j["total_s"] / max(days, 1) >= 1800 and j["overlap_share"] >= 0.6 and not best:
            st_h = datetime.fromtimestamp(j["last_start"]).hour
            if st_h not in prof["free_hours"]:
                hours = ", ".join(f"{h:02d}:00" for h in prof["free_hours"][:4])
                items.append(_rec(job, "window", "info", f"Gira quasi sempre insieme ad altri job ({j['overlap_share']:.0%} delle esecuzioni)",
                                  f"Parte di solito alle {st_h:02d}:00, una fascia affollata. Ore con meno job e CPU più bassa: {hours}.",
                                  "Se non ha vincoli di orario, spostalo in una di quelle fasce.", None))
    for j in rk["jobs"]:
        if j.get("runs"):
            items += integration_recs(db, j["job"])
    order = {"critical": 0, "warning": 1, "info": 2}
    items.sort(key=lambda r: (-(r["saving_min_week"] or 0), order.get(r["severity"], 3)))
    return {"days": days, "items": items, "free_hours": prof["free_hours"]}


def detail_steps_trend(db: Storage, job: str, now: float) -> list[dict]:
    rows = db.query("SELECT step_id, step_name, run_start, dur_s FROM job_steps WHERE job=? AND status=1 AND run_start >= ?",
                    (job, now - 35 * 86400))
    by: dict[int, dict] = {}
    for r in rows:
        x = by.setdefault(r["step_id"], {"step_id": r["step_id"], "name": r["step_name"], "rec": [], "old": []})
        (x["rec"] if r["run_start"] >= now - 7 * 86400 else x["old"]).append(r["dur_s"])
    out = []
    for x in by.values():
        if x["rec"] and x["old"]:
            out.append({"step_id": x["step_id"], "name": x["name"], "delta_s": statistics.mean(x["rec"]) - statistics.mean(x["old"])})
    return out


def fmt_s(s: float | None) -> str:
    if s is None:
        return "–"
    s = float(s)
    if s < 90:
        return f"{s:.0f} s"
    if s < 5400:
        return f"{s / 60:.0f} min"
    return f"{s / 3600:.1f} h"


# ------------------------------------------------------------------ live plans / procedure stats (on demand)
def _sql_list(names: list[str]) -> str:
    return ",".join("N'" + n.replace("'", "''") + "'" for n in names[:30])


def live_plans(live, db: Storage, job: str, include_plan_summary: bool = True) -> dict:
    """Cumulative stats and plan summaries of what the job runs. `live` is a LiveSql (read-only access)."""
    from . import sql_queries as Q
    from .plan_analysis import summarize_plan
    d = job_history.definitions(db).get(job)
    if not d:
        return {"job": job, "error": "job definition not known yet (the monitor reads it every hour)"}
    names = list(d.get("procedures") or [])
    out: dict = {"job": job, "procedures": names, "procedure_stats": [], "statements": [], "errors": []}
    if not names:
        out["note"] = "the steps do not call stored procedures (inline T-SQL / SSIS / other subsystem): use statements seen in the samples"
        return out
    lst = _sql_list(names)
    try:
        out["procedure_stats"] = live.run(Q.JOB_PROC_STATS_SQL.format(names=lst))[0]
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"procedure stats: {type(e).__name__}: {str(e)[:200]}")
    try:
        stm = live.run(Q.JOB_STMT_STATS_SQL.format(names=lst))[0]
    except Exception as e:  # noqa: BLE001
        stm = []
        out["errors"].append(f"statement stats: {type(e).__name__}: {str(e)[:200]}")
    for i, s in enumerate(stm):
        item = {k: v for k, v in s.items() if k not in ("plan_handle", "so", "eo")}
        if include_plan_summary and i < 3 and s.get("plan_handle"):
            try:
                x = live.run(Q.STMT_PLAN_SQL.format(handle=s["plan_handle"], so=int(s["so"]), eo=int(s["eo"])))[0]
                if x and x[0].get("query_plan"):
                    item["plan"] = summarize_plan(x[0]["query_plan"])
            except Exception as e:  # noqa: BLE001
                item["plan_error"] = f"{type(e).__name__}: {str(e)[:160]}"
        out["statements"].append(item)
    out["note"] = "cumulative since the plan was cached (see cached_time); compare with the history to see changes"
    return out


_DEMO_TREE = {"op": "Insert", "cost": 5400.2, "own": 40.0, "rows": 4_100_000, "object": "dbo.FACTVoucher", "warn": False, "children": [
    {"op": "Hash Match (Join)", "cost": 5300.0, "own": 380.0, "rows": 4_100_000, "object": None, "warn": True, "children": [
        {"op": "Clustered Index Scan", "cost": 3100.0, "own": 3100.0, "rows": 12, "object": "dbo.DimCliente.PK_DimCliente", "warn": True, "children": []},
        {"op": "Sort", "cost": 1820.0, "own": 1100.0, "rows": 4_100_000, "object": None, "warn": True, "children": [
            {"op": "Table Scan", "cost": 720.0, "own": 720.0, "rows": 4_100_000, "object": "stg.Voucher", "warn": False, "children": []}]}]},
    {"op": "Compute Scalar", "cost": 60.0, "own": 60.0, "rows": 4_100_000, "object": None, "warn": False, "children": []}]}


def demo_plans(job: str) -> dict:
    return {"job": job, "procedures": ["usp_CaricaFactVoucher"], "errors": [],
            "procedure_stats": [{"db": "Amilon_DW_v4_0", "obj": "usp_CaricaFactVoucher", "execution_count": 31, "total_cpu_ms": 9_800_000,
                                 "total_elapsed_ms": 18_400_000, "total_logical_reads": 6_100_000_000, "total_physical_reads": 210_000_000,
                                 "total_logical_writes": 52_000_000, "last_elapsed_ms": 7_900_000, "max_elapsed_ms": 8_200_000,
                                 "cached_time": "2026-11-20 02:00:11", "last_execution_time": "2026-12-01 02:00:12"}],
            "statements": [{"db": "Amilon_DW_v4_0", "obj": "usp_CaricaFactVoucher", "execution_count": 31, "total_elapsed_ms": 12_000_000,
                            "total_logical_reads": 4_000_000_000, "total_physical_reads": 190_000_000, "total_spills": 0,
                            "stmt": "INSERT INTO dbo.FACTVoucher SELECT ... FROM stg.Voucher v JOIN dbo.DimCliente c ON c.ID = v.IDCliente",
                            "plan": {"statements": [{"text": "INSERT INTO dbo.FACTVoucher ...", "subtree_cost": 5400.2,
                                                    "warnings": ["Index Scan su DimCliente (stima 12 righe, reali 4.1M)"],
                                                    "tree": _DEMO_TREE}]}}],
            "note": "demo"}


def job_known(db: Storage, job: str) -> bool:
    return bool(db.query("SELECT 1 FROM job_runs WHERE job=? LIMIT 1", (job,))) or job in job_history.definitions(db)


def recent_vs_history(db: Storage, job: str, now: float | None = None, recent_n: int = 3, base_n: int = 20) -> dict | None:
    """Median of the last `recent_n` successful runs vs the median of the `base_n` before them."""
    rows = db.query("SELECT dur_s FROM job_runs WHERE job=? AND status=1 ORDER BY run_start DESC LIMIT ?", (job, recent_n + base_n))
    if len(rows) < recent_n + 6:
        return None
    d = [r["dur_s"] for r in rows]
    rec, base = statistics.median(d[:recent_n]), statistics.median(d[recent_n:])
    if base < 30:
        return None
    return {"recent_s": rec, "base_s": base, "pct": rec / base - 1, "delta_s": rec - base, "runs": len(d)}


# ------------------------------------------------------------------ Query Store / SSIS integrations
def integrations(db: Storage) -> dict:
    qs, ss = db.get_kv("querystore") or {}, db.get_kv("ssis") or {}
    return {"querystore": {"enabled_dbs": qs.get("enabled_dbs", []), "off_dbs": len(qs.get("off_dbs", [])), "regressions": len(qs.get("regressions", [])),
                           "ts": qs.get("ts")},
            "ssis": {"available": bool(ss.get("available")), "reason": ss.get("reason"), "ts": ss.get("ts")}}


def job_integrations(db: Storage, job: str) -> dict:
    d = job_history.definitions(db).get(job) or {}
    qs = db.get_kv("querystore") or {}
    procs = {p.lower() for p in d.get("procedures", [])}
    regs = [r for r in qs.get("regressions", []) if (r.get("obj") or "").lower() in procs]
    return {"querystore": {"checked": bool(qs), "enabled_dbs": qs.get("enabled_dbs", []), "regressions": regs},
            "ssis": ssis_mod.job_view(db.get_kv("ssis"), d.get("packages", [])) if d.get("packages") else None}


def integration_recs(db: Storage, job: str) -> list[dict]:
    info = job_integrations(db, job)
    out = []
    for r in info["querystore"]["regressions"]:
        out.append(_rec(job, "plan_regression", "warning",
                        f"Piano peggiorato per {r['db']}.{r.get('obj')}: {r['slow_ms'] / 1000:.1f} s contro {r['best_ms'] / 1000:.1f} s",
                        f"Query Store: il piano {r['slow_plan']} (usato fino a {r['last_seen']}, {r['slow_execs']} esecuzioni) è molto più lento del piano {r['best_plan']}.",
                        "Aggiorna le statistiche e verifica i parametri; se il piano veloce è sempre corretto puoi forzarlo (da fare a mano, dopo verifica).",
                        (r["slow_ms"] - r["best_ms"]) * r["slow_execs"] / 1000 / 60, {"query_id": r["query_id"]},
                        f"USE [{r['db']}];\n-- verifica prima il piano {r['best_plan']} in Query Store\nEXEC sp_query_store_force_plan @query_id = {r['query_id']}, @plan_id = {r['best_plan']};"))
    if info["ssis"]:
        out += ssis_mod.recs(job, info["ssis"])
    return out


# ------------------------------------------------------------------ what-if: move a job to another start time
def simulate(db: Storage, job: str, start_hhmm: str, days: int = 30, now: float | None = None) -> dict:
    """If `job` started at `start_hhmm` every day instead: overlaps with the other jobs' real runs in the last `days` days,
    compared with today's overlaps. Uses the job's median (and p95) duration. A what-if from history, not a prediction."""
    import re
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", start_hhmm or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("orario non valido (usa HH:MM)")
    now = now or time.time()
    since = now - days * 86400
    runs = _runs(db, since - 86400)
    mine = [r for r in runs if r["job"] == job and r["run_start"] >= since]
    ok = [r["dur_s"] for r in mine if r["status"] == 1]
    if not ok:
        raise ValueError("non ci sono esecuzioni riuscite del job nel periodo")
    med, p95 = statistics.median(ok), _pct(ok, 0.95)
    others = [r for r in runs if r["job"] != job]
    h, mi = int(m.group(1)), int(m.group(2))
    cur_by: dict[str, dict] = {}
    new_by: dict[str, dict] = {}
    dates = sorted({datetime.fromtimestamp(r["run_start"]).date() for r in mine})

    def add(acc, o, ov_s):
        x = acc.setdefault(o, {"job": o, "days": set(), "minutes": 0.0})
        x["minutes"] += ov_s / 60
        return x

    for r in mine:   # today's situation (real runs)
        for o in others:
            ov_s = min(o["run_end"], r["run_end"]) - max(o["run_start"], r["run_start"])
            if ov_s >= 60:
                add(cur_by, o["job"], ov_s)["days"].add(datetime.fromtimestamp(r["run_start"]).date())
    for d in dates:   # hypothetical start the same days
        a = datetime(d.year, d.month, d.day, h, mi).timestamp()
        b = a + med
        for o in others:
            ov_s = min(o["run_end"], b) - max(o["run_start"], a)
            if ov_s >= 60:
                add(new_by, o["job"], ov_s)["days"].add(d)

    def fin(acc):
        out = [{"job": k, "days": len(v["days"]), "avg_overlap_min": v["minutes"] / max(len(v["days"]), 1)} for k, v in acc.items()]
        return sorted(out, key=lambda x: -x["days"])

    cur, new = fin(cur_by), fin(new_by)
    prof = load_profile(db, 14, now)
    hrs = sorted({h, (h + int(med // 3600)) % 24, (datetime.fromtimestamp(datetime(2000, 1, 1, h, mi).timestamp() + med).hour)})
    cur_days = sum(c["days"] for c in cur)
    new_days = sum(c["days"] for c in new)
    end_med = datetime(2000, 1, 1, h, mi).timestamp() + med
    end_p95 = datetime(2000, 1, 1, h, mi).timestamp() + (p95 or med)
    return {"job": job, "start": f"{h:02d}:{mi:02d}", "days_considered": len(dates), "median_s": med, "p95_s": p95,
            "ends_median": datetime.fromtimestamp(end_med).strftime("%H:%M"), "ends_p95": datetime.fromtimestamp(end_p95).strftime("%H:%M"),
            "next_day": end_med - datetime(2000, 1, 1, 0, 0).timestamp() >= 86400,
            "current": cur, "proposed": new, "current_overlap_days": cur_days, "proposed_overlap_days": new_days,
            "cpu_at_hours": {str(x): prof["cpu"][x] for x in hrs}, "jobs_at_hours": {str(x): prof["jobs_running"]["weekday"][x] for x in hrs},
            "verdict": ("meno sovrapposizioni" if new_days < cur_days else "stesse sovrapposizioni" if new_days == cur_days else "più sovrapposizioni"),
            "note": "Stima dallo storico: assume che gli altri job restino negli orari attuali e che questo duri come la sua mediana."}


def run_history(db: Storage, job: str, days: int = 30, limit: int = 300, now: float | None = None) -> dict:
    """Execution history of one job, newest first: every run with its statistics, the comparison with what is normal for
    that weekday/hour, the steps (failed ones called out), the jobs running at the same time and the linked incidents."""
    import json as _json
    from datetime import datetime
    from . import baselines
    from .anomaly import slot_of
    now = now or time.time()
    since = now - days * 86400
    all_runs = _runs(db, since - 86400)
    ov = _overlaps(all_runs)
    rs = [r for r in all_runs if r["job"] == job and r["run_start"] >= since]
    rs.sort(key=lambda r: r["run_start"], reverse=True)
    rs = rs[:limit]
    dyn = baselines.load_job_dynamic(db)
    base = {r["job"]: r for r in db.query("SELECT * FROM job_baselines WHERE job=?", (job,))}.get(job)
    slots = {(r["job"], r["slot"]): r for r in db.query("SELECT * FROM job_baselines_slot WHERE job=?", (job,))}
    ids = [r["instance_id"] for r in rs]
    steps: dict[int, list] = {}
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        for s in db.query(f"SELECT run_id, step_id, step_name, dur_s, status, message FROM job_steps WHERE run_id IN ({','.join('?' * len(chunk))}) ORDER BY step_id", tuple(chunk)):
            steps.setdefault(s["run_id"], []).append({"step_id": s["step_id"], "name": s["step_name"], "dur_s": s["dur_s"],
                                                      "status": s["status"], "status_text": STATUS.get(s["status"], str(s["status"])),
                                                      "message": s["message"] if s["status"] != 1 else None})
    okd = [r["dur_s"] for r in rs if r["status"] == 1 and r["dur_s"]]
    period = {"n": len(okd), "median_s": statistics.median(okd), "p90_s": _pct(okd, 0.9), "basis": "mediana del periodo"} if len(okd) >= 5 else None
    incs = db.query("SELECT id, first_ts, last_ts, title, severity FROM incidents WHERE entities LIKE ? AND last_ts >= ?", (f'%"job:{job}"%', since - 3600))
    out = []
    for r in rs:
        st = datetime.fromtimestamp(r["run_start"])
        ex = baselines.job_expected(dyn, base, slots.get((job, slot_of(st.isoformat()))), job, r["run_start"])
        ex = ex or period
        s = r["stats"] or {}
        item = {"id": r["instance_id"], "start": r["run_start"], "end": r["run_end"], "dur_s": r["dur_s"], "status": r["status"],
                "status_text": STATUS.get(r["status"], str(r["status"])), "invoked_by": r["invoked_by"], "retries": r["retries"],
                "overlaps": sorted(ov.get(r["instance_id"], [])), "cpu_s": s.get("cpu_s"), "reads": s.get("reads"), "blocked_s": s.get("blocked_s"),
                "message": r["message"] if r["status"] != 1 else None, "steps": steps.get(r["instance_id"], [])}
        item["failed_steps"] = [x for x in item["steps"] if x["status"] == 0]
        if ex and r["dur_s"] is not None:
            item.update(expected_s=ex["median_s"], p90_s=ex["p90_s"], basis=ex["basis"], runs_basis=ex["n"],
                        vs_expected_pct=(r["dur_s"] / ex["median_s"] - 1) if ex["median_s"] else None,
                        verdict=("più lenta del normale" if r["dur_s"] > max(ex["p90_s"] * 1.15, ex["median_s"] + 120)
                                 else "più veloce del normale" if r["dur_s"] < ex["median_s"] * 0.7 and ex["median_s"] > 120 else "nella norma"))
        else:
            item.update(expected_s=None, verdict="senza riferimento")
        item["incidents"] = [{"id": i["id"], "title": i["title"], "severity": i["severity"]} for i in incs
                             if i["first_ts"] <= (r["run_end"] or r["run_start"]) + 300 and i["last_ts"] >= r["run_start"] - 300]
        out.append(item)
    ok = [r["dur_s"] for r in out if r["status"] == 1 and r["dur_s"]]
    return {"job": job, "days": days, "count": len(out), "runs": out,
            "summary": {"ok": len(ok), "failed": sum(1 for r in out if r["status"] == 0), "slow": sum(1 for r in out if r["verdict"] == "più lenta del normale"),
                        "median_s": statistics.median(ok) if ok else None, "min_s": min(ok) if ok else None, "max_s": max(ok) if ok else None}}
