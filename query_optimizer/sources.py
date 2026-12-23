"""Data sources: real SQL Server (pyodbc, Windows auth) and a simulated one for demo/tests."""
from __future__ import annotations

import math
import random
import re
import time
from datetime import datetime, timedelta

from . import sql_queries as Q
from .config import Config


def _rows(cursor) -> list[dict]:
    if cursor.description is None:
        return []
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, r)) for r in cursor.fetchall()]


def _all_resultsets(cursor) -> list[list[dict]]:
    sets = []
    while True:
        if cursor.description is not None:
            sets.append(_rows(cursor))
        if not cursor.nextset():
            break
    return sets


class SqlServerSource:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._conn = None
        self._job_names: dict[str, str] = {}
        self._job_names_at = 0.0
        self.query_timeout = cfg.query_timeout_sec

    def connect(self):
        import pyodbc  # imported lazily so demo/tests work without ODBC installed
        last = None
        for attempt in range(3):
            conn = None
            try:
                conn = pyodbc.connect(self.cfg.connection_string, autocommit=True,
                                      timeout=self.cfg.connect_timeout_sec)
                # v9.8.1: without this a query on a dead connection could wait forever
                conn.timeout = self.query_timeout
                cur = conn.cursor()
                # never be the victim/cause of contention on the monitored server
                for stmt in ("SET DEADLOCK_PRIORITY LOW", "SET LOCK_TIMEOUT 3000",
                             "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED"):
                    cur.execute(stmt)
                return conn
            except Exception as e:
                last = e
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                time.sleep(1.5)
        raise last

    def clone(self) -> "SqlServerSource":
        """Independent connection for the slow collector thread."""
        c = self.fresh()
        c.query_timeout = self.cfg.slow_query_timeout_sec
        return c

    def fresh(self) -> "SqlServerSource":
        """Same settings, new connection: replaces a source whose query never came back (the old one is left alone,
        a pyodbc connection must not be closed from another thread)."""
        c = SqlServerSource(self.cfg)
        c.query_timeout = self.query_timeout
        c._job_names, c._job_names_at = dict(self._job_names), self._job_names_at
        return c

    @property
    def conn(self):
        if self._conn is None:
            self._conn = self.connect()
        return self._conn

    def reset(self):
        try:
            if self._conn is not None:
                self._conn.close()
        finally:
            self._conn = None

    def _run(self, sql: str) -> list[list[dict]]:
        cur = self.conn.cursor()
        cur.execute(sql)
        return _all_resultsets(cur)

    def run_one(self, sql: str) -> list[dict]:
        sets = self._run(sql)
        return sets[0] if sets else []

    def _refresh_job_names(self):
        if time.time() - self._job_names_at > 600:
            self._job_names = {r["job_hex"].upper(): r["name"] for r in self.run_one(Q.JOB_NAMES_SQL)}
            self._job_names_at = time.time()

    def fetch(self) -> dict:
        self._refresh_job_names()
        requests = self.run_one(Q.REQUESTS_SQL)
        for r in requests:
            r["job_name"] = _job_from_program(r.get("program_name"), self._job_names)
            r["stmt"] = (r.get("stmt") or "")[: self.cfg.max_stmt_chars]
            r["start_time"] = str(r.get("start_time"))
        idle = []
        if any((r.get("blocking_session_id") or 0) > 0 for r in requests):
            idle = self.run_one(Q.BLOCKERS_SQL.format(max_chars=self.cfg.max_stmt_chars))
            for b in idle:
                b["job_name"] = _job_from_program(b.get("program_name"), self._job_names)
        counters = {r["counter_name"]: r["cntr_value"] for r in self.run_one(Q.COUNTERS_SQL)}
        cpu = self.run_one(Q.CPU_SQL)
        waits = self.run_one(Q.WAITS_SQL)
        jobs = self.run_one(Q.JOBS_SQL)
        return {"requests": requests, "idle_blockers": idle, "counters": counters,
                "cpu": cpu[0] if cpu else {}, "waits": waits, "jobs": jobs}

    def jobhist_check(self, days: int) -> dict:
        """What the SERVER holds in msdb for the window (row count and instance_id range), to compare with our copy."""
        r = self.run_one(Q.JOB_HISTORY_COUNT_SQL.format(days=int(days)))
        return {"n": int(r[0]["n"] or 0), "a": r[0]["a"], "b": r[0]["b"]} if r else {"n": 0, "a": None, "b": None}

    def _deadlocks_if_new(self, safe) -> list:
        """Leggere il ring buffer di system_health costa molto (CAST a xml + shred di tutto il buffer: minuti e milioni di
        letture). Lo si fa solo se il contatore cumulativo 'Number of Deadlocks' è cambiato dall'ultima volta."""
        cnt = safe("deadlock_counter", Q.DEADLOCK_COUNT_SQL, key="deadlocks")
        cur = int(cnt[0]["n"] or 0) if cnt else None
        last = getattr(self, "_deadlock_count", None)
        if cur is not None and last is not None and cur == last:
            return []
        rows = safe("deadlocks", Q.DEADLOCKS_SQL)
        if cur is not None:
            self._deadlock_count = cur
        return rows

    def fetch_slow(self, parts: set[str]) -> dict:
        """Low-frequency collectors. Every sub-query is isolated so one missing permission does not hide the rest."""
        out: dict = {"errors": {}}

        def safe(name, sql, key=None):
            try:
                return self.run_one(sql)
            except Exception as e:  # noqa: BLE001
                out["errors"][key or name] = f"{type(e).__name__}: {str(e)[:200]}"
                if str(e.args[0] if e.args else "").startswith(("08", "HYT")):   # lost or stuck connection: reopen it
                    self.reset()
                return []

        if "resources" in parts:
            vs = safe("version_store", Q.VERSION_STORE_SQL)
            out["resources"] = {
                "tempdb": safe("tempdb", Q.TEMPDB_SQL),
                "version_store_mb": (vs[0]["version_store_mb"] or 0) if vs else 0,
                "log_pct": safe("log_pct", Q.LOG_PCT_SQL),
                "log_reuse": safe("log_reuse", Q.LOG_REUSE_SQL),
                "open_tx": safe("open_tx", Q.OPEN_TX_SQL),
                "mem_grants": safe("mem_grants", Q.MEM_GRANTS_SQL),
                "io": safe("io", Q.IO_SQL),
                "io_files": safe("io_files", Q.IO_FILE_SQL),
            }
        if "jobs" in parts:
            self._refresh_job_names()
            out["jobs_history"] = safe("jobs", Q.JOB_HISTORY_STATS_SQL.format(days=int(self.cfg.job_history_days)))
        if "deadlocks" in parts:
            out["deadlocks"] = self._deadlocks_if_new(safe)
        if "qstats" in parts:
            out["qstats"] = safe("qstats", Q.QSTATS_SQL)
        if "jobhist" in parts:
            # incremental copy of msdb history; the first time it pages through the backfill window in batches
            last, rows, batch = int(getattr(self, "jobhist_last", 0) or 0), [], 20000
            days = int(getattr(self, "jobhist_days", 0) or self.cfg.job_history_backfill_days)
            for _ in range(80 if getattr(self, "jobhist_full", False) else 6):   # a full re-read walks the whole window
                try:
                    chunk = self.run_one(Q.JOB_HISTORY_INCR_SQL.format(n=batch, last=last, days=days))
                except Exception as e:  # noqa: BLE001
                    out["errors"]["jobhist"] = f"{type(e).__name__}: {str(e)[:200]}"
                    break
                rows += chunk
                if len(chunk) < batch:
                    break
                last = max(r["instance_id"] for r in chunk)
            out["jobhist"] = rows
        if "ssis" in parts:
            from . import ssis
            try:
                out["ssis"] = ssis.collect(self, 30)
            except Exception as e:  # noqa: BLE001
                out["errors"]["ssis"] = f"{type(e).__name__}: {str(e)[:200]}"
        if "procstats" in parts:
            out["procstats"] = safe("procstats", Q.PROCSTATS_SQL)
        if "offline_qs" in parts:      # v9.5: query lente mentre il monitor era spento
            from . import querystore
            conn = None
            try:
                conn = self.connect()
                out["offline_qs"] = querystore.window(conn, self._kv_maintenance_dbs(), *self.offline_window)
            except Exception as e:  # noqa: BLE001
                out["errors"]["offline_qs"] = f"{type(e).__name__}: {str(e)[:200]}"
            finally:
                try:
                    conn and conn.close()
                except Exception:  # noqa: BLE001
                    pass
        if "querystore" in parts:
            from . import querystore
            conn = None
            try:
                conn = self.connect()
                dbs = (self._kv_maintenance_dbs() if callable(getattr(self, "_kv_maintenance_dbs", None)) else [])
                out["querystore"] = querystore.collect(conn, dbs)
            except Exception as e:  # noqa: BLE001
                out["errors"]["querystore"] = f"{type(e).__name__}: {str(e)[:200]}"
            finally:
                try:
                    conn and conn.close()
                except Exception:  # noqa: BLE001
                    pass
        if "indexes" in parts:
            from . import plans
            conn = None
            try:
                conn = self.connect()
                dbs = [d["db"] for d in (self._kv_maintenance_dbs() if callable(getattr(self, "_kv_maintenance_dbs", None)) else [])
                       if not self.cfg.maintenance_databases or d["db"] in self.cfg.maintenance_databases]
                out["indexes"] = plans.collect(conn, dbs)
            except Exception as e:  # noqa: BLE001
                out["errors"]["indexes"] = f"{type(e).__name__}: {str(e)[:200]}"
            finally:
                try:
                    conn and conn.close()
                except Exception:  # noqa: BLE001
                    pass
        if "deps" in parts:
            from . import deps
            conn = None
            try:
                conn = self.connect()
                out["deps"] = deps.collect(conn, only=self.cfg.maintenance_databases or None)
            except Exception as e:  # noqa: BLE001
                out["errors"]["deps"] = f"{type(e).__name__}: {str(e)[:200]}"
            finally:
                try:
                    conn and conn.close()
                except Exception:  # noqa: BLE001
                    pass
        if "jobdefs" in parts:
            try:
                sets = self._run(Q.JOB_DEFINITIONS_SQL)
                out["jobdefs"] = {"steps": sets[0] if sets else [], "schedules": sets[1] if len(sets) > 1 else []}
            except Exception as e:  # noqa: BLE001
                out["errors"]["jobdefs"] = f"{type(e).__name__}: {str(e)[:200]}"
        if "maintenance" in parts:
            from . import maintenance
            conn = None
            try:
                conn = self.connect()  # dedicated connection: the checks issue USE [db]
                out["maintenance"] = maintenance.collect(conn, only=self.cfg.maintenance_databases or None)
            except Exception as e:  # noqa: BLE001
                out["errors"]["maintenance"] = f"{type(e).__name__}: {str(e)[:200]}"
            finally:
                try:
                    conn and conn.close()
                except Exception:  # noqa: BLE001
                    pass
        return out


