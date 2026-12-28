"""Collector loop: polls the source, computes deltas, persists samples, tracks blocking, raises anomalies."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import statistics
import sys
import threading
import time
import traceback
import urllib.request
import xml.etree.ElementTree as ET
from collections import deque

from . import analytics, job_history
from .anomaly import AnomalyDetector, slot_of
from .blocking import build_chains, chain_signature
from .config import Config
from .notifier import Notifier
from .sources import DemoSource, SqlServerSource
from .storage import Storage

log = logging.getLogger("qoa.collector")

# error keys of fetch_slow that are sub-queries of a part
PART_OF = {k: "resources" for k in ("version_store", "tempdb", "log_pct", "log_reuse", "open_tx", "mem_grants", "io", "io_files")}


class Collector:
    def __init__(self, cfg: Config, storage: Storage, source=None):
        self.cfg, self.db = cfg, storage
        try:
            from . import incidents
            n = incidents.relabel(storage)  # v9.3: old incidents titled with a raw kind
            if n:
                log.info("relabelled %d old incident titles", n)
        except Exception:  # noqa: BLE001 - cosmetic only
            log.exception("relabel of old incident titles failed")
        self.source = source or (DemoSource(cfg) if cfg.demo else SqlServerSource(cfg))
        self.detector = AnomalyDetector(cfg)
        self._prev_batch: tuple[float, int] | None = None
        self._prev_waits: dict[str, tuple[int, int]] | None = None
        self._open_events: dict[int, int] = {}  # head_session -> event id
        # v9.5: last sample of the previous run, to recap what happened while the monitor was off (offline.py)
        last = storage.query("SELECT MAX(ts) t FROM metrics")[0]["t"]
        self._last_sample: float | None = last
        self._offline: dict | None = None
        self._jobhist_ts = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_purge = 0.0
        self.last_error: str | None = None
        self.last_ok: float | None = None
        self._slow_due: dict[str, float] = {}
        self._started = time.time()
        self._prev_io: dict[str, dict] | None = None
        self._jobs_loaded = False
        self._deadlocks_loaded = False
        self.slow_errors: dict[str, str] = {}
        self.notifier = Notifier(cfg)
        from .ssas import SsasMonitor
        self.ssas = SsasMonitor(cfg, self.db, lambda a, now: self._raise(a))
        self.async_slow = False       # True once started as a real service: the slow cycle runs in its own thread/connection
        self._slow_thread: threading.Thread | None = None
        self._slow_src = None
        self.slow_running_since: float | None = None
        self._gen = 0                               # v9.8.1: bumped when a stuck sampling thread is replaced
        self.tick_started: float | None = None
        # v9.9: registro della raccolta e dati per la pagina «Salute di QOA»
        self.fetch_times: deque[float] = deque(maxlen=200)      # seconds taken by the last reads from the server
        self.slow_parts: dict[str, dict] = {}                   # part -> last attempt, last success, error
        self.slow_next: dict[str, float] = {}                   # part -> seconds between two runs
        self._run_logged = False
        self.notifier.slack.db = self.db
        from .archive import Archiver
        self.archiver = Archiver(cfg, self.db)
        self.analyzer = None  # set by the app: ClaudeAnalyzer (only used if the user enabled auto-analysis)
        self.push = None  # set by the app: PushManager (browser push notifications)
        self.metric_bl: dict = {"slots": {}, "span_days": 0}
        from . import baselines as _bl
        self.dev = _bl.DeviationTracker(cfg.baseline_sustain_samples, k=cfg.baseline_sigma)
        self._load_baselines()
        # blocking episodes left open by a previous run (restart, PC off) can never be closed by us: close them at the
        # last time they were actually seen, instead of leaving them 'ongoing' forever
        self.db.execute("UPDATE blocking_events SET resolved_at=last_seen WHERE resolved_at IS NULL")

    # ---- lifecycle
    def event(self, kind: str, detail: str = "", ts: float | None = None) -> None:
        """A line in the collection log (collector_events). Best effort: it must never stop the collection."""
        try:
            self.db.execute("INSERT INTO collector_events(ts,kind,detail) VALUES(?,?,?)", (ts or time.time(), kind, str(detail)[:300]))
        except Exception:  # noqa: BLE001
            log.warning("cannot write the collection log (%s)", kind, exc_info=True)

    def start(self):
        from . import selfcheck
        stopped = selfcheck.take_stop_marker(self.db, time.time())     # closed from the tray icon or by an update
        if stopped:
            self.event("stop", stopped[1], stopped[0])
        self.event("start", f"pid {os.getpid()}")
        self._run_logged = True
        # the slow cycle (job history copy, maintenance, Query Store, SSIS...) can take minutes the first time: it must never
        # delay the 5-second sampling, so it gets its own thread AND its own SQL connection (pyodbc connections are not shared)
        self.async_slow = True
        clone = getattr(self.source, "clone", None)
        self._slow_src = clone() if callable(clone) else None
        if self._slow_src is None:
            self.async_slow = False
        self._start_loop()
        threading.Thread(target=self._watchdog, name="collector-watchdog", daemon=True).start()

    def _start_loop(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="collector", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._run_logged:
            self._run_logged = False
            self.event("stop", "chiusura")

    # ---- v9.8.1: the query timeout is enforced by the ODBC driver; this covers the case where even that does not return
    def _watchdog(self) -> None:
        while not self._stop.wait(10):
            try:
                self.check_stall(time.time())
            except Exception:  # noqa: BLE001
                log.exception("watchdog failed")

    def check_stall(self, now: float) -> bool:
        """Replace the sampling thread (and its SQL connection) if a cycle has been running for too long."""
        if self.slow_running_since and now - self.slow_running_since > max(7200, 4 * self.cfg.slow_query_timeout_sec):
            log.error("slow cycle stuck for %.0f s: starting a new connection%s", now - self.slow_running_since, self._where(self._slow_thread))
            clone = getattr(self.source, "clone", None)
            self._slow_src = clone() if callable(clone) else self._slow_src
            self._slow_thread, self.slow_running_since = None, None
        limit = max(120, 4 * self.cfg.query_timeout_sec)
        started = self.tick_started
        if not started or now - started <= limit:
            return False
        log.error("sampling stuck for %.0f s: replacing the thread and the SQL connection%s", now - started, self._where(self._thread))
        where = self._where_short(self._thread)
        self._replace_sampler()
        self.last_error = f"Lettura bloccata da {now - started:.0f} s: connessione riaperta"
        self.event("stall", f"ferma da {now - started:.0f} s" + (f" in {where}" if where else ""), started)   # ora di inizio della lettura
        return True

    def _replace_sampler(self) -> None:
        """A new sampling thread with a new SQL connection; the old one notices the new generation and gives up."""
        self._gen += 1
        self.tick_started = None
        fresh = getattr(self.source, "fresh", None)
        if callable(fresh):
            self.source = fresh()
        self._start_loop()

    def reconnect(self) -> str:
        """«Riapri la connessione» asked by the user: same mechanism as the watchdog, without waiting."""
        self._replace_sampler()
        self.event("reconnect", "richiesto dall'utente")
        return "Connessione riaperta: la prossima lettura parte subito."

    @staticmethod
    def _where(thread: threading.Thread | None) -> str:
        """Stack of a stuck thread, so the log says which call never returned."""
        frame = sys._current_frames().get(thread.ident) if thread is not None else None
        return "\n" + "".join(traceback.format_stack(frame)) if frame is not None else ""

    @staticmethod
    def _where_short(thread: threading.Thread | None) -> str:
        """The innermost QOA function of a stuck thread, e.g. «fetch (sources.py)»."""
        frame = sys._current_frames().get(thread.ident) if thread is not None else None
        here = os.path.dirname(os.path.abspath(__file__))
        inner = frame
        while frame is not None and not os.path.abspath(frame.f_code.co_filename).startswith(here):
            frame = frame.f_back
        frame = frame or inner
        return f"{frame.f_code.co_name} ({os.path.basename(frame.f_code.co_filename)})" if frame is not None else ""

    def _loop(self):
        fails, gen = 0, self._gen
        while not self._stop.is_set() and gen == self._gen:
            t0 = time.time()
            self.tick_started = t0
            try:
                self.tick(t0)
                if gen != self._gen:    # replaced while stuck: leave the state to the new thread
                    return
                self.tick_started = None
                self.last_error, self.last_ok = None, t0
                if fails:
                    self.event("recovered", f"dopo {fails} tentativi falliti", t0)
                if fails >= 6:
                    self._raise({"kind": "collector_down", "severity": "info", "key": "collector_up",
                                 "message": f"Raccolta dati ripresa dopo {fails} tentativi falliti", "details": {}})
                fails = 0
            except Exception as e:  # keep running, reconnect on next cycle
                if gen != self._gen:
                    return
                self.tick_started = None
                fails += 1
                self.last_error = f"{type(e).__name__}: {e}"
                if fails == 1:
                    self.event("error", self.last_error, t0)
                    log.exception("collector tick failed")
                else:  # no traceback spam while the server is unreachable
                    log.warning("collector still failing (%d): %s", fails, str(e)[:200])
                if fails == 6:
                    self._raise({"kind": "collector_down", "severity": "critical", "key": "collector_down",
                                 "message": f"Il monitor non riesce a leggere dal server: {str(e)[:160]}", "details": {}})
                if hasattr(self.source, "reset"):
                    self.source.reset()
            wait = self.cfg.poll_interval_sec * min(6, 1 + fails) if fails else self.cfg.poll_interval_sec
            self._stop.wait(max(0.5, wait - (time.time() - t0)))

    # ---- one cycle (public so tests can drive it)
    def tick(self, now: float | None = None) -> dict:
        now = now or time.time()
        gen = self._gen
        began = time.monotonic()
        raw = self.source.fetch()
        if gen != self._gen:      # this cycle was abandoned by the watchdog: its data is old
            return {}
        self.fetch_times.append(time.monotonic() - began)
        requests, counters = raw["requests"], raw["counters"]

        batch = counters.get("Batch Requests/sec")
        batch_per_sec = None
        if batch is not None:
            if self._prev_batch and now > self._prev_batch[0] and batch >= self._prev_batch[1]:
                batch_per_sec = (batch - self._prev_batch[1]) / (now - self._prev_batch[0])
            self._prev_batch = (now, batch)

        wait_deltas = self._wait_deltas(raw["waits"])
        cpu = raw.get("cpu") or {}
        metrics = {
            "cpu_sql": cpu.get("sql_cpu"), "cpu_idle": cpu.get("idle"), "batch_per_sec": batch_per_sec,
            "user_connections": counters.get("User Connections"), "ple": counters.get("Page life expectancy"),
            "blocked_processes": sum(1 for r in requests if (r.get("blocking_session_id") or 0) > 0),
            "active_requests": len([r for r in requests if r.get("command") != "WAITFOR"]),
            "running_jobs": len(raw.get("jobs", [])),
            "memory_gb": (counters["Total Server Memory (KB)"] / 1048576) if counters.get("Total Server Memory (KB)") else None,
            "target_gb": (counters["Target Server Memory (KB)"] / 1048576) if counters.get("Target Server Memory (KB)") else None,
            "grants_pending": counters.get("Memory Grants Pending"),
        }
        chains = build_chains(requests, raw.get("idle_blockers", []))
        from . import offline
        if offline.gap(self._last_sample, now, self.cfg.offline_recap_min):
            self._offline = {"t0": self._last_sample, "t1": now, "since": now}
            log.info("no samples for %.0f min: building the recap", (now - self._last_sample) / 60)
        self._last_sample = now
        self._slow_dispatch(now)
        self.db.save_sample(now, metrics, requests, wait_deltas)
        event_ids = self._track_blocking(now, chains)

        for a in self.detector.evaluate(now, metrics, requests, chains):
            self._raise(a, event_ids)
        if self.cfg.dynamic_baselines:
            floors = {"cpu_sql": self.cfg.cpu_floor_pct, "batch_per_sec": self.cfg.batch_floor_per_sec, "blocked_processes": 3, "active_requests": 10}
            for a in self.dev.check(now, metrics, self.metric_bl, floors):
                self._raise(a)

        self.db.set_kv("live", {"ts": now, "metrics": metrics, "requests": requests, "jobs": raw.get("jobs", []),
                                "chains": chains, "top_waits": wait_deltas[:10]})
        self._housekeeping(now)
        self.ssas.maybe_poll(now)
        if getattr(self, "pbi", None) is not None:     # v8: sezione Power BI (poller in un thread suo)
            self.pbi.maybe_poll(now)
        if now - self._last_purge > 3600:
            self.db.purge(self.cfg.retention_days, self.cfg.job_history_keep_days)
            self._last_purge = now
        return metrics

    # ---- anomaly helper (+ webhook notification)
    def _raise(self, a: dict, event_ids: dict | None = None) -> int:
        ev = (event_ids or {}).get(a["details"].get("head_session")) if a["kind"] == "blocking" else None
        if ev:
            rec = self.db.query("SELECT signature FROM blocking_events WHERE id=?", (ev,))
            sig = rec[0]["signature"] if rec else None
            if sig:
                n = self.db.query("SELECT COUNT(*) c FROM blocking_events WHERE signature=? AND id<>?", (sig, ev))[0]["c"]
                a["details"]["signature"], a["details"]["seen_before"] = sig, n
                if n:
                    a["message"] += " (già visto un'altra volta)" if n == 1 else f" (già visto altre {n} volte)"
        if a["kind"] == "memory_pressure" and a["key"] in ("ple", "ple_low"):
            try:
                sus = analytics.read_suspects(self.db, time.time())
                if sus:
                    a["details"]["suspects"] = sus
                    a["message"] += ". Chi legge di più: " + "; ".join(
                        f"sessione {x['session_id']} {x['job'] or x['obj'] or x['login']} ({x['gb_read']:.1f} GB letti)" for x in sus)
            except Exception:  # noqa: BLE001
                log.exception("PLE suspects failed")
        aid = self.db.add_anomaly(a["kind"], a["severity"], a["key"], a["message"], a["details"], ev)
        if self.db.is_silenced(a["kind"], a["message"], a["details"]):
            self.db.execute("UPDATE anomalies SET acknowledged=1 WHERE id=?", (aid,))  # recorded, but no alerts
            return aid
        try:   # group with related alerts into an incident (probable root cause + chain)
            from . import incidents
            iid = incidents.attach(self.db, aid, a, window_min=self.cfg.incident_window_min)
            if iid:
                a["incident_id"] = iid
                inc = self.db.query("SELECT n_events, title FROM incidents WHERE id=?", (iid,))
                if inc and inc[0]["n_events"] > 1:
                    a["message"] += f" [incidente #{iid}: {inc[0]['n_events']} eventi correlati]"
        except Exception:  # noqa: BLE001  (grouping must never break alerting)
            log.exception("incident grouping failed")
        self._notify(a, aid)
        if self.push is not None:
            try:
                self.push.notify_anomaly(a, aid, ev)
            except Exception:  # noqa: BLE001  (a push failure must never break collection)
                log.exception("push notification failed")
        if self.analyzer is not None:
            try:
                self.analyzer.maybe_auto(a, aid, ev)  # no-op unless the user enabled auto-analysis
            except Exception:  # noqa: BLE001
                log.exception("auto analysis failed")
        return aid

    def _notify(self, a: dict, aid: int | None = None) -> None:
        self.notifier.anomaly(a, aid)

    def post_text(self, text: str) -> None:
        self.notifier.send(f"{self.cfg.server}", text, "critical")

    def _housekeeping(self, now: float) -> None:
        if now - getattr(self, "_hk_last", 0) < 60:
            return
        self._hk_last = now
        if now - getattr(self, "_profile_ts", 0) > 3600:
            self._profile_ts = now
            self.detector.hour_profile = analytics.hour_profile(self.db)
        for fn in (self._escalate, self._scheduled_reports, self._forecast_and_incidents, lambda n: self.notifier.slack.flush_held(n), self._archive_tick,
                   self._offline_recap, self._check_fixes):
            try:
                fn(now)
            except Exception:  # noqa: BLE001
                log.exception("housekeeping %s failed", fn.__name__)

    def _offline_recap(self, now: float) -> None:
        """v9.5: one recap once the missing history is back (job history, Query Store, Power BI), or after 15 minutes at the latest."""
        o = self._offline
        if not o:
            return
        pbi = getattr(self, "pbi", None)
        pbi_ok = pbi is None or not self.cfg.pbi_enabled or (pbi._last_poll >= o["t1"] and not pbi._busy)
        if not (self._jobhist_ts >= o["t1"] and o.get("qs_done") and pbi_ok) and now - o["since"] < 900:
            return
        from . import offline
        r = offline.build(self.db, o["t0"], o["t1"], o.get("queries"), now, jobs_ok=self._jobhist_ts >= o["t1"])
        self.db.set_kv("offline_recap", r)
        self._offline = None
        if r["level"] in ("warn", "info"):       # everything fine: shown in the app, no notification
            self._push_info(offline.push_payload(r, self.cfg.server), "offline")

    def _check_fixes(self, now: float) -> None:
        from . import fixes
        for a in fixes.finish_due(self.db, now):
            self._push_info(fixes.push_payload(a, self.cfg.server), "fix_result")

    def _push_info(self, payload: dict, kind: str) -> None:
        """A push that is not an alert: ignores the severity threshold, respects the kinds muted on each device."""
        push = self.push
        if push is not None and push.available:
            threading.Thread(target=push.send, args=(payload, lambda s: not push._muted(s, kind)), daemon=True).start()

    def _archive_tick(self, now: float) -> None:
        a = self.archiver
        if a.enabled() and not a._lock.locked() and now - a.last_sync >= max(1, self.cfg.history_interval_min) * 60:
            threading.Thread(target=a.maybe_sync, args=(now,), daemon=True, name="qoa-archive").start()

    def _forecast_and_incidents(self, now: float) -> None:
        from . import forecast, incidents
        incidents.close_stale(self.db, now, self.cfg.incident_window_min)
        if not self.cfg.forecast_enabled:
            return
        for a in forecast.alerts(forecast.forecast(self.db, self.cfg, now)):
            if self.detector._cooldown_ok(a["key"], now, cooldown=6 * 3600):
                self._raise(a)

    def _scheduled_reports(self, now: float) -> None:
        from datetime import datetime
        from pathlib import Path
        from . import reports
        cfg = self.cfg
        if cfg.report_daily_hour < 0 and cfg.report_weekly_day < 0:
            return
        d = datetime.fromtimestamp(now)
        if d.hour != (cfg.report_daily_hour if cfg.report_daily_hour >= 0 else 8):   # v9.3: settimanale anche senza giornaliero (alle 08)
            return
        todo = [("daily", 24)] if cfg.report_daily_hour >= 0 else []
        if cfg.report_weekly_day >= 0 and d.weekday() == cfg.report_weekly_day:
            todo.append(("weekly", 168))
        last = self.db.get_kv("report_last") or {}
        for kind, hours in todo:
            key = d.strftime("%Y%m%d")
            if last.get(kind) == key:
                continue
            last[kind] = key
            self.db.set_kv("report_last", last)
            md = reports.period_md(self.db, hours, cfg.server)
            out = Path(cfg.db_path).parent / "reports"
            out.mkdir(parents=True, exist_ok=True)
            name = f"{kind}-{key}.md"
            (out / name).write_text(md, encoding="utf-8")
            self.notifier.send(f"Report {kind} {cfg.server}", md[:3000] + ("\n…" if len(md) > 3000 else ""), "critical",
                               attachment=(name, md), slack=True)
            self.db.audit("collector", "report_generated", None, {"file": name})

    def _escalate(self, now: float) -> None:
        """Critical alerts nobody has read after notify_escalate_min get one reminder."""
        mins = self.cfg.notify_escalate_min
        if not mins:
            return
        rows = self.db.query("SELECT id, kind, severity, message, details FROM anomalies WHERE severity='critical' "
                             "AND acknowledged=0 AND ts BETWEEN ? AND ? AND id NOT IN (SELECT CAST(detail AS INTEGER) FROM audit WHERE action='escalated')",
                             (now - 6 * 3600, now - mins * 60))
        for r in rows:
            if self.db.is_silenced(r["kind"], r["message"], json.loads(r["details"] or "{}")):
                continue
            self.notifier.anomaly({"severity": "critical", "message": r["message"]}, r["id"], reminder=True)
            self.db.audit("collector", "escalated", None, str(r["id"]))

    def _slow_dispatch(self, now: float) -> None:
        if not self.async_slow:
            self.tick_slow(now)
            return
        if self._slow_thread is not None and self._slow_thread.is_alive():
            return   # previous slow cycle still running (first copy of the job history, maintenance...)

        def run():
            self.slow_running_since = time.time()
            try:
                self.tick_slow(now)
            except Exception:  # noqa: BLE001
                log.exception("slow cycle crashed")
                try:
                    self._slow_src.reset()
                except Exception:  # noqa: BLE001
                    pass
            finally:
                self.slow_running_since = None
        self._slow_thread = threading.Thread(target=run, name="collector-slow", daemon=True)
        self._slow_thread.start()

    # ---- slow cycle: resources every slow_interval, jobs/deadlocks/qstats on their own cadence
    def _load_baselines(self):
        rows = self.db.query("SELECT * FROM job_baselines")
        self.detector.baselines = {r["job"]: r for r in rows}
        self.detector.slot_baselines = {(r["job"], r["slot"]): r for r in self.db.query("SELECT * FROM job_baselines_slot")}
        self._jobs_loaded = bool(rows)
        from . import baselines as bl
        try:
            self.metric_bl = bl.load_metric_baselines(self.db)
            self.detector.metric_bl = self.metric_bl
            self.detector.job_dyn = bl.load_job_dynamic(self.db)
        except Exception:  # noqa: BLE001
            log.exception("loading dynamic baselines failed")

    def tick_slow(self, now: float) -> None:
        cfg = self.cfg
        cadence = {"resources": cfg.slow_interval_sec, "jobs": cfg.jobs_refresh_sec,
                   "deadlocks": cfg.deadlock_refresh_sec, "qstats": cfg.qstats_refresh_sec,
                   "jobhist": cfg.job_history_refresh_sec, "jobdefs": cfg.job_definitions_refresh_sec}
        if cfg.procstats_refresh_sec:
            cadence["procstats"] = cfg.procstats_refresh_sec
        if cfg.querystore_refresh_sec:
            cadence["querystore"] = cfg.querystore_refresh_sec
            self._slow_due.setdefault("querystore", self._started + (0 if cfg.demo else 180))   # after the maintenance check that tells where Query Store is ON
        if cfg.ssis_refresh_sec:
            cadence["ssis"] = cfg.ssis_refresh_sec
            self._slow_due.setdefault("ssis", self._started + (0 if cfg.demo else 60))
        if not cfg.demo:   # daily check of our copy against what the server really holds
            cadence["jobcheck"] = 86400
            self._slow_due.setdefault("jobcheck", self._started + 240)
        if cfg.baseline_refresh_sec:
            cadence["baselines"] = cfg.baseline_refresh_sec
            self._slow_due.setdefault("baselines", self._started + (0 if cfg.demo else 90))
        if cfg.deps_refresh_sec:
            cadence["deps"] = cfg.deps_refresh_sec
            self._slow_due.setdefault("deps", self._started + (0 if cfg.demo else 300))
        if cfg.index_refresh_sec:
            cadence["indexes"] = cfg.index_refresh_sec
            self._slow_due.setdefault("indexes", self._started + (0 if cfg.demo else 600))
        if cfg.maintenance_refresh_sec:
            cadence["maintenance"] = cfg.maintenance_refresh_sec
            self._slow_due.setdefault("maintenance", self._started + 120)  # not at boot: let the main collectors settle first
        self.slow_next = cadence
        parts = {p for p, every in cadence.items() if now >= self._slow_due.get(p, 0)}
        resync = self.db.get_kv("jobhist_resync")     # requested from the dashboard: re-read the whole window from the server
        if resync:
            parts |= {"jobcheck", "jobhist"} if not cfg.demo else {"jobhist"}
            self._slow_due["jobcheck"] = now + 86400
        off = self._offline
        if not parts and not (off and not off.get("qs_done")):
            return
        for p in parts:
            self._slow_due[p] = now + cadence[p]
        src = self._slow_src if (self.async_slow and self._slow_src is not None) else self.source
        if off and not off.get("qs_done"):      # v9.5: once per pause, right after the restart
            parts.add("offline_qs")
            src.offline_window = (off["t0"], off["t1"])
        src.jobhist_last = job_history.last_instance(self.db)
        src.jobhist_full, src.jobhist_days = False, 0
        if "jobcheck" in parts and hasattr(src, "jobhist_check"):
            try:
                self._job_history_check(src, now, resync)
                parts.add("jobhist")
                self._part_done("jobcheck", now)
            except Exception as e:  # noqa: BLE001
                log.warning("job history check failed: %s", e)
                self._part_done("jobcheck", now, f"{type(e).__name__}: {e}")
                if hasattr(src, "reset"):
                    src.reset()
        parts.discard("jobcheck")
        if resync and cfg.demo:
            self.db.execute("DELETE FROM kv WHERE k='jobhist_resync'")
        src._kv_maintenance_dbs = lambda: (self.db.get_kv("maintenance") or {}).get("databases", [])
        if "baselines" in parts:   # local computation on our own history: independent of the server connection
            try:
                from . import baselines as bl
                bl.build_metric_baselines(self.db, now)
                bl.build_job_dynamic(self.db, now)
                self._load_baselines()
                self._part_done("baselines", now)
            except Exception as e:  # noqa: BLE001
                log.exception("baseline refresh failed")
                self._part_done("baselines", now, f"{type(e).__name__}: {e}")
        try:
            raw = src.fetch_slow(parts)
        except Exception as e:  # noqa: BLE001  (never let the slow cycle break the fast one)
            if hasattr(src, "reset"):
                src.reset()
            self.slow_errors = {"fetch_slow": f"{type(e).__name__}: {e}"}
            log.exception("slow cycle failed")
            for p in parts - {"baselines"}:
                self._part_done(p, now, self.slow_errors["fetch_slow"])
            return
        self.slow_errors = raw.get("errors", {})
        errors: dict[str, str] = {}
        for k, msg in self.slow_errors.items():     # sub-queries are reported under the part they belong to
            errors.setdefault(PART_OF.get(k, k), msg)
        for p in (parts - {"baselines"}) | set(errors):
            self._part_done(p, now, errors.get(p))
        if "offline_qs" in parts:
            off["queries"], off["qs_done"] = raw.get("offline_qs"), True
        if raw.get("procstats"):
            with self.db._lock:
                self.db.conn.executemany("INSERT INTO procstats VALUES(?,?,?,?,?,?,?)",
                                         [(now, r["db"], r["obj"], r["execs"], r["elapsed"], r["worker"], r["reads"]) for r in raw["procstats"]])
                self.db.conn.commit()
        res = raw.get("resources")
        io_rates: list[dict] = []
        if res is not None:
            io_rates = self._io_rates(res.get("io", []), now)
            res["io_rates"] = io_rates
            res["io_files"] = self._file_rates(res.get("io_files", []), now)
            res["io_totals"] = self._io_totals
            self.db.execute("INSERT OR REPLACE INTO resources VALUES(?,?)", (now, json.dumps(res, default=str)))
            self.db.set_kv("resources", {"ts": now, **res})
        failures = self._process_jobs(now, raw["jobs_history"]) if "jobs_history" in raw else []
        deadlocks = self._process_deadlocks(now, raw["deadlocks"]) if "deadlocks" in raw else []
        if "qstats" in raw:
            with self.db._lock:
                self.db.conn.executemany(
                    "INSERT INTO qstats VALUES(?,?,?,?,?,?,?,?,?,?)",
                    [(now, q["h"], q["so"], q["execution_count"], q["total_worker_time"], q["total_logical_reads"],
                      q["total_elapsed_time"], q["db"], q["obj"], q["stmt"]) for q in raw["qstats"]])
                self.db.conn.commit()
        if "jobhist" in raw or "jobdefs" in raw or "jobdefs_built" in raw:
            try:
                self._process_jobhist(now, raw)
            except Exception:  # noqa: BLE001  (job analysis must never break the monitor)
                log.exception("job history copy failed")
            if "jobhist" in raw and "jobhist" not in self.slow_errors:
                self._jobhist_ts = now
        if "ssis" in raw:
            self.db.set_kv("ssis", raw["ssis"])
        if "querystore" in raw:
            from . import querystore
            self.db.set_kv("querystore", raw["querystore"])
            for a in querystore.findings(raw["querystore"], now):
                if self.detector._cooldown_ok(a["key"], now, cooldown=7 * 86400):
                    self._raise(a)
        if raw.get("indexes"):
            from . import plans as _plans
            self.db.set_kv("indexes", raw["indexes"])
            for a in _plans.findings(raw["indexes"]):
                if self.detector._cooldown_ok(a["key"], now, cooldown=7 * 86400):
                    self._raise(a)
        if raw.get("deps"):
            self.db.set_kv("deps", raw["deps"])
        if "maintenance" in raw:
            self.db.set_kv("maintenance", raw["maintenance"])
            from . import maintenance as _m
            for a in _m.findings(raw["maintenance"], now):
                if self.detector._cooldown_ok(a["key"], now, cooldown=7 * 86400):
                    self._raise(a)
        for a in self.detector.evaluate_slow(now, res, io_rates, failures, deadlocks, io_wait_ms=self._recent_io_wait_ms(now)):
            self._raise(a)

    def _part_done(self, part: str, now: float, error: str | None = None) -> None:
        """Keeps the outcome of each slow part; the log gets a line only when the error of that part changes."""
        st = self.slow_parts.setdefault(part, {"ts": None, "ok_ts": None, "error": None})
        if error and error != st["error"]:
            self.event("slow_error", f"{part}: {error}", now)
        st["ts"], st["error"] = now, error
        if not error:
            st["ok_ts"] = now

    def _process_jobhist(self, now: float, raw: dict) -> None:
        cfg = self.cfg
        if raw.get("jobhist"):
            res = job_history.ingest(self.db, raw["jobhist"], now, cfg.poll_interval_sec, cfg.retention_days)
            if cfg.job_alerts and getattr(self, "_jobs_alert_ready", False):   # not on the first (backfill) copy
                self._job_alerts(now, {r["job"] for r in res["runs"]})
            self._jobs_alert_ready = True
        elif "jobhist" in raw:
            sync = self.db.get_kv("jobhist_sync") or {}
            self.db.set_kv("jobhist_sync", {**sync, "ts": now, "rows": 0, "runs": 0, "steps": 0,
                                            "last_instance": job_history.last_instance(self.db)})
        if not getattr(self, "_jobstats_backfilled", False) and "jobhist" in raw:
            self._jobstats_backfilled = True   # runs of the last days that ended before this version was installed
            job_history.backfill_stats(self.db, now, cfg.poll_interval_sec, cfg.retention_days)
        if "jobhist" in raw and self.db.get_kv("jobhist_resync") and "jobhist" not in (raw.get("errors") or {}):
            self.db.execute("DELETE FROM kv WHERE k='jobhist_resync'")
            chk = self.db.get_kv("jobhist_check")
            if chk and chk.get("server_rows") is not None:
                chk["local_rows"] = job_history.local_rows(self.db, 0, 1 << 60)
                self.db.set_kv("jobhist_check", {**chk, "resynced_ts": now})
        if raw.get("jobdefs_built"):
            self.db.set_kv("job_defs", raw["jobdefs_built"])
        elif raw.get("jobdefs"):
            self.db.set_kv("job_defs", job_history.build_definitions(raw["jobdefs"]["steps"], raw["jobdefs"]["schedules"], now))

    def _job_history_check(self, src, now: float, resync) -> None:
        """Compare our copy with msdb on the server. Missing rows (history from before the monitor ran, a window that grew,
        a copy interrupted midway) are re-read from the server: what the dashboard saw is never the source of truth."""
        cfg = self.cfg
        days = max(cfg.job_history_backfill_days, int((resync or {}).get("days") or 0))
        chk = src.jobhist_check(days)
        prev = self.db.get_kv("jobhist_check") or {}
        local = job_history.local_rows(self.db, chk["a"], chk["b"]) if chk["a"] is not None else 0
        missing = max(0, chk["n"] - local)
        # rows that can never be stored (unparsable dates) keep the counts apart: do not re-read for the same server count twice
        again = missing > 0 and (resync or chk["n"] != prev.get("reconciled_n"))
        info = {"ts": now, "window_days": days, "server_rows": chk["n"], "local_rows": local, "missing": missing,
                "reconciled_n": prev.get("reconciled_n"), "ok": missing == 0}
        if again and chk["a"] is not None:
            src.jobhist_last, src.jobhist_full, src.jobhist_days = int(chk["a"]) - 1, True, days
            info["reconciled_n"] = chk["n"]
            log.info("job history: %d rows missing locally, re-reading %d days from the server", missing, days)
        elif resync:
            src.jobhist_full, src.jobhist_days = True, days
            src.jobhist_last = int(chk["a"]) - 1 if chk["a"] is not None else 0
        self.db.set_kv("jobhist_check", info)

    def _job_alerts(self, now: float, jobs: set) -> None:
        """Alert when the latest runs of a job are clearly slower than its own earlier history (at most once a day per job)."""
        from . import job_analysis
        for job in jobs:
            d = job_analysis.recent_vs_history(self.db, job, now)
            if not d or d["pct"] < self.cfg.job_alert_pct / 100 or d["delta_s"] < 120:
                continue
            key = f"job_regression:{job}"
            if not self.detector._cooldown_ok(key, now, cooldown=86400):
                continue
            self._raise({"kind": "job_regression", "severity": "warning", "key": key,
                         "message": f"Il job {job} è più lento del {d['pct']:.0%}: ultime esecuzioni {job_analysis.fmt_s(d['recent_s'])} "
                                    f"contro {job_analysis.fmt_s(d['base_s'])} di solito",
                         "details": {"job": job, **d}})

    _prev_files: dict | None = None
    _prev_files_ts: float = 0.0

    def _file_rates(self, files: list[dict], now: float) -> list[dict]:
        """Per-file I/O deltas since the previous slow tick (data vs log file, drive, average write size)."""
        cur = {(f["db"], f["file_name"]): f for f in files if f.get("db")}
        out = []
        if self._prev_files is not None:
            for k, f in cur.items():
                p = self._prev_files.get(k)
                if not p:
                    continue
                dr, dw = f["reads"] - p["reads"], f["writes"] - p["writes"]
                if dr < 0 or dw < 0:
                    continue
                out.append({"db": f["db"], "file": f["file_name"], "ftype": f.get("ftype"), "drive": f.get("drive"),
                            "reads": dr, "writes": dw,
                            "avg_read_ms": (f["stall_r"] - p["stall_r"]) / dr if dr else 0.0,
                            "avg_write_ms": (f["stall_w"] - p["stall_w"]) / dw if dw else 0.0,
                            "avg_write_kb": ((f.get("bytes_w") or 0) - (p.get("bytes_w") or 0)) / dw / 1024 if dw else 0.0})
        self._prev_files = cur
        out.sort(key=lambda x: x["avg_write_ms"] if x["writes"] >= 100 else 0, reverse=True)
        return out[:20]

    def _recent_io_wait_ms(self, now: float, window: int = 300) -> dict:
        """Wait time accumulated by queries on I/O-related waits in the last minutes: the corroboration for I/O alerts."""
        rows = self.db.query("SELECT wait_type, SUM(delta_ms) ms FROM waits WHERE ts >= ? AND (wait_type='WRITELOG' OR wait_type LIKE 'PAGEIOLATCH%' "
                             "OR wait_type='IO_COMPLETION' OR wait_type='ASYNC_IO_COMPLETION') GROUP BY wait_type", (now - window,))
        return {r["wait_type"]: r["ms"] or 0 for r in rows}

    _io_totals: dict = {}
    _prev_io_ts: float = 0.0

    def _io_rates(self, io: list[dict], now: float = 0.0) -> list[dict]:
        cur = {r["db"]: r for r in io if r.get("db")}
        out = []
        tot = {"reads": 0, "writes": 0, "mb_r": 0.0, "mb_w": 0.0, "interval_s": 0.0}
        if self._prev_io is not None and now > self._prev_io_ts:
            tot["interval_s"] = now - self._prev_io_ts
        self._prev_io_ts = now
        if self._prev_io is not None:
            for db, r in cur.items():
                p = self._prev_io.get(db)
                if not p:
                    continue
                dr, dw = r["reads"] - p["reads"], r["writes"] - p["writes"]
                if dr < 0 or dw < 0:
                    continue
                tot["reads"] += dr
                tot["writes"] += dw
                tot["mb_r"] += max(0, (r.get("bytes_r") or 0) - (p.get("bytes_r") or 0)) / 1048576
                tot["mb_w"] += max(0, (r.get("bytes_w") or 0) - (p.get("bytes_w") or 0)) / 1048576
                out.append({"db": db, "reads": dr, "writes": dw,
                            "avg_read_ms": (r["stall_r"] - p["stall_r"]) / dr if dr else 0.0,
                            "avg_write_ms": (r["stall_w"] - p["stall_w"]) / dw if dw else 0.0})
        self._prev_io = cur
        self._io_totals = tot
        out.sort(key=lambda x: x["avg_write_ms"] * min(x["writes"], 1) + x["avg_read_ms"], reverse=True)
        return out[:15]

    def _process_jobs(self, now: float, rows: list[dict]) -> list[dict]:
        by_job: dict[str, list[int]] = {}
        fails: dict[str, int] = {}
        total: dict[str, int] = {}
        new_failures = []
        for r in rows:
            total[r["name"]] = total.get(r["name"], 0) + 1
            if r["run_status"] == 1:
                by_job.setdefault(r["name"], []).append(r["dur_s"])
            elif r["run_status"] == 0:
                fails[r["name"]] = fails.get(r["name"], 0) + 1
                rs = str(r["run_start"])
                known = self.db.query("SELECT 1 FROM job_failures WHERE job=? AND run_start=?", (r["name"], rs))
                if not known:
                    self.db.execute("INSERT OR IGNORE INTO job_failures VALUES(?,?,?,?)", (r["name"], rs, r["dur_s"], now))
                    if self._jobs_loaded:  # do not alert on history at first load
                        new_failures.append({"job": r["name"], "run_start": rs, "dur_s": r["dur_s"]})
        base = {}
        for job, durs in by_job.items():
            durs.sort()
            base[job] = {"job": job, "n": len(durs), "median_s": statistics.median(durs),
                         "p90_s": durs[min(len(durs) - 1, int(len(durs) * 0.9))], "max_s": durs[-1],
                         "fail_rate": fails.get(job, 0) / max(total[job], 1), "updated": now}
        for b in base.values():
            self.db.execute("INSERT OR REPLACE INTO job_baselines VALUES(?,?,?,?,?,?,?)",
                            (b["job"], b["n"], b["median_s"], b["p90_s"], b["max_s"], b["fail_rate"], b["updated"]))
        self.detector.baselines = base
        slots: dict[tuple, list[int]] = {}
        for r in rows:
            sl = slot_of(r["run_start"])
            if r["run_status"] == 1 and sl:
                slots.setdefault((r["name"], sl), []).append(r["dur_s"])
        self.detector.slot_baselines = {}
        for (job, sl), durs in slots.items():
            durs.sort()
            sb = {"n": len(durs), "median_s": statistics.median(durs), "p90_s": durs[min(len(durs) - 1, int(len(durs) * 0.9))]}
            self.detector.slot_baselines[(job, sl)] = sb
            self.db.execute("INSERT OR REPLACE INTO job_baselines_slot VALUES(?,?,?,?,?)", (job, sl, sb["n"], sb["median_s"], sb["p90_s"]))
        self._jobs_loaded = True
        return new_failures

    def _process_deadlocks(self, now: float, rows: list[dict]) -> list[dict]:
        new = []
        for r in rows:
            key = r["ts"] + ":" + hashlib.sha1(r["xml_text"].encode("utf-8", "ignore")).hexdigest()[:10]
            if self.db.query("SELECT 1 FROM deadlocks WHERE key=?", (key,)):
                continue
            summary = _deadlock_summary(r["xml_text"])
            self.db.execute("INSERT OR IGNORE INTO deadlocks VALUES(?,?,?,?,?)", (key, r["ts"], now, r["xml_text"], summary))
            if self._deadlocks_loaded:
                new.append({"key": key, "ts": r["ts"], "summary": summary})
        self._deadlocks_loaded = True
        return new

    def _wait_deltas(self, waits: list[dict]) -> list[dict]:
        cur = {w["wait_type"]: (w["wait_time_ms"], w["waiting_tasks_count"]) for w in waits
               if w["wait_type"] not in self.cfg.benign_waits}
        out = []
        if self._prev_waits is not None:
            for wt, (ms, n) in cur.items():
                pms, pn = self._prev_waits.get(wt, (ms, n))
                if ms > pms:
                    out.append({"wait_type": wt, "delta_ms": ms - pms, "delta_tasks": n - pn})
        self._prev_waits = cur
        out.sort(key=lambda w: w["delta_ms"], reverse=True)
        return out[:15]

    def _track_blocking(self, now: float, chains: list[dict]) -> dict[int, int]:
        record_ms = self.cfg.blocking_record_sec * 1000
        current = {c["head"]["session_id"]: c for c in chains if c["max_wait_ms"] >= record_ms}
        for head, c in current.items():
            snap = json.dumps(c, default=str)
            h = c["head"]
            if head not in self._open_events:
                eid = self.db.execute(
                    "INSERT INTO blocking_events(head_session,head_login,head_program,first_seen,last_seen,"
                    "max_wait_ms,max_blocked,first_chain,worst_chain,signature) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (head, h.get("login_name"), h.get("job_name") or h.get("program_name"), now, now,
                     c["max_wait_ms"], c["blocked_count"], snap, snap, chain_signature(c)))
                self._open_events[head] = eid
            else:
                eid = self._open_events[head]
                row = self.db.query("SELECT max_wait_ms, max_blocked FROM blocking_events WHERE id=?", (eid,))[0]
                worse = c["max_wait_ms"] > row["max_wait_ms"] or c["blocked_count"] > row["max_blocked"]
                self.db.execute(
                    "UPDATE blocking_events SET last_seen=?, max_wait_ms=?, max_blocked=?"
                    + (", worst_chain=?" if worse else "") + " WHERE id=?",
                    (now, max(row["max_wait_ms"], c["max_wait_ms"]), max(row["max_blocked"], c["blocked_count"]))
                    + ((snap,) if worse else ()) + (eid,))
        for head in [h for h in self._open_events if h not in current]:
            self.db.execute("UPDATE blocking_events SET resolved_at=? WHERE id=?", (now, self._open_events.pop(head)))
        return dict(self._open_events)


def _deadlock_summary(xml_text: str) -> str:
    try:
        root = ET.fromstring(xml_text)
        victim = [v.get("id") for v in root.iter("victimProcess")]
        procs = []
        for p in root.iter("process"):
            buf = (p.findtext("inputbuf") or "").strip().replace("\n", " ")[:80]
            procs.append(f"spid {p.get('spid')} ({p.get('loginname')}, {p.get('currentdbname') or p.get('currentdb')}): {buf}")
        res = [f"{o.tag}:{o.get('objectname') or o.get('indexname') or ''}" for o in root.iter()
               if o.tag in ("keylock", "objectlock", "pagelock", "ridlock")][:3]
        return f"victim={','.join(victim)}; " + " | ".join(procs) + ("; on " + ", ".join(res) if res else "")
    except Exception:  # noqa: BLE001
        return "unparsed deadlock report"
