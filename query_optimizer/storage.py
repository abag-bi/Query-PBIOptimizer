"""SQLite storage (WAL mode so the web app, collector and MCP server can share it)."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics(
  ts REAL PRIMARY KEY, cpu_sql REAL, cpu_idle REAL, batch_per_sec REAL, user_connections INTEGER,
  ple INTEGER, blocked_processes INTEGER, active_requests INTEGER, running_jobs INTEGER);
CREATE TABLE IF NOT EXISTS requests(
  ts REAL, session_id INTEGER, status TEXT, command TEXT, cpu_time INTEGER, elapsed_ms INTEGER,
  logical_reads INTEGER, writes INTEGER, blocking_session_id INTEGER, wait_type TEXT, wait_time INTEGER,
  db TEXT, login_name TEXT, host_name TEXT, program_name TEXT, job_name TEXT, obj TEXT, stmt TEXT);
CREATE INDEX IF NOT EXISTS ix_requests_ts ON requests(ts);
CREATE TABLE IF NOT EXISTS waits(ts REAL, wait_type TEXT, delta_ms REAL, delta_tasks INTEGER);
CREATE INDEX IF NOT EXISTS ix_waits_ts ON waits(ts);
CREATE TABLE IF NOT EXISTS blocking_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, head_session INTEGER, head_login TEXT, head_program TEXT,
  first_seen REAL, last_seen REAL, resolved_at REAL, max_wait_ms INTEGER, max_blocked INTEGER,
  first_chain TEXT, worst_chain TEXT);
CREATE INDEX IF NOT EXISTS ix_blocking_open ON blocking_events(resolved_at);
CREATE TABLE IF NOT EXISTS anomalies(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, severity TEXT, key TEXT, message TEXT,
  details TEXT, acknowledged INTEGER DEFAULT 0, blocking_event_id INTEGER);
CREATE INDEX IF NOT EXISTS ix_anomalies_ts ON anomalies(ts);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS job_baselines(
  job TEXT PRIMARY KEY, n INTEGER, median_s REAL, p90_s REAL, max_s REAL, fail_rate REAL, updated REAL);
CREATE TABLE IF NOT EXISTS job_baselines_slot(job TEXT, slot TEXT, n INTEGER, median_s REAL, p90_s REAL, PRIMARY KEY(job, slot));
CREATE TABLE IF NOT EXISTS annotations(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, text TEXT, kind TEXT, author TEXT);
CREATE INDEX IF NOT EXISTS ix_annotations_ts ON annotations(ts);
CREATE TABLE IF NOT EXISTS job_failures(job TEXT, run_start TEXT, dur_s INTEGER, seen_ts REAL, PRIMARY KEY(job, run_start));
CREATE TABLE IF NOT EXISTS deadlocks(key TEXT PRIMARY KEY, ts TEXT, seen_ts REAL, xml TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS resources(ts REAL PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS qstats(ts REAL, h TEXT, so INTEGER, execs INTEGER, worker INTEGER, reads INTEGER,
  elapsed INTEGER, db TEXT, obj TEXT, stmt TEXT);
CREATE INDEX IF NOT EXISTS ix_qstats_ts ON qstats(ts);
CREATE TABLE IF NOT EXISTS procstats(ts REAL, db TEXT, obj TEXT, execs INTEGER, elapsed INTEGER, worker INTEGER, reads INTEGER);
CREATE INDEX IF NOT EXISTS ix_procstats_obj ON procstats(db, obj, ts);
CREATE INDEX IF NOT EXISTS ix_procstats_ts ON procstats(ts);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor TEXT, action TEXT,
  session_id INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS push_subscriptions(endpoint TEXT PRIMARY KEY, p256dh TEXT, auth TEXT, ua TEXT, created REAL);
CREATE TABLE IF NOT EXISTS mobile_events(device_id TEXT, key TEXT, device_name TEXT, ts REAL, severity TEXT, kind TEXT, title TEXT, what TEXT, ref_id INTEGER, received REAL, author TEXT, annotation_id INTEGER, PRIMARY KEY(device_id, key));
CREATE TABLE IF NOT EXISTS health_snooze(key TEXT PRIMARY KEY, until REAL, marker REAL, label TEXT);
CREATE TABLE IF NOT EXISTS push_prefs(endpoint TEXT PRIMARY KEY, device TEXT, min_severity TEXT, kinds TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS silences(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, match TEXT, until REAL, created REAL, note TEXT);
CREATE TABLE IF NOT EXISTS job_runs(
  instance_id INTEGER PRIMARY KEY, job TEXT, run_start REAL, run_end REAL, dur_s INTEGER, status INTEGER,
  retries INTEGER, message TEXT, invoked_by TEXT, last_step INTEGER, stats TEXT);
CREATE INDEX IF NOT EXISTS ix_job_runs_job ON job_runs(job, run_start);
CREATE INDEX IF NOT EXISTS ix_job_runs_start ON job_runs(run_start);
CREATE TABLE IF NOT EXISTS job_steps(
  instance_id INTEGER PRIMARY KEY, job TEXT, run_id INTEGER, step_id INTEGER, step_name TEXT, run_start REAL,
  dur_s INTEGER, status INTEGER, retries INTEGER, message TEXT);
CREATE INDEX IF NOT EXISTS ix_job_steps_job ON job_steps(job, run_start);
CREATE INDEX IF NOT EXISTS ix_job_steps_run ON job_steps(run_id);
CREATE TABLE IF NOT EXISTS metric_baselines(
  metric TEXT, dow INTEGER, hour INTEGER, n INTEGER, median REAL, mad REAL, p95 REAL, updated REAL, PRIMARY KEY(metric, dow, hour));
CREATE TABLE IF NOT EXISTS job_baselines_dyn(
  job TEXT, dow INTEGER, hour INTEGER, n INTEGER, median_s REAL, p90_s REAL, updated REAL, PRIMARY KEY(job, dow, hour));
CREATE TABLE IF NOT EXISTS incidents(
  id INTEGER PRIMARY KEY AUTOINCREMENT, first_ts REAL, last_ts REAL, status TEXT DEFAULT 'open', severity TEXT,
  title TEXT, root_cause TEXT, root_anomaly_id INTEGER, chain TEXT, kinds TEXT, entities TEXT, fingerprint TEXT,
  n_events INTEGER DEFAULT 0, outcome TEXT, cause_note TEXT, action_note TEXT, resolved_by TEXT, resolved_ts REAL);
CREATE INDEX IF NOT EXISTS ix_incidents_ts ON incidents(last_ts);
CREATE INDEX IF NOT EXISTS ix_incidents_fp ON incidents(fingerprint);
CREATE TABLE IF NOT EXISTS action_requests(token TEXT PRIMARY KEY, kind TEXT, params TEXT, preview TEXT, reason TEXT,
  incident_id INTEGER, created REAL, expires REAL, used INTEGER DEFAULT 0, result TEXT);
CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY COLLATE NOCASE, pw_hash TEXT, role TEXT, source TEXT, created REAL, last_login REAL, disabled INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS kill_requests(token TEXT PRIMARY KEY, session_id INTEGER, login_time TEXT,
  created REAL, expires REAL, used INTEGER DEFAULT 0, preview TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS collector_events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_collector_events_ts ON collector_events(ts);
"""

