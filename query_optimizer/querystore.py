"""Query Store plan regressions (only for databases where Query Store is ON; read-only, every few hours).
A regression = the query's latest plan (used in the last 2 days) is >= 3x slower than the best plan it had in the last
14 days (>= 3 executions each, latest >= 1 s). Databases without Query Store are listed as 'off'."""
from __future__ import annotations

import time

REGRESSIONS_SQL = """
SET NOCOUNT ON;
WITH ps AS (
  SELECT p.query_id, p.plan_id, SUM(r.count_executions) AS execs,
         SUM(r.avg_duration * r.count_executions) / NULLIF(SUM(r.count_executions), 0) AS avg_us,
         SUM(r.avg_logical_io_reads * r.count_executions) / NULLIF(SUM(r.count_executions), 0) AS avg_reads,
         MAX(i.end_time) AS last_end
  FROM sys.query_store_plan p
  JOIN sys.query_store_runtime_stats r ON r.plan_id = p.plan_id
  JOIN sys.query_store_runtime_stats_interval i ON i.runtime_stats_interval_id = r.runtime_stats_interval_id
  WHERE i.start_time >= DATEADD(day, -14, SYSUTCDATETIME())
  GROUP BY p.query_id, p.plan_id
  HAVING SUM(r.count_executions) >= 3
), latest AS (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY query_id ORDER BY last_end DESC) AS rn FROM ps
), best AS (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY query_id ORDER BY avg_us ASC) AS rn FROM ps
)
SELECT TOP 15 l.query_id, l.plan_id AS slow_plan, b.plan_id AS best_plan, l.execs AS slow_execs, b.execs AS best_execs,
       CONVERT(float, l.avg_us) / 1000.0 AS slow_ms, CONVERT(float, b.avg_us) / 1000.0 AS best_ms,
       CONVERT(float, l.avg_reads) AS slow_reads, CONVERT(float, b.avg_reads) AS best_reads,
       CONVERT(varchar(19), l.last_end, 120) AS last_seen,
       OBJECT_NAME(q.object_id) AS obj, LEFT(t.query_sql_text, 600) AS stmt
FROM latest l JOIN best b ON b.query_id = l.query_id AND b.rn = 1
JOIN sys.query_store_query q ON q.query_id = l.query_id
JOIN sys.query_store_query_text t ON t.query_text_id = q.query_text_id
WHERE l.rn = 1 AND l.plan_id <> b.plan_id AND l.avg_us >= 3.0 * b.avg_us AND l.avg_us >= 1000000
  AND l.last_end >= DATEADD(day, -2, SYSUTCDATETIME())
ORDER BY (l.avg_us - b.avg_us) * l.execs DESC;
"""


def _rows(cur) -> list[dict]:
    if cur.description is None:
        return []
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def collect(conn, databases: list[dict], max_dbs: int = 20) -> dict:
    """`databases` = maintenance 'databases' list (db, query_store flag). Dedicated connection (USE [db])."""
    out: dict = {"ts": time.time(), "enabled_dbs": [], "off_dbs": [], "regressions": [], "errors": {}}
    cur = conn.cursor()
    for d in databases:
        (out["enabled_dbs"] if d.get("query_store") else out["off_dbs"]).append(d["db"])
    for db in out["enabled_dbs"][:max_dbs]:
        try:
            cur.execute(f"USE [{db.replace(']', ']]')}]")
            for r in _rows_after(cur, REGRESSIONS_SQL):
                r["db"] = db
                out["regressions"].append(r)
        except Exception as e:  # noqa: BLE001
            out["errors"][db] = f"{type(e).__name__}: {str(e)[:160]}"
    out["regressions"].sort(key=lambda r: -((r["slow_ms"] - r["best_ms"]) * r["slow_execs"]))
    _attach_diffs(conn, out["regressions"][:5])
    return out


WINDOW_SQL = """
SET NOCOUNT ON;
WITH w AS (
  SELECT p.query_id, SUM(r.count_executions) AS execs, SUM(r.avg_duration * r.count_executions) / 1000.0 AS total_ms, MAX(r.max_duration) / 1000.0 AS max_ms
  FROM sys.query_store_plan p
  JOIN sys.query_store_runtime_stats r ON r.plan_id = p.plan_id
  JOIN sys.query_store_runtime_stats_interval i ON i.runtime_stats_interval_id = r.runtime_stats_interval_id
  WHERE i.end_time > DATEADD(second, -{a}, SYSUTCDATETIME()) AND i.start_time < DATEADD(second, -{b}, SYSUTCDATETIME())
  GROUP BY p.query_id HAVING MAX(r.max_duration) >= {min_us}
)
SELECT TOP 10 w.query_id, w.execs, CONVERT(float, w.total_ms) AS total_ms, CONVERT(float, w.max_ms) AS max_ms,
       OBJECT_NAME(q.object_id) AS obj, LEFT(t.query_sql_text, 400) AS stmt
FROM w JOIN sys.query_store_query q ON q.query_id = w.query_id
JOIN sys.query_store_query_text t ON t.query_text_id = q.query_text_id
ORDER BY w.total_ms DESC;
"""


