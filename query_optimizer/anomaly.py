"""Anomaly detection: blocking, long-running requests, metric spikes, PLE drops."""
from __future__ import annotations

import statistics
import time
from collections import deque

from . import baselines
from .config import Config

SEV_ORDER = {"info": 0, "warning": 1, "critical": 2}


def slot_of(start) -> str | None:
    """Time band of a run: weekday/weekend + 4-hour block of its start time ('wd-2' = weekday 08-12)."""
    from datetime import datetime
    try:
        d = datetime.fromisoformat(str(start)[:19].replace("T", " "))
    except ValueError:
        return None
    return f"{'we' if d.weekday() >= 5 else 'wd'}-{d.hour // 4}"


def _ts(v) -> float | None:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(v)[:19].replace("T", " ")).timestamp()
    except ValueError:
        return None


class AnomalyDetector:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.history: dict[str, deque] = {
            k: deque(maxlen=cfg.spike_window) for k in ("cpu_sql", "batch_per_sec", "blocked_processes", "ple")
        }
        self._last_emit: dict[str, float] = {}
        self._long_seen: set[tuple] = set()
        self._log_alerted: dict[str, tuple[int, float]] = {}
        self._active_heads: set[int] = set()
        self.baselines: dict[str, dict] = {}  # job name -> {n, median_s, p90_s, max_s}
        self.slot_baselines: dict[tuple, dict] = {}  # (job, slot) -> {n, median_s, p90_s}
        self.metric_bl: dict = {"slots": {}, "span_days": 0}   # dynamic per weekday/hour baselines (baselines.py)
        self.job_dyn: dict = {}                                 # (job, weekday, hour) -> duration baseline
        self.hour_profile: dict[int, dict] = {}      # hour of day -> {cpu_p95, batch_p95} from the last days

    def _cooldown_ok(self, key: str, now: float, cooldown: float | None = None) -> bool:
        if now - self._last_emit.get(key, 0) < (cooldown or self.cfg.anomaly_cooldown_sec):
            return False
        self._last_emit[key] = now
        return True

    def evaluate(self, now: float, metrics: dict, requests: list[dict], chains: list[dict]) -> list[dict]:
        out: list[dict] = []
        out += self._blocking(now, chains)
        out += self._long_requests(now, requests)
        out += self._spikes(now, metrics)
        out += self._ple(now, metrics)
        for k in self.history:
            v = metrics.get(k)
            if v is not None:
                self.history[k].append(v)
        return out

    # -- blocking
    def _blocking(self, now: float, chains: list[dict]) -> list[dict]:
        res = []
        heads = {c["head"]["session_id"] for c in chains}
        for gone in self._active_heads - heads:  # episode ended: a new one must alert again
            for k in [k for k in self._last_emit if k.startswith(f"blocking:{gone}:")]:
                del self._last_emit[k]
        self._active_heads = heads
        for c in chains:
            wait_s = c["max_wait_ms"] / 1000
            if wait_s < self.cfg.blocking_warn_sec:
                continue
            sev = "critical" if wait_s >= self.cfg.blocking_critical_sec else "warning"
            head = c["head"]
            key = f"blocking:{head['session_id']}:{sev}"
            if not self._cooldown_ok(key, now, cooldown=3600):  # once per severity per blocking episode
                continue
            who = head.get("job_name") or head.get("program_name") or head.get("login_name")
            res.append({
                "kind": "blocking", "severity": sev, "key": key,
                "message": (f"La sessione {head['session_id']} ({who}) blocca {c['blocked_count']} "
                            f"sessioni; attesa più lunga {wait_s:.0f} s"),
                "details": {"head_session": head["session_id"], "blocked_count": c["blocked_count"],
                            "max_wait_s": wait_s, "head_job": head.get("job_name"), "head_program": head.get("program_name")},
            })
        return res

    # -- long running (job-aware: compare with the job's own history)
    def _long_requests(self, now: float, requests: list[dict]) -> list[dict]:
        res = []
        generic_ms = self.cfg.long_request_min * 60_000
        for r in requests:
            el = r.get("total_elapsed_time") or 0
            if r.get("command") == "WAITFOR":
                continue
            job = r.get("job_name")
            base = self.baselines.get(job) if job else None
            ident = (r["session_id"], str(r.get("start_time")))
            sb = self.slot_baselines.get((job, slot_of(r.get("start_time")))) if job else None
            st_ts = _ts(r.get("start_time"))
            ex = baselines.job_expected(self.job_dyn, base, sb, job, st_ts) if (job and base and st_ts) else None
            if ex:  # same weekday+hour, else same time band: the right yardstick
                base = {**base, "n": ex["n"], "median_s": ex["median_s"], "p90_s": ex["p90_s"], "slot": ex["basis"] != "tutte le esecuzioni"}
            if base and base["n"] >= 5:
                limit_s = max(self.cfg.job_slow_factor * base["p90_s"], base["median_s"] + 300)
                if el / 1000 < limit_s or ident in self._long_seen:
                    continue
                self._long_seen.add(ident)
                res.append({
                    "kind": "job_slow", "severity": "warning", "key": f"jobslow:{job}:{ident[1]}",
                    "message": (f"Job {job} in corso da {el/60000:.0f} min, di solito {base['median_s']/60:.0f} min "
                                f"(p90 {base['p90_s']/60:.0f} min, {base['n']} esecuzioni{', stessa fascia oraria' if base.get('slot') else ''})"),
                    "details": {"job": job, "session_id": r["session_id"], "elapsed_min": el / 60000,
                                "median_min": base["median_s"] / 60, "p90_min": base["p90_s"] / 60,
                                "ratio_vs_median": (el / 1000) / max(base["median_s"], 1),
                                "db": r.get("db"), "wait_type": r.get("wait_type")},
                })
                continue
            if job and base is None and el < generic_ms * 3:
                continue  # job without history: only flag if really long
            if el < generic_ms or ident in self._long_seen:
                continue
            self._long_seen.add(ident)
            who = job or r.get("obj") or r.get("program_name")
            res.append({
                "kind": "long_running", "severity": "info", "key": f"long:{ident[0]}:{ident[1]}",
                "message": f"Sessione {r['session_id']} ({who}) in corso da {el/60000:.0f} min "
                           f"su {r.get('db')} (attesa: {r.get('wait_type') or 'nessuna'})",
                "details": {"session_id": r["session_id"], "job": job, "obj": r.get("obj"),
                            "db": r.get("db"), "elapsed_min": el / 60000, "logical_reads": r.get("logical_reads")},
            })
        if len(self._long_seen) > 5000:
            self._long_seen.clear()
        return res

    # -- spikes (rolling mean/std)
    def _spikes(self, now: float, metrics: dict) -> list[dict]:
        res = []
        for name, floor in (("cpu_sql", self.cfg.cpu_floor_pct), ("batch_per_sec", self.cfg.batch_floor_per_sec), ("blocked_processes", 3)):
            v = metrics.get(name)
            h = self.history[name]
            if v is None or len(h) < max(12, self.cfg.spike_window // 5):
                continue
            mean, std = statistics.fmean(h), statistics.pstdev(h)
            std = max(std, 1e-6 if name != "cpu_sql" else 3.0)  # avoid hair-trigger on flat series
            z = (v - mean) / std
            typical = self.hour_profile.get(time.localtime(now).tm_hour, {}).get({"cpu_sql": "cpu_p95", "batch_per_sec": "batch_p95"}.get(name, ""))
            b = baselines.expected(self.metric_bl, name, now) if self.metric_bl.get("span_days", 0) >= baselines.MIN_DAYS else None
            if b and v <= baselines.threshold(b):
                continue  # inside the normal range for this weekday and hour
            if typical and v <= typical * 1.1:
                continue  # normal for this hour of the day (e.g. the nightly ETL): not an anomaly
            if v >= floor and z >= self.cfg.spike_zscore and self._cooldown_ok(f"spike:{name}", now):
                sev = "critical" if (name == "cpu_sql" and v >= 90) or z >= self.cfg.spike_zscore * 2 else "warning"
                res.append({
                    "kind": "spike", "severity": sev, "key": f"spike:{name}",
                    "message": {"cpu_sql": f"CPU di SQL Server al {v:.0f}%, di solito {mean:.0f}%",
                                "batch_per_sec": f"{v:.0f} richieste al secondo, di solito {mean:.0f}",
                                "blocked_processes": f"{v:.0f} sessioni bloccate insieme, di solito {mean:.0f}"}[name],
                    "details": {"metric": name, "value": v, "mean": mean, "std": std, "z": z},
                })
        return res

    # -- PLE
    def _ple(self, now: float, metrics: dict) -> list[dict]:
        v = metrics.get("ple")
        h = self.history["ple"]
        if v is None:
            return []
        if len(h) >= 12:
            med = statistics.median(h)
            if v < self.cfg.ple_critical and med > v * 2 and self._cooldown_ok("ple", now, cooldown=1800):
                return [{"kind": "memory_pressure", "severity": "warning", "key": "ple",
                         "message": f"Page life expectancy scesa a {v} s (mediana recente {med:.0f} s)",
                         "details": {"ple": v, "median": med}}]
            if med < self.cfg.ple_critical and self._cooldown_ok("ple_low", now, cooldown=6 * 3600):
                return [{"kind": "memory_pressure", "severity": "info", "key": "ple_low",
                         "message": f"Page life expectancy sempre bassa (mediana {med:.0f} s): la memoria è sotto "
                                    f"pressione costante, aspettati molte letture da disco",
                         "details": {"ple": v, "median": med}}]
        return []

    def _write_verdict(self, db: str, files: list[dict], io_wait_ms: dict | None) -> tuple[str, str, str]:
        """Is a high write latency real? Log files matter (WRITELOG); data-file latency is usually a checkpoint /
        lazy-writer burst (many async writes queued at once) unless queries actually waited on I/O."""
        mine = [f for f in files if f["db"] == db and f["writes"] >= 100]
        worst = max(mine, key=lambda f: f["avg_write_ms"], default=None)
        waited = sum((io_wait_ms or {}).values())
        wlog = (io_wait_ms or {}).get("WRITELOG", 0)
        if worst and worst["ftype"] == "LOG" and worst["avg_write_ms"] >= self.cfg.io_write_warn_ms:
            return "real_log", "warning", (f"REALE: il file di log {worst['file']} ({worst.get('drive') or '?'}) è lento "
                                           f"({worst['avg_write_ms']:.0f} ms a scrittura); i commit lo aspettano (WRITELOG {wlog/1000:.0f} s in 5 min)")
        if waited >= 15_000:
            return "real_waits", "warning", f"le query hanno atteso il disco per {waited/1000:.0f} s negli ultimi 5 min: la latenza le sta rallentando"
        if worst:
            return "burst", "info", (f"probabile raffica di checkpoint su {worst['file']} (scrittura media {worst['avg_write_kb']:.0f} KB): "
                                     f"le query hanno atteso il disco solo {waited/1000:.1f} s in 5 min, quindi probabilmente innocua")
        return "unverified", "warning", "per-file detail not available"

    # -- slow-cycle signals (resources, I/O, jobs, deadlocks)
    def evaluate_slow(self, now: float, res: dict | None, io_rates: list[dict], new_failures: list[dict],
                      new_deadlocks: list[dict], io_wait_ms: dict | None = None) -> list[dict]:
        c, out = self.cfg, []

        def emit(kind, sev, key, msg, details, cooldown=3600):
            if self._cooldown_ok(key, now, cooldown):
                out.append({"kind": kind, "severity": sev, "key": key, "message": msg, "details": details})

        for r in (res or {}).get("log_pct", []):
            pct = r["pct_log_used"]
            if pct >= c.log_warn_pct:
                # a log that sits at the same fill level is one problem, not one every hour: re-alert only if it got
                # worse by >= 3 points, or once a day
                last = self._log_alerted.get(r["db"])
                if last and pct < last[0] + 3 and now - last[1] < 86400:
                    continue
                self._log_alerted[r["db"]] = (pct, now)
                reuse = {x["db"]: x["wait"] for x in res.get("log_reuse", [])}.get(r["db"])
                emit("log_space", "critical" if pct >= c.log_crit_pct else "warning", f"log:{r['db']}",
                     f"Log delle transazioni di {r['db']} pieno al {pct}%" + (f" (log_reuse_wait: {reuse})" if reuse else ""),
                     {"db": r["db"], "pct": pct, "log_reuse_wait": reuse})
        for t in (res or {}).get("tempdb", []):
            if t["tempdb_mb"] >= c.tempdb_warn_mb:
                emit("tempdb", "warning", f"tempdb:{t['session_id']}",
                     f"La sessione {t['session_id']} usa {t['tempdb_mb']/1024:.1f} GB di tempdb",
                     {"session_id": t["session_id"], "tempdb_mb": t["tempdb_mb"]})
        for t in (res or {}).get("open_tx", []):
            if t["status"] == "sleeping" and t["age_s"] >= c.open_tx_warn_min * 60:
                emit("open_transaction", "warning", f"opentx:{t['session_id']}",
                     f"La sessione inattiva {t['session_id']} ({t.get('login_name')}) tiene aperta una transazione da "
                     f"{t['age_s']/60:.0f} min su {t.get('db')}", dict(t))
        waiting = [m for m in (res or {}).get("mem_grants", []) if (m.get("wait_time_ms") or 0) >= 30_000]
        if waiting:
            emit("memory_grant", "warning", "memgrant", f"{len(waiting)} richieste in attesa di memoria "
                 f"(la più lunga da {max(m['wait_time_ms'] for m in waiting)/1000:.0f} s)", {"sessions": [m["session_id"] for m in waiting]})
        for io in io_rates:
            if io["writes"] >= 1000 and io["avg_write_ms"] >= c.io_write_warn_ms:
                verdict, sev, note = self._write_verdict(io["db"], (res or {}).get("io_files", []), io_wait_ms)
                emit("io_latency", sev, f"iow:{io['db']}", f"Latenza di scrittura su {io['db']}: {io['avg_write_ms']:.0f} ms in media "
                     f"nell'ultimo intervallo ({io['writes']} scritture) - {note}", {**io, "verdict": verdict})
            if io["reads"] >= 1000 and io["avg_read_ms"] >= c.io_read_warn_ms:
                emit("io_latency", "warning", f"ior:{io['db']}", f"Latenza di lettura su {io['db']}: {io['avg_read_ms']:.0f} ms in media "
                     f"nell'ultimo intervallo ({io['reads']} letture)", dict(io))
        for f in new_failures:
            out.append({"kind": "job_failed", "severity": "warning", "key": f"jobfail:{f['job']}:{f['run_start']}",
                        "message": f"Job {f['job']} fallito (avviato {f['run_start']}, durata {f['dur_s']} s)", "details": dict(f)})
        for d in new_deadlocks:
            out.append({"kind": "deadlock", "severity": "warning", "key": f"deadlock:{d['key']}",
                        "message": f"Deadlock at {d['ts']}: {d['summary']}", "details": {"deadlock_key": d["key"], **d}})
        return out