# v9.9: statements that may run on a read-only connection; anything else stays on the writer
_READ = re.compile(r"\s*(SELECT|WITH)\b", re.I)
MAX_IDLE_READERS = 4    # connections kept for reuse: extra ones (more readers at the same moment) are closed after use

# columns added after the first release (applied with ALTER TABLE on existing databases)
MIGRATIONS = {
    "metrics": [("memory_gb", "REAL"), ("target_gb", "REAL"), ("grants_pending", "INTEGER")],
    "blocking_events": [("signature", "TEXT"), ("analysis", "TEXT"), ("root_cause", "TEXT"),
                        ("resolution", "TEXT"), ("analyzed_at", "REAL"), ("analysis_source", "TEXT")],
    "incidents": [("triage", "TEXT"), ("assignee", "TEXT"), ("triage_note", "TEXT"), ("ticket", "TEXT"),
                  ("case_key", "TEXT"), ("case_value", "REAL")],   # v9.5: di quale avviso si trattava (noise.py)
    "annotations": [("target_kind", "TEXT"), ("target", "TEXT"), ("check_days", "INTEGER"), ("result", "TEXT"), ("result_seen", "INTEGER")],   # v9.5: fixes.py
    "anomalies": [("analysis", "TEXT"), ("analyzed_at", "REAL"), ("analysis_source", "TEXT"), ("incident_id", "INTEGER")],
}


