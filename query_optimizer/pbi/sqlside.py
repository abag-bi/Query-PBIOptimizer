"""Lato SQL Server del PBI Monitor: stato dei job SQL Agent, avvio job/procedure, query per la discovery.
Usa la stessa connessione Windows (Trusted) del monitor; ogni chiamata apre una connessione breve, così può girare
in parallelo nei thread della discovery senza condividere cursori."""
from __future__ import annotations

import logging
import time

log = logging.getLogger("qoa.pbi.sql")

RUN_STATUS = {0: "Failed", 1: "Succeeded", 2: "Retry", 3: "Cancelled", 4: "In Progress"}

LAST_RUNS_SQL = """
SELECT job_name, run_status, outcome_msg, last_run, run_duration_sec FROM (
  SELECT j.name AS job_name, jh.run_status, jh.message AS outcome_msg,
    CONVERT(VARCHAR(19), msdb.dbo.agent_datetime(jh.run_date, jh.run_time), 120) AS last_run,
    (jh.run_duration / 10000) * 3600 + ((jh.run_duration % 10000) / 100) * 60 + (jh.run_duration % 100) AS run_duration_sec,
    ROW_NUMBER() OVER (PARTITION BY j.name ORDER BY jh.run_date DESC, jh.run_time DESC) AS rn
  FROM msdb.dbo.sysjobs j JOIN msdb.dbo.sysjobhistory jh ON jh.job_id = j.job_id
  WHERE j.name IN ({ph}) AND jh.step_id = 0) x WHERE rn = 1;
"""
RUNNING_SQL = """
SELECT j.name AS job_name, ja.start_execution_date FROM msdb.dbo.sysjobs j
JOIN msdb.dbo.sysjobactivity ja ON ja.job_id = j.job_id
WHERE ja.session_id = (SELECT MAX(session_id) FROM msdb.dbo.syssessions)
  AND ja.start_execution_date IS NOT NULL AND ja.stop_execution_date IS NULL;
"""


class SqlSide:
    def __init__(self, cfg, connect=None):
        self.cfg = cfg
        self._connect = connect or self._pyodbc
        self.parallel = 4

    @property
    def connection_string(self) -> str:
        return self.cfg.connection_string

    def _pyodbc(self, database: str | None = None, autocommit: bool = True):
        import pyodbc
        cs = self.cfg.connection_string + (f"DATABASE={database};" if database else "")
        return pyodbc.connect(cs, autocommit=autocommit, timeout=self.cfg.connect_timeout_sec)

    def query(self, sql: str, params: tuple = (), database: str | None = None) -> list[dict]:
        conn = self._connect(database)
        try:
            cur = conn.cursor()
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; SET LOCK_TIMEOUT 5000;")
            cur.execute(sql, params) if params else cur.execute(sql)
            cols = [c[0] for c in cur.description] if cur.description else []
            return [dict(zip(cols, r)) for r in cur.fetchall()] if cols else []
        finally:
            conn.close()

    # --- usato da discovery.SQLDiscovery (righe come tuple, con retry sui blip di rete) ---
    def query_in_db(self, db_name: str, sql: str) -> list:
        last = None
        for attempt in range(3):
            try:
                return [tuple(r.values()) for r in self.query(sql, database=db_name)]
            except Exception as e:  # noqa: BLE001
                last = e
                state = str(e.args[0]) if getattr(e, "args", None) else ""
                if not (state.startswith("08") or state.startswith("HYT00")) or attempt == 2:
                    raise
                time.sleep(2)
        raise last  # pragma: no cover

    def get_available_databases(self) -> list[str]:
        return [r["name"] for r in self.query("SELECT name FROM sys.databases WHERE state_desc='ONLINE' AND HAS_DBACCESS(name)=1 "
                                              "AND database_id > 4 ORDER BY name")]

    # --- job ---
    def last_runs(self, jobs: list[str]) -> dict[str, dict]:
        jobs = [j for j in dict.fromkeys(jobs) if j]
        out: dict[str, dict] = {}
        for i in range(0, len(jobs), 500):          # una query per blocco, non una connessione per job
            chunk = jobs[i:i + 500]
            for r in self.query(LAST_RUNS_SQL.format(ph=",".join("?" * len(chunk))), tuple(chunk)):
                r["status"] = RUN_STATUS.get(r["run_status"], f"Unknown({r['run_status']})")
                out[r["job_name"]] = r
        return out

    def running_jobs(self) -> dict[str, str]:
        return {r["job_name"]: str(r["start_execution_date"]) for r in self.query(RUNNING_SQL)}

    def job_exists(self, job: str) -> bool:
        return bool(self.query("SELECT 1 AS x FROM msdb.dbo.sysjobs WHERE name = ?", (job,)))

    def start_job(self, job: str) -> None:
        conn = self._connect(None)
        try:
            conn.cursor().execute("EXEC msdb.dbo.sp_start_job @job_name = ?", (job,))
        finally:
            conn.close()

    def execute_procedure(self, database: str, schema: str, proc: str) -> None:
        conn = self._connect(database)
        try:
            conn.cursor().execute(f"EXEC [{schema.replace(']', ']]')}].[{proc.replace(']', ']]')}]")
        finally:
            conn.close()

    def wait_for_job(self, job: str, timeout: int, poll: int = 15) -> dict | None:
        """Attende la fine del job. sp_start_job è asincrono: finché il job non compare tra quelli in esecuzione (o non cambia
        l'ultimo run) non si considera finito, altrimenti si leggerebbe l'esito VECCHIO come se fosse quello nuovo."""
        before = (self.last_runs([job]).get(job) or {}).get("last_run")
        t0 = time.time()
        end = t0 + timeout
        time.sleep(min(poll, 3))
        seen_running = False
        while time.time() < end:
            if job in self.running_jobs():
                seen_running = True
            else:
                cur = self.last_runs([job]).get(job)
                if seen_running or (cur and cur.get("last_run") != before) or time.time() - t0 > 45:
                    return cur
            time.sleep(poll if seen_running else min(poll, 3))
        raise TimeoutError(f"Il job '{job}' non è terminato entro {timeout}s")
