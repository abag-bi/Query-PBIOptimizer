"""When will it finish? Estimates the end of running queries and jobs from the history and from the current numbers.

Method (no AI, all explainable):
* Remaining time is read from the distribution of PAST durations conditioned on how long it has already run: only past
  executions that lasted longer than the elapsed time count, and their (duration - elapsed) gives low / likely / high.
* Jobs: when the current step is known (program name 'Step N') the estimate is the rest of that step plus the typical
  duration of the next steps, combined with the whole-run estimate when they agree.
* Queries: percent_complete when SQL Server reports it (backup, restore, rebuild/reorganize, DBCC, rollback); otherwise the
  history of the same procedure/statement from the 5-second samples, cross-checked with the share of logical reads done.
* Reliability (alta / media / bassa / nessuna) comes from how much history there is, how stable it is, whether the
  estimators agree and whether the run is blocked or already longer than anything seen before.
"""
from __future__ import annotations

import math
import re
import statistics
import time
from datetime import datetime

from .storage import Storage

PCT_COMMANDS = ("BACKUP", "RESTORE", "DBCC", "ALTER INDEX", "ROLLBACK", "UPDATE STATISTICS", "ALTER TABLE", "CREATE INDEX")
_STEP_RE = re.compile(r"Step (\d+)")


def _q(v: list[float], q: float) -> float:
    s = sorted(v)
    if len(s) == 1:
        return s[0]
    k = q * (len(s) - 1)
    f = int(math.floor(k))
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def cond_remaining(durs: list[float], elapsed: float) -> dict:
    """Remaining seconds given `elapsed`: low (p10) / mid (median) / high (p90) over the past runs longer than `elapsed`."""
    durs = [d for d in durs if d and d > 0]
    if not durs:
        return {"n_total": 0, "n_cond": 0}
    longer = [d - elapsed for d in durs if d > elapsed]
    med = statistics.median(durs)
    out = {"n_total": len(durs), "n_cond": len(longer), "median": med, "cv": (statistics.pstdev(durs) / statistics.mean(durs)) if len(durs) > 1 else 1.0,
           "overdue": False}
    if len(longer) >= 3:
        out.update(low=_q(longer, 0.1), mid=_q(longer, 0.5), high=_q(longer, 0.9))
    else:   # already longer than (almost) anything seen: no real basis, say so with a wide guess
        out.update(overdue=True, low=max(60.0, 0.05 * med), mid=max(300.0, 0.25 * med), high=max(900.0, 0.8 * med))
    return out


def reliability(score: int, has_history: bool) -> str:
    if not has_history:
        return "nessuna"
    return "alta" if score >= 5 else "media" if score >= 3 else "bassa"


def _score(c: dict, agree: bool | None, blocked: bool, extra: int = 0) -> int:
    s = extra
    n = c.get("n_total", 0)
    s += 2 if n >= 20 else 1 if n >= 8 else 0
    cv = c.get("cv", 1.0)
    s += 2 if cv < 0.15 else 1 if cv < 0.35 else 0
    s += 1 if c.get("n_cond", 0) >= 5 else 0
    s += 1 if agree else 0
    s -= 2 if blocked else 0
    s -= 2 if c.get("overdue") else 0
    return s


def _blocked(req: dict | None) -> bool:
    return bool(req and ((req.get("blocking_session_id") or 0) > 0 or str(req.get("wait_type") or "").startswith("LCK_")))


# ------------------------------------------------------------------ jobs
def _hour_slot(durs_rows: list[tuple], start_ts: float) -> list[float]:
    """Durations of past runs with the same weekday class and about the same hour (needs >=5), else all of them."""
    d0 = datetime.fromtimestamp(start_ts)
    cls = d0.weekday() >= 5
    same = []
    for st, dur in durs_rows:
        d = datetime.fromtimestamp(st)
        if (d.weekday() >= 5) == cls and abs(d.hour - d0.hour) <= 1:
            same.append(dur)
    return same if len(same) >= 5 else [dur for _, dur in durs_rows]


