"""Slow, low-frequency health checks (hours, not seconds): backups, stale statistics, missing indexes, Query Store.
Read-only. Fragmentation (sys.dm_db_index_physical_stats) is not run: it can be heavy on a large DW."""
from __future__ import annotations

import time
from datetime import datetime, timedelta

BACKUP_SQL = """
SET NOCOUNT ON;
SELECT d.name AS db, d.recovery_model_desc AS recovery,
       CONVERT(varchar(19), (SELECT MAX(b.backup_finish_date) FROM msdb.dbo.backupset b WHERE b.database_name = d.name AND b.type = 'D'), 120) AS last_full,
       CONVERT(varchar(19), (SELECT MAX(b.backup_finish_date) FROM msdb.dbo.backupset b WHERE b.database_name = d.name AND b.type = 'L'), 120) AS last_log,
       CAST(d.is_query_store_on AS int) AS query_store
FROM sys.databases d WHERE d.database_id > 4 AND d.state = 0 AND d.source_database_id IS NULL ORDER BY d.name;
"""

MISSING_INDEX_SQL = """
SET NOCOUNT ON;
SELECT TOP 15 DB_NAME(d.database_id) AS db, d.statement AS tbl, d.equality_columns, d.inequality_columns, d.included_columns,
       s.user_seeks + s.user_scans AS uses, CONVERT(float, s.avg_user_impact) AS impact_pct,
       CONVERT(bigint, s.avg_total_user_cost * s.avg_user_impact * (s.user_seeks + s.user_scans)) AS benefit
FROM sys.dm_db_missing_index_details d
JOIN sys.dm_db_missing_index_groups g ON g.index_handle = d.index_handle
JOIN sys.dm_db_missing_index_group_stats s ON s.group_handle = g.index_group_handle
WHERE d.database_id > 4 ORDER BY benefit DESC;
"""

STALE_STATS_SQL = """
SET NOCOUNT ON;
SELECT TOP 10 DB_NAME() AS db, OBJECT_SCHEMA_NAME(s.object_id) + '.' + OBJECT_NAME(s.object_id) AS tbl, s.name AS stat,
       sp.rows, sp.modification_counter AS mods, CONVERT(varchar(19), sp.last_updated, 120) AS last_updated
FROM sys.stats s
CROSS APPLY sys.dm_db_stats_properties(s.object_id, s.stats_id) sp
JOIN sys.objects o ON o.object_id = s.object_id AND o.is_ms_shipped = 0 AND o.type = 'U'
WHERE sp.rows > 100000 AND sp.modification_counter > sp.rows * 0.2 + 500
  AND (sp.last_updated IS NULL OR sp.last_updated < DATEADD(day, -7, GETDATE()))
ORDER BY sp.modification_counter * 1.0 / sp.rows DESC;
"""


def _rows(cur) -> list[dict]:
    if cur.description is None:
        return []
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def collect(conn, max_dbs: int = 30, only: list | None = None) -> dict:
    """`conn` must be a dedicated connection (we issue USE [db])."""
    out: dict = {"ts": time.time(), "errors": {}}
    cur = conn.cursor()
    try:
        cur.execute(BACKUP_SQL)
        out["databases"] = _rows(cur)
    except Exception as e:  # noqa: BLE001
        out["databases"], out["errors"]["backups"] = [], f"{type(e).__name__}: {str(e)[:200]}"
    try:
        cur.execute(MISSING_INDEX_SQL)
        out["missing_indexes"] = _rows(cur)
    except Exception as e:  # noqa: BLE001
        out["missing_indexes"], out["errors"]["missing_indexes"] = [], f"{type(e).__name__}: {str(e)[:200]}"
    stale: list[dict] = []
    names = [d["db"] for d in out["databases"] if not only or d["db"] in only][:max_dbs]
    for db in names:
        try:
            cur.execute(f"USE [{db.replace(']', ']]')}]")
            cur.execute(STALE_STATS_SQL)
            stale += _rows(cur)
        except Exception as e:  # noqa: BLE001
            out["errors"][f"stats:{db}"] = f"{type(e).__name__}: {str(e)[:120]}"
    stale.sort(key=lambda r: -(r["mods"] or 0) / max(r["rows"] or 1, 1))
    out["stale_stats"] = stale[:30]
    return out


def demo() -> dict:
    d = datetime.now()
    f = lambda days: (d - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731
    return {"ts": time.time(), "errors": {},
            "databases": [{"db": "Amilon_Analisi", "recovery": "SIMPLE", "last_full": f(2), "last_log": None, "query_store": 0},
                          {"db": "Amilon_MS", "recovery": "FULL", "last_full": f(1), "last_log": f(3), "query_store": 1},
                          {"db": "Amilon_DW_MKT", "recovery": "SIMPLE", "last_full": f(20), "last_log": None, "query_store": 0}],
            "missing_indexes": [{"db": "Amilon_Analisi", "tbl": "[Amilon_Analisi].[dbo].[Vendite]", "equality_columns": "[Cliente]",
                                 "inequality_columns": "[Data]", "included_columns": "[Importo]", "uses": 1420, "impact_pct": 97.5, "benefit": 8_400_000}],
            "stale_stats": [{"db": "Amilon_Analisi", "tbl": "dbo.Vendite", "stat": "IX_Vendite_Data", "rows": 52_000_000, "mods": 14_000_000,
                             "last_updated": f(30)}]}


def findings(m: dict, now: float | None = None) -> list[dict]:
    """Turn the raw checks into alertable items (kind 'maintenance'); one per category."""
    now = now or time.time()
    out = []
    late = []
    for d in m.get("databases", []):
        if d["recovery"] == "FULL" and d.get("last_full"):
            lg = d.get("last_log")
            try:
                age_h = (datetime.fromtimestamp(now) - datetime.fromisoformat(lg)).total_seconds() / 3600 if lg else 9999
            except ValueError:
                continue
            if age_h > 24:
                late.append(f"{d['db']} ({'mai' if age_h > 9000 else f'{age_h/24:.0f} g fa'})")
    if late:
        out.append({"kind": "maintenance", "severity": "warning", "key": "maint:logbackup",
                    "message": "Recovery FULL senza backup del log da oltre 24 h: " + ", ".join(late[:6]) + " (il log cresce senza riuso)",
                    "details": {"dbs": late}})
    if m.get("stale_stats"):
        top = m["stale_stats"][0]
        out.append({"kind": "maintenance", "severity": "info", "key": "maint:stats",
                    "message": f"{len(m['stale_stats'])} statistiche obsolete su tabelle grandi (es. {top['db']}.{top['tbl']}: "
                               f"{top['mods']:,} modifiche su {top['rows']:,} righe, ultimo aggiornamento {top['last_updated'] or 'mai'})",
                    "details": {"top": m["stale_stats"][:5]}})
    big = [i for i in m.get("missing_indexes", []) if (i.get("impact_pct") or 0) >= 90 and (i.get("uses") or 0) >= 500]
    if big:
        t = big[0]
        out.append({"kind": "maintenance", "severity": "info", "key": "maint:missingidx",
                    "message": f"{len(big)} indici mancanti ad alto impatto (es. {t['tbl']} su {t['equality_columns'] or t['inequality_columns']}, "
                               f"impatto {t['impact_pct']:.0f}%, {t['uses']} usi)", "details": {"top": big[:5]}})
    return out