_JOB_RE = re.compile(r"Job (0x[0-9A-Fa-f]+)")


def _job_from_program(program: str | None, names: dict[str, str]) -> str | None:
    if not program:
        return None
    m = _JOB_RE.search(program)
    if not m:
        return None
    return names.get(m.group(1).upper(), m.group(1))


class DemoSource:
    """Generates plausible activity, with a blocking episode every 5 minutes."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.t0 = time.time()
        self._batch = 0
        self._wait_cum = {"CXPACKET": 0, "CXCONSUMER": 0, "PAGEIOLATCH_SH": 0, "LCK_M_SCH_M": 0, "ASYNC_NETWORK_IO": 0}
        random.seed(7)

    def fetch(self) -> dict:
        t = time.time() - self.t0
        phase = t % 300
        blocking = 60 < phase < 240
        spike = 120 < phase < 135
        cpu = min(98, 22 + 8 * math.sin(t / 20) + random.uniform(-3, 3) + (55 if spike else 0))
        self._batch += int(600 * 5 * (1 + 0.2 * math.sin(t / 15)) + random.randint(-300, 300))
        now = datetime.now()
        base = {"login_name": "ECRMITALIA\\xlcubedpool", "host_name": "AMLSQLBI", "wait_resource": None,
                "dop": 1, "granted_memory_kb": 0, "percent_complete": 0, "reads": 0, "writes": 0,
                "blocking_session_id": 0, "wait_type": None, "wait_time": 0, "request_id": 0}
        requests = [
            {**base, "session_id": 51, "status": "suspended", "command": "SELECT", "cpu_time": 3016739,
             "total_elapsed_time": int(t * 1000 + 480000), "logical_reads": 120_000_000, "wait_type": "CXPACKET",
             "wait_time": 4000, "db": "Amilon_Analisi", "login_name": "ECRMITALIA\\usercube",
             "program_name": "Mashup Engine", "obj": "Generate_ReportMagazzino", "job_name": None,
             "stmt": "SELECT ... FROM [Amilon_Cluster].[dbo].[CodeStock] cs LEFT JOIN ...",
             "start_time": str(datetime.fromtimestamp(self.t0 - 480))},
            {**base, "session_id": 88, "status": "running", "command": "SELECT INTO", "cpu_time": 5099672,
             "total_elapsed_time": int(t * 1000 + 3_700_000), "logical_reads": 94_892_875, "writes": 424206,
             "db": "Amilon_Analisi", "program_name": "SQLAgent - TSQL JobStep (Job 0x521D... : Step 1)",
             "job_name": "GeneraCheckCliente", "obj": "GeneraCheckCliente",
             "stmt": "SELECT base.ID_Voucher ... INTO dbo.FactCheckCliente FROM (...) base",
             "start_time": str(datetime.fromtimestamp(self.t0 - 3700))},
        ]
        idle = []
        if blocking:
            wait = int((phase - 60) * 1000)
            requests.append({**base, "session_id": 191, "status": "suspended", "command": "DROP INDEX",
                             "cpu_time": 10_000_000, "total_elapsed_time": wait + 2_000_000,
                             "logical_reads": 921_727_398, "blocking_session_id": 88, "wait_type": "LCK_M_SCH_M",
                             "wait_time": wait, "db": "Amilon_Analisi", "job_name": "AnalisiFasceESconti",
                             "program_name": "SQLAgent - TSQL JobStep (Job 0xC8B2... : Step 1)",
                             "obj": "Analisi_FasceEsconti",
                             "stmt": "DROP INDEX IX_FACTVoucher_TEMP_Complete ON [Amilon_DW_v4_0].[dbo].[FACTVoucher]",
                             "wait_resource": "OBJECT: 12:1234567:0", "start_time": str(datetime.fromtimestamp(self.t0 + 60))})
            requests.append({**base, "session_id": 203, "status": "suspended", "command": "SELECT",
                             "cpu_time": 100, "total_elapsed_time": wait, "blocking_session_id": 191,
                             "wait_type": "LCK_M_SCH_S", "wait_time": max(0, wait - 3000), "db": "Amilon_DW_v4_0",
                             "login_name": "ECRMITALIA\\powerbi", "program_name": "Microsoft SQL Server Analysis Services",
                             "obj": None, "job_name": None, "stmt": "SELECT * FROM dbo.FACTVoucher WHERE ...",
                             "start_time": str(datetime.fromtimestamp(self.t0 + 62))})
        for k, inc in (("CXPACKET", 3_000), ("CXCONSUMER", 2_500), ("PAGEIOLATCH_SH", 800 + (4000 if spike else 0)),
                       ("LCK_M_SCH_M", 4_500 if blocking else 0), ("ASYNC_NETWORK_IO", 300)):
            self._wait_cum[k] += inc + random.randint(0, 400)
        waits = [{"wait_type": k, "wait_time_ms": v, "signal_wait_time_ms": v // 10, "waiting_tasks_count": v // 7}
                 for k, v in self._wait_cum.items()]
        return {
            "requests": requests, "idle_blockers": idle,
            "counters": {"Batch Requests/sec": self._batch, "User Connections": 23 + random.randint(-2, 2),
                         "Processes blocked": 2 if blocking else 0,
                         "Page life expectancy": 4200 - (3600 if spike else 0) + random.randint(-50, 50),
                         "Total Server Memory (KB)": (118 - (0 if not spike else 6) + random.random()) * 1048576,
                         "Target Server Memory (KB)": 120 * 1048576,
                         "Memory Grants Pending": 2 if spike else 0},
            "cpu": {"idle": int(100 - cpu - 5), "sql_cpu": int(cpu)},
            "waits": waits,
            "jobs": [{"name": "GeneraCheckCliente", "start_time": str(now - timedelta(seconds=3700))},
                     {"name": "Amilon_DW_MKT", "start_time": str(now - timedelta(hours=3))}],
        }

    def fetch_slow(self, parts: set[str]) -> dict:
        t = time.time() - self.t0
        out: dict = {"errors": {}}
        if "resources" in parts:
            bad = (t % 600) > 300  # second half of each 10 min cycle: degraded write latency
            self._io_r = getattr(self, "_io_r", 1_000_000) + 60_000
            self._io_w = getattr(self, "_io_w", 500_000) + 40_000
            self._stall_w = getattr(self, "_stall_w", 0) + 40_000 * (180 if bad else 8)
            self._stall_r = getattr(self, "_stall_r", 0) + 60_000 * 9 // 10
            out["resources"] = {
                "tempdb": [{"session_id": 243, "tempdb_mb": 2494}, {"session_id": 56, "tempdb_mb": 2}],
                "version_store_mb": 0,
                "log_pct": [{"db": "Amilon_DW_v4_0_History", "pct_log_used": 91}, {"db": "Amilon_DW_MKT", "pct_log_used": 74}],
                "log_reuse": [{"db": "Amilon_MS", "wait": "ACTIVE_TRANSACTION"}],
                "open_tx": [{"session_id": 243, "login_name": "ECRMITALIA\\alessandro.bagnari", "program_name": "SSMS",
                             "status": "sleeping", "db": "Amilon_Analisi", "begin_time": "2026-11-26T10:00:00", "age_s": 2400}],
                "mem_grants": [],
                "io": [{"db": "tempdb", "reads": self._io_r, "stall_r": self._stall_r, "writes": self._io_w, "stall_w": self._stall_w,
                        "bytes_r": self._io_r * 8192, "bytes_w": self._io_w * 8192},
                       {"db": "Amilon_DW_v4_0", "reads": self._io_r // 2, "stall_r": self._stall_r // 4,
                        "writes": self._io_w // 3, "stall_w": self._stall_w // 10,
                        "bytes_r": self._io_r // 2 * 65536, "bytes_w": self._io_w // 3 * 8192}],
                "io_files": [
                    {"db": "tempdb", "file_name": "templog", "ftype": "LOG", "drive": "L:\\", "reads": 10, "stall_r": 5,
                     "writes": self._io_w // 2, "stall_w": self._stall_w // 4, "bytes_r": 81920, "bytes_w": self._io_w // 2 * 4096},
                    {"db": "tempdb", "file_name": "tempdev", "ftype": "ROWS", "drive": "T:\\", "reads": self._io_r, "stall_r": self._stall_r,
                     "writes": self._io_w // 2, "stall_w": self._stall_w * 3 // 4, "bytes_r": self._io_r * 8192, "bytes_w": self._io_w // 2 * 262144},
                    {"db": "Amilon_DW_v4_0", "file_name": "Amilon_DW_v4_0", "ftype": "ROWS", "drive": "D:\\", "reads": self._io_r // 2,
                     "stall_r": self._stall_r // 4, "writes": self._io_w // 3, "stall_w": self._stall_w // 10,
                     "bytes_r": self._io_r // 2 * 65536, "bytes_w": self._io_w // 3 * 8192}],
            }
        if "jobs" in parts:
            hist = []
            for i in range(30):
                hist.append({"name": "GeneraCheckCliente", "run_status": 1, "run_start": f"2026-10-{i % 28 + 1:02d} 09:00:00",
                             "dur_s": 3000 + (i % 5) * 100})
                hist.append({"name": "Amilon_DW_MKT", "run_status": 1 if i != 7 else 0, "run_start": f"2026-10-{i % 28 + 1:02d} 07:00:00",
                             "dur_s": 9000 + (i % 4) * 300})
            out["jobs_history"] = hist
        if "maintenance" in parts:
            from . import maintenance
            out["maintenance"] = maintenance.demo()
        if "indexes" in parts:
            from . import plans
            out["indexes"] = plans.demo()
        if "deps" in parts:
            from . import deps
            out["deps"] = deps.demo_links()
        if "ssis" in parts:
            from . import ssis
            out["ssis"] = ssis.demo()
        if "querystore" in parts:
            from . import querystore
            out["querystore"] = querystore.demo()
        if "procstats" in parts:       # contatori cumulativi che crescono come sul server vero
            hours = (time.time() - 1_760_000_000) / 3600
            out["procstats"] = [{"db": "Amilon_DW_v4_0", "obj": o, "execs": int(hours * n), "elapsed": int(hours * n) * int(s * 1e6), "worker": int(hours * n * s * 7e5), "reads": int(hours * n * 90_000)}
                                for o, n, s in (("usp_CaricaFactVoucher", 1, 412), ("usp_AggiornaClienti", 4, 38), ("usp_ReportVendite", 12, 6.5))]
        if "offline_qs" in parts:
            t0, t1 = self.offline_window
            out["offline_qs"] = {"enabled": ["Amilon_DW_v4_0"], "errors": {}, "rows": [
                {"query_id": 4411, "execs": 3, "total_ms": 1_236_000.0, "max_ms": 431_000.0, "obj": "usp_CaricaFactVoucher", "stmt": "INSERT INTO dbo.FACTVoucher SELECT ...", "db": "Amilon_DW_v4_0"}]}
        if "jobhist" in parts or "jobdefs" in parts:
            from . import job_history
            if "jobhist" in parts:
                last = int(getattr(self, "jobhist_last", 0) or 0)
                out["jobhist"] = [r for r in job_history.demo_rows(time.time()) if r["instance_id"] > last]
            if "jobdefs" in parts:
                out["jobdefs_built"] = job_history.demo_definitions(time.time())
        if "deadlocks" in parts:
            out["deadlocks"] = []
        if "qstats" in parts:
            k = int(t // 60)
            out["qstats"] = [
                {"h": "0xAAA", "so": 0, "execution_count": 1 + k, "total_worker_time": 5_000_000_000 + k * 40_000_000,
                 "total_logical_reads": 650_000_000 + k * 3_000_000, "total_elapsed_time": 1_100_000_000 + k * 9_000_000,
                 "db": "Amilon_Analisi", "obj": "Analisi_FasceEsconti", "stmt": "SELECT cu.CompanyName ..."},
                {"h": "0xBBB", "so": 332, "execution_count": 1 + k // 2, "total_worker_time": 3_100_000_000 + k * 10_000_000,
                 "total_logical_reads": 1_000_000_000 + k * 500_000, "total_elapsed_time": 550_000_000 + k * 2_000_000,
                 "db": "Amilon_Analisi", "obj": "Generate_ReportMagazzino", "stmt": "SELECT case when s.BusinessName ..."},
            ]
        return out