class Storage:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self._readers: list[sqlite3.Connection] = []      # idle read-only connections
        self._readers_lock = threading.Lock()
        self._closed = False
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, typ in cols:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_blocking_sig ON blocking_events(signature)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_anomalies_inc ON anomalies(incident_id)")
        self.conn.commit()

    # ---- generic helpers
    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        """SELECTs run on their own read-only connection, without the writer lock: with WAL a long dashboard read
        never delays the collector. Everything committed before the call is visible."""
        if self.path != ":memory:" and not self._closed and _READ.match(sql):
            conn = self._borrow()
            try:
                rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            except sqlite3.OperationalError as e:
                conn.close()
                if "readonly" not in str(e):      # WITH ... DELETE/UPDATE: goes to the writer below
                    raise
            except BaseException:
                conn.close()
                raise
            else:
                self._give_back(conn)
                return rows
        with self._lock:
            cur = self.conn.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def _borrow(self) -> sqlite3.Connection:
        with self._readers_lock:
            if self._readers:
                return self._readers.pop()
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn

    def _give_back(self, conn: sqlite3.Connection) -> None:
        with self._readers_lock:
            if not self._closed and len(self._readers) < MAX_IDLE_READERS:
                self._readers.append(conn)
                return
        conn.close()

    def close(self) -> None:
        """Close every connection (on Windows an open file cannot be deleted)."""
        with self._readers_lock:
            self._closed = True
            idle, self._readers = self._readers, []
        for c in idle:
            c.close()
        with self._lock:
            self.conn.close()

    def execute(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur.lastrowid

    # ---- writers
    def save_sample(self, ts: float, metrics: dict, requests: list[dict], waits: list[dict]) -> None:
        with self._lock:
            c = self.conn
            c.execute(
                "INSERT OR REPLACE INTO metrics(ts,cpu_sql,cpu_idle,batch_per_sec,user_connections,ple,blocked_processes,"
                "active_requests,running_jobs,memory_gb,target_gb,grants_pending) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, metrics.get("cpu_sql"), metrics.get("cpu_idle"), metrics.get("batch_per_sec"),
                 metrics.get("user_connections"), metrics.get("ple"), metrics.get("blocked_processes"),
                 metrics.get("active_requests"), metrics.get("running_jobs"), metrics.get("memory_gb"),
                 metrics.get("target_gb"), metrics.get("grants_pending")))
            c.executemany(
                "INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(ts, r["session_id"], r.get("status"), r.get("command"), r.get("cpu_time"),
                  r.get("total_elapsed_time"), r.get("logical_reads"), r.get("writes"),
                  r.get("blocking_session_id"), r.get("wait_type"), r.get("wait_time"), r.get("db"),
                  r.get("login_name"), r.get("host_name"), r.get("program_name"), r.get("job_name"),
                  r.get("obj"), r.get("stmt")) for r in requests])
            c.executemany("INSERT INTO waits VALUES(?,?,?,?)",
                          [(ts, w["wait_type"], w["delta_ms"], w["delta_tasks"]) for w in waits])
            c.commit()

    def add_anomaly(self, kind: str, severity: str, key: str, message: str, details: dict,
                    blocking_event_id: int | None = None) -> int:
        return self.execute(
            "INSERT INTO anomalies(ts,kind,severity,key,message,details,blocking_event_id) VALUES(?,?,?,?,?,?,?)",
            (time.time(), kind, severity, key, message, json.dumps(details, default=str), blocking_event_id))

    # ---- silenced alerts
    def add_silence(self, kind: str, match: str, hours: float, note: str = "") -> int:
        now = time.time()
        return self.execute("INSERT INTO silences(kind,match,until,created,note) VALUES(?,?,?,?,?)",
                            (kind, match or "", now + hours * 3600, now, note))

    def active_silences(self) -> list[dict]:
        return self.query("SELECT * FROM silences WHERE until > ? ORDER BY until", (time.time(),))

    def silence_now(self, kind: str, match: str, hours: float, note: str = "") -> tuple[int, int]:
        """Create a silence AND acknowledge what it already covers: an alert raised before the silence must not keep
        counting as unread / keep the badges lit. Returns (silence id, alerts acknowledged)."""
        sid = self.add_silence(kind, match, hours, note)
        m = (match or "").lower()
        n = 0
        for r in self.query("SELECT id, message, details FROM anomalies WHERE acknowledged=0 AND kind=?", (kind,)):
            if not m or m in ((r["message"] or "") + " " + (r["details"] or "")).lower():
                self.execute("UPDATE anomalies SET acknowledged=1 WHERE id=?", (r["id"],))
                n += 1
        return sid, n

    # ---- "stato in breve": hide an item for a while (it comes back if something new happens: marker)
    def snooze_health(self, key: str, hours: float, marker: float = 0, label: str = "") -> None:
        self.execute("INSERT OR REPLACE INTO health_snooze VALUES(?,?,?,?)", (key, time.time() + hours * 3600, marker or 0, label[:120]))

    def health_snoozes(self) -> dict:
        now = time.time()
        return {r["key"]: r for r in self.query("SELECT * FROM health_snooze WHERE until > ?", (now,))}

    def is_silenced(self, kind: str, message: str, details: dict) -> bool:
        blob = (message or "") + " " + json.dumps(details or {}, default=str)
        return any(s["kind"] == kind and (not s["match"] or s["match"].lower() in blob.lower())
                   for s in self.active_silences())

    def purge(self, retention_days: int, job_days: int = 0) -> None:
        cutoff = time.time() - retention_days * 86400
        with self._lock:
            for t in ("metrics", "requests", "waits", "resources", "qstats"):
                self.conn.execute(f"DELETE FROM {t} WHERE ts < ?", (cutoff,))
            self.conn.execute("DELETE FROM anomalies WHERE ts < ?", (cutoff,))
            self.conn.execute("DELETE FROM collector_events WHERE ts < ?", (cutoff,))
            self.conn.execute("DELETE FROM action_requests WHERE created < ?", (time.time() - 7 * 86400,))
            self.conn.execute("DELETE FROM blocking_events WHERE COALESCE(resolved_at,last_seen) < ?", (cutoff,))
            self.conn.execute("DELETE FROM procstats WHERE ts < ?", (time.time() - max(45, retention_days) * 86400,))   # v9.5: serve il «prima» delle correzioni
            if job_days:  # job history is tiny (one row per run/step) and is kept much longer than the samples
                jcut = time.time() - max(job_days, retention_days) * 86400
                self.conn.execute("DELETE FROM job_runs WHERE run_start < ?", (jcut,))
                self.conn.execute("DELETE FROM job_steps WHERE run_start < ?", (jcut,))
            self.conn.commit()

    def audit(self, actor: str, action: str, session_id: int | None, detail: dict | str) -> int:
        try:   # who is logged in to the dashboard (set per request by the auth middleware) is the actor of what they do
            from .users import CURRENT
            actor = CURRENT.get() or actor
        except Exception:  # noqa: BLE001
            pass
        return self.execute("INSERT INTO audit(ts,actor,action,session_id,detail) VALUES(?,?,?,?,?)",
                            (time.time(), actor, action, session_id, detail if isinstance(detail, str) else json.dumps(detail, default=str)))

    # ---- key/value (live snapshot shared with the MCP process)
    def set_kv(self, k: str, v) -> None:
        self.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v, default=str)))

    def get_kv(self, k: str, default=None):
        rows = self.query("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(rows[0]["v"]) if rows else default