def estimate_job(db: Storage, job: str, start: float, now: float, reqs: list[dict] | None = None) -> dict:
    elapsed = max(0.0, now - start)
    rows = db.query("SELECT run_start, dur_s FROM job_runs WHERE job=? AND status=1 AND dur_s>0 AND run_start >= ? ORDER BY run_start",
                    (job, now - 120 * 86400))
    durs = _hour_slot([(r["run_start"], r["dur_s"]) for r in rows], start)
    mine = [r for r in (reqs or []) if r.get("job_name") == job]
    blocked = any(_blocked(r) for r in mine)
    notes: list[str] = []
    run = cond_remaining(durs, elapsed)
    out = {"kind": "job", "label": job, "start": start, "elapsed_s": elapsed, "notes": notes, "n_history": run.get("n_total", 0)}
    if not run.get("n_total"):
        out.update(reliability="nessuna", method="nessuno storico del job", eta=None, eta_low=None, eta_high=None)
        return out
    est = {"mid": run["mid"], "low": run["low"], "high": run["high"]}
    method = f"storico di {run['n_total']} esecuzioni (solo quelle più lunghe di {int(elapsed // 60)} min)"
    agree = None
    step_info = None
    # step-level estimate
    step_no = None
    for r in mine:
        m = _STEP_RE.search(r.get("program_name") or "")
        if m:
            step_no = int(m.group(1))
            step_req = r
            break
    if step_no:
        srows = db.query("SELECT step_id, step_name, dur_s FROM job_steps WHERE job=? AND status=1 AND dur_s>=0 AND run_start >= ?",
                         (job, now - 90 * 86400))
        by: dict[int, list] = {}
        names: dict[int, str] = {}
        for s in srows:
            by.setdefault(s["step_id"], []).append(s["dur_s"])
            names[s["step_id"]] = s["step_name"]
        cur = by.get(step_no, [])
        if len(cur) >= 5:
            step_elapsed = min(elapsed, (step_req.get("total_elapsed_time") or 0) / 1000)
            c = cond_remaining(cur, step_elapsed)
            later = [sid for sid in by if sid > step_no and len(by[sid]) >= 3]
            mid = c["mid"] + sum(statistics.median(by[s]) for s in later)
            up = math.sqrt((c["high"] - c["mid"]) ** 2 + sum((_q(by[s], 0.9) - statistics.median(by[s])) ** 2 for s in later))
            dn = math.sqrt((c["mid"] - c["low"]) ** 2 + sum((statistics.median(by[s]) - _q(by[s], 0.1)) ** 2 for s in later))
            sest = {"mid": mid, "low": max(0.0, mid - dn), "high": mid + up}
            agree = abs(sest["mid"] - est["mid"]) <= 0.4 * max(est["mid"], 300)
            step_info = {"step_id": step_no, "name": names.get(step_no), "step_elapsed_s": step_elapsed, "later_steps": len(later), "overdue": c["overdue"]}
            if agree:   # two independent readings of the same run: average them
                est = {k: 0.6 * sest[k] + 0.4 * est[k] for k in est}
                method = f"passo {step_no} «{names.get(step_no) or ''}» + passi successivi, confermato dallo storico dell'intera esecuzione"
            else:
                notes.append(f"Lo storico dell'intera esecuzione ({run['mid'] / 60:.0f} min) e quello dei passi ({sest['mid'] / 60:.0f} min) divergono: vale la stima per passi.")
                est = sest
                method = f"passo {step_no} «{names.get(step_no) or ''}» + passi successivi"
            run = {**run, "overdue": run["overdue"] and c["overdue"]}
    if blocked:
        est["high"] *= 1.3
        notes.append("Il job è in attesa di un lock: la stima vale se il blocco si risolve a breve.")
    if run.get("overdue"):
        notes.append("Dura già più di quasi tutte le esecuzioni passate: la stima è solo indicativa.")
    sc = _score(run, agree, blocked)
    out.update(eta=now + est["mid"], eta_low=now + est["low"], eta_high=now + est["high"], remaining_s=est["mid"], method=method,
               reliability=reliability(sc, True), score=sc, step=step_info,
               progress=elapsed / (elapsed + est["mid"]) if est["mid"] + elapsed > 0 else None)
    return out