def window(conn, databases: list[dict], t0: float, t1: float, now: float | None = None, min_s: int = 60, max_dbs: int = 20) -> dict:
    """v9.5: slow queries that ran between t0 and t1 (the monitor was off), from the databases with Query Store ON."""
    now = now or time.time()
    out: dict = {"enabled": [d["db"] for d in databases if d.get("query_store")], "known": bool(databases), "rows": [], "errors": {}}
    sql = WINDOW_SQL.format(a=int(max(now - t0, 0)), b=int(max(now - t1, 0)), min_us=int(min_s * 1_000_000))
    cur = conn.cursor()
    for db in out["enabled"][:max_dbs]:
        try:
            cur.execute(f"USE [{db.replace(']', ']]')}]")
            out["rows"] += [{**r, "db": db} for r in _rows_after(cur, sql)]
        except Exception as e:  # noqa: BLE001
            out["errors"][db] = f"{type(e).__name__}: {str(e)[:160]}"
    out["rows"].sort(key=lambda r: -(r["total_ms"] or 0))
    out["rows"] = out["rows"][:10]
    return out


def _attach_diffs(conn, regs: list[dict]) -> None:
    """For the worst few regressions fetch both plans (XML) and keep only the readable difference, not the XML."""
    from . import plans
    cur = conn.cursor()
    for r in regs:
        try:
            cur.execute(f"USE [{r['db'].replace(']', ']]')}]")
            xmls = []
            for pid in (r["slow_plan"], r["best_plan"]):
                cur.execute("SELECT CONVERT(nvarchar(max), query_plan) FROM sys.query_store_plan WHERE plan_id = ?", (pid,))
                row = cur.fetchone()
                xmls.append(row[0] if row else None)
            if all(xmls):
                r["diff"] = plans.diff_plans(*xmls)
        except Exception as e:  # noqa: BLE001
            r["diff_error"] = f"{type(e).__name__}: {str(e)[:120]}"


def _rows_after(cur, sql):
    cur.execute(sql)
    return _rows(cur)


def findings(qs: dict, now: float | None = None) -> list[dict]:
    regs = (qs or {}).get("regressions") or []
    if not regs:
        return []
    r = regs[0]
    return [{"kind": "plan_regression", "severity": "warning", "key": "plan_regression",
             "message": f"{len(regs)} query con piano peggiorato (Query Store), es. {r['db']}.{r.get('obj') or 'query ' + str(r['query_id'])}: "
                        f"{r['slow_ms'] / 1000:.1f} s contro {r['best_ms'] / 1000:.1f} s con il piano migliore",
             "details": {"top": regs[:5]}}]


def demo() -> dict:
    return {"ts": time.time(), "enabled_dbs": ["Amilon_DW_v4_0"], "off_dbs": ["Amilon_Analisi", "Amilon_MS"], "errors": {},
            "regressions": [{"db": "Amilon_DW_v4_0", "query_id": 4411, "slow_plan": 912, "best_plan": 640, "slow_execs": 14, "best_execs": 40,
                             "slow_ms": 412_000.0, "best_ms": 88_000.0, "slow_reads": 1.2e9, "best_reads": 2.4e8, "last_seen": "2026-12-01 02:40:11",
                             "obj": "usp_CaricaFactVoucher", "stmt": "INSERT INTO dbo.FACTVoucher SELECT ...",
                             "diff": {"notes": ["il piano lento fa scansioni complete su: [FactVoucher].[PK_FactVoucher] (il migliore no)", "parallelismo diverso: DOP 1 (lento) contro 8",
                                                "avviso solo nel piano lento: implicit conversion (PlanAffectingConvert): CONVERT_IMPLICIT(varchar,[Codice],0)"],
                                      "slow": {"cost": 912.4, "scans": ["[FactVoucher].[PK_FactVoucher]"], "dop": "1"}, "best": {"cost": 301.2, "scans": [], "dop": "8"}}}]}
