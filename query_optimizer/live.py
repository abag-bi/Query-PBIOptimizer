"""On-demand live access to SQL Server (used by the API and the MCP server), with a read-only guard."""
from __future__ import annotations

import re
import threading

from . import sql_queries as Q
from .config import Config
from .sources import SqlServerSource, _all_resultsets

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|merge|kill|shutdown|grant|revoke|deny|backup|restore|"
    r"reconfigure|xp_cmdshell|sp_configure|sp_executesql|openrowset|bulk|dbcc\s+(?!inputbuffer|opentran|sqlperf))\b",
    re.I)


def check_readonly(sql: str) -> None:
    """Best-effort guard. The real protection is the permissions of the Windows account."""
    stripped = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S)
    if _FORBIDDEN.search(stripped):
        raise ValueError("Statement rejected: only read-only diagnostic queries are allowed.")
    if not re.match(r"\s*(select|with|exec|execute|set|declare)\b", stripped, re.I):
        raise ValueError("Statement rejected: must start with SELECT / WITH / EXEC.")


class LiveSql:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._src = SqlServerSource(cfg)
        self._src.query_timeout = max(120, cfg.query_timeout_sec)   # on-demand diagnostics may be slower than sampling
        self._lock = threading.Lock()

    def run(self, sql: str, database: str | None = None, max_rows: int = 500) -> list[list[dict]]:
        with self._lock:
            try:
                cur = self._src.conn.cursor()
                if database:
                    cur.execute(f"USE [{database.replace(']', ']]')}]")
                cur.execute(sql)
                sets = _all_resultsets(cur)
            except Exception:
                self._src.reset()
                raise
        return [s[:max_rows] for s in sets]

    def run_checked(self, sql: str, database: str | None = None, max_rows: int = 500):
        check_readonly(sql)
        return self.run(sql, database, max_rows)

    def session_detail(self, sid: int) -> list[list[dict]]:
        return self.run(Q.SESSION_DETAIL_SQL.format(sid=int(sid)))

    def query_plan(self, sid: int) -> str | None:
        sets = self.run(Q.QUERY_PLAN_SQL.format(sid=int(sid)))
        return sets[0][0]["query_plan"] if sets and sets[0] else None

    def top_queries(self, n: int = 20, order: str = "qs.total_worker_time") -> list[dict]:
        allowed = {"cpu": "qs.total_worker_time", "reads": "qs.total_logical_reads",
                   "elapsed": "qs.total_elapsed_time", "avg_cpu": "qs.total_worker_time/NULLIF(qs.execution_count,0)"}
        return self.run(Q.TOP_QUERIES_SQL.format(n=int(n), order=allowed.get(order, allowed["cpu"])))[0]

    def job_history(self, job: str = "", n: int = 30) -> list[dict]:
        return self.run(Q.JOB_HISTORY_SQL.format(n=int(n), job=job.replace("'", "''")))[0]


class DemoLive:
    """Stand-in for LiveSql in demo mode: lets the KILL flow be tried without any server (nothing is killed)."""

    class _Src:
        _job_names: dict = {}

        def _refresh_job_names(self):
            pass

    def __init__(self, db):
        self.db, self._src = db, self._Src()

    def run(self, sql: str, database=None, max_rows: int = 500):
        if "@@SPID" in sql:
            return [[{"spid": 9999}]]
        if sql.lstrip().upper().startswith("KILL"):
            return [[]]
        import re
        m = re.search(r"session_id = (\d+);\s*$", sql.strip())
        sid = int(m.group(1)) if m else 0
        req = next((r for r in (self.db.get_kv("live") or {}).get("requests", []) if r["session_id"] == sid), None)
        if not req:
            return [[]]
        return [[{"session_id": sid, "login_name": req.get("login_name"), "host_name": req.get("host_name"),
                  "program_name": req.get("program_name"), "status": req.get("status"), "is_user_process": 1,
                  "login_time": "2026-01-01T00:00:00", "db": req.get("db"), "command": req.get("command"),
                  "percent_complete": 0, "total_elapsed_time": req.get("total_elapsed_time"),
                  "blocking_session_id": req.get("blocking_session_id"), "blocking_count": 1, "log_mb": 12, "tx_begin": None}]]


def demo_session(snap: dict, sid: int) -> dict:
    """Dettaglio di sessione dimostrativo, con le stesse forme di SESSION_DETAIL_SQL."""
    reqs = snap.get("requests") or []
    r = next((x for x in reqs if x["session_id"] == sid), None)
    if r is None:
        return {"session": [], "locks": [], "input_buffer": [], "request": []}
    lock = lambda typ, mode, st="GRANT", desc="": {"resource_type": typ, "db": r.get("db"), "resource_description": desc,  # noqa: E731
                                                   "request_mode": mode, "request_status": st, "request_type": "LOCK"}
    locks = [lock("DATABASE", "S"), lock("OBJECT", "IX")] + [lock("PAGE", "X", desc=f"1:{7000 + i}") for i in range(14)]
    if (r.get("blocking_session_id") or 0) > 0:
        locks.insert(0, lock("OBJECT", str(r.get("wait_type") or "LCK_M_S").replace("LCK_M_SCH_", "Sch-").replace("LCK_M_", ""), "WAIT", "1234567"))
    ses = {k: r.get(k) for k in ("session_id", "status", "login_name", "host_name", "program_name", "cpu_time", "reads", "writes", "db")}
    ses["open_transaction_count"] = 1
    req = {k: r.get(k) for k in ("status", "command", "wait_type", "wait_time", "wait_resource", "blocking_session_id", "total_elapsed_time", "cpu_time", "logical_reads", "dop")}
    buf = f"EXEC dbo.{r['obj']}" if r.get("obj") else r.get("stmt") or ""
    return {"session": [ses], "locks": locks, "input_buffer": [{"event_info": buf}], "request": [req]}