# ------------------------------------------------------------------ queries
def _norm(stmt: str) -> str:
    s = re.sub(r"\b\d+\b", "?", re.sub(r"'[^']*'", "'?'", (stmt or "").strip()))
    return re.sub(r"\s+", " ", s)[:160]


def _past_executions(db: Storage, req: dict, now: float, days: int = 14) -> list[dict]:
    """Past executions of the same procedure (or statement) taken from the 5 s request samples: duration and reads."""
    obj, stmt = req.get("obj"), _norm(req.get("stmt"))
    if obj:
        rows = db.query("SELECT session_id, ts, elapsed_ms, logical_reads FROM requests WHERE obj=? AND db IS ? AND ts >= ? AND job_name IS NULL "
                        "ORDER BY ts LIMIT 60000", (obj, req.get("db"), now - days * 86400))
    elif stmt:
        rows = db.query("SELECT session_id, ts, elapsed_ms, logical_reads, stmt FROM requests WHERE stmt LIKE ? AND ts >= ? ORDER BY ts LIMIT 60000",
                        (stmt[:40].replace("?", "_") + "%", now - days * 86400))
        rows = [r for r in rows if _norm(r["stmt"]) == stmt]
    else:
        return []
    ex: dict[tuple, dict] = {}
    for r in rows:
        key = (r["session_id"], round(r["ts"] - (r["elapsed_ms"] or 0) / 1000, -1))
        e = ex.setdefault(key, {"dur": 0.0, "reads": 0, "last": 0.0})
        e["dur"] = max(e["dur"], (r["elapsed_ms"] or 0) / 1000)
        e["reads"] = max(e["reads"], r["logical_reads"] or 0)
        e["last"] = max(e["last"], r["ts"])
    cur_key = (req.get("session_id"), round(now - (req.get("total_elapsed_time") or 0) / 1000, -1))
    # finished = not seen in the last 20 s; the running one is excluded
    return [e for k, e in ex.items() if e["last"] < now - 20 and not (k[0] == cur_key[0] and abs(k[1] - cur_key[1]) <= 15)]


def estimate_request(db: Storage, req: dict, now: float | None = None) -> dict:
    now = now or time.time()
    elapsed = (req.get("total_elapsed_time") or 0) / 1000
    label = req.get("obj") or (re.sub(r"\s+", " ", (req.get("stmt") or "").strip())[:80] or req.get("command") or "?")
    out = {"kind": "query", "label": label, "session_id": req.get("session_id"), "db": req.get("db"), "login": req.get("login_name"),
           "command": req.get("command"), "elapsed_s": elapsed, "start": now - elapsed, "notes": []}
    blocked = _blocked(req)
    pc = float(req.get("percent_complete") or 0)
    if pc > 0.5:
        rem = elapsed * (100 - pc) / pc
        spread_lo, spread_hi = (0.85, 1.25) if pc >= 20 else (0.7, 1.8)
        sc = 5 if pc >= 20 else 3
        if not any(str(req.get("command") or "").upper().startswith(c) for c in PCT_COMMANDS):
            sc -= 1
        if blocked:
            sc -= 2
            out["notes"].append("In attesa di un lock: il progresso potrebbe fermarsi.")
        est_ms = req.get("estimated_completion_time")
        if est_ms:
            out["notes"].append(f"SQL Server stima {est_ms / 60000:.0f} min rimanenti.")
        out.update(eta=now + rem, eta_low=now + rem * spread_lo, eta_high=now + rem * spread_hi, remaining_s=rem, progress=pc / 100,
                   method=f"percent_complete riportato da SQL Server ({pc:.0f}%)", reliability=reliability(sc, True), score=sc, n_history=0)
        return out
    past = _past_executions(db, req, now)
    durs = [e["dur"] for e in past if e["dur"] > 0]
    if len(durs) < 3:
        # last resort: the average per execution seen in the Query Store/plan-cache snapshots
        avg = None
        if req.get("obj"):
            q = db.query("SELECT MIN(ts) a, MAX(ts) b, MIN(execs) e0, MAX(execs) e1, MIN(elapsed) t0, MAX(elapsed) t1 FROM qstats WHERE obj=? AND db IS ?",
                         (req["obj"], req.get("db")))
            if q and q[0]["e1"] is not None and (q[0]["e1"] - q[0]["e0"]) >= 3:
                avg = (q[0]["t1"] - q[0]["t0"]) / (q[0]["e1"] - q[0]["e0"]) / 1e6
        if avg and avg > 0:
            rem = max(avg - elapsed, 0.2 * avg) if elapsed < avg else 0.3 * avg
            out.update(eta=now + rem, eta_low=now + rem * 0.5, eta_high=now + rem * 2.5, remaining_s=rem, method="durata media per esecuzione (statistiche piani)",
                       reliability="bassa", score=1, n_history=0, progress=elapsed / (elapsed + rem))
            out["notes"].append("Solo una media: nessuna esecuzione passata campionata, intervallo ampio.")
            return out
        out.update(eta=None, eta_low=None, eta_high=None, reliability="nessuna", method="nessuno storico di query simili", n_history=len(durs))
        return out
    c = cond_remaining(durs, elapsed)
    est = {"mid": c["mid"], "low": c["low"], "high": c["high"]}
    method = f"{len(durs)} esecuzioni passate di {'questa procedura' if req.get('obj') else 'questo statement'}"
    agree = None
    reads_hist = [e["reads"] for e in past if e["reads"] > 0 and e["dur"] > 0]
    cur_reads = req.get("logical_reads") or 0
    if len(reads_hist) >= 5 and cur_reads > 0:
        total = statistics.median(reads_hist)
        frac = cur_reads / total if total else 0
        if 0.05 <= frac < 1.0:
            rem2 = elapsed / frac - elapsed
            agree = abs(rem2 - est["mid"]) <= 0.4 * max(est["mid"], 120)
            out["notes"].append(f"Ha letto il {frac:.0%} delle pagine tipiche: stima per letture {rem2 / 60:.1f} min.")
            if agree:
                est = {k: 0.5 * v + 0.5 * rem2 * (v / est["mid"] if est["mid"] else 1) for k, v in est.items()}
                method += " e avanzamento per letture"
            else:
                out["notes"].append("Durata storica e avanzamento per letture non concordano: stima meno affidabile.")
    if blocked:
        est["high"] *= 1.3
        out["notes"].append("In attesa di un lock: la stima vale se il blocco si risolve a breve.")
    if c.get("overdue"):
        out["notes"].append("Dura già più di quasi tutte le esecuzioni passate: la stima è solo indicativa.")
    sc = _score(c, agree, blocked)
    out.update(eta=now + est["mid"], eta_low=now + est["low"], eta_high=now + est["high"], remaining_s=est["mid"], method=method,
               reliability=reliability(sc, True), score=sc, n_history=len(durs), progress=elapsed / (elapsed + est["mid"]) if est["mid"] + elapsed else None)
    return out


def running_queries(db: Storage, now: float | None = None, min_elapsed_s: float = 30) -> list[dict]:
    """Estimates for the long-running requests that are not SQL Agent jobs (jobs have their own forecast)."""
    now = now or time.time()
    live = db.get_kv("live") or {}
    out = []
    for r in live.get("requests") or []:
        if r.get("job_name") or r.get("command") in ("WAITFOR", None) or (r.get("total_elapsed_time") or 0) / 1000 < min_elapsed_s:
            continue
        if r.get("status") == "background":
            continue
        out.append(estimate_request(db, r, now))
    out.sort(key=lambda x: -x["elapsed_s"])
    return out
