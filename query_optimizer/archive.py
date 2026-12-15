"""Long-term history, kept apart from the working database. Two interchangeable backends, selectable from the settings:

* "file"      - a second SQLite file (default data/history.sqlite): nothing to install, easy to copy/backup;
* "sqlserver" - a dedicated database on a SQL Server (default qoa_history): shared, backed up with the rest, queryable from BI.

What is archived: job runs and steps, anomalies, incidents, blocking events, deadlocks, audit, annotations and 5-minute aggregates of the
server metrics. The working SQLite keeps doing the real-time work and short retention; the archive only grows (optional retention).
Every row carries the server name, so several monitored servers can share one history.
Switching backend = migrate() copies everything across and checks the row counts; the old copy is never deleted."""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger("qoa.archive")

# name -> (columns [(name, type)], pk columns, order column used for incremental copy, mutable (re-sent for the last rows))
# types: I integer, R real, T text
TABLES: dict[str, dict] = {
    "job_runs": {"cols": [("instance_id", "I"), ("job", "T"), ("run_start", "R"), ("run_end", "R"), ("dur_s", "I"), ("status", "I"), ("retries", "I"),
                          ("message", "T"), ("invoked_by", "T"), ("last_step", "I"), ("stats", "T")], "pk": ["instance_id"], "order": "instance_id", "mutable": True},
    "job_steps": {"cols": [("instance_id", "I"), ("job", "T"), ("run_id", "I"), ("step_id", "I"), ("step_name", "T"), ("run_start", "R"), ("dur_s", "I"),
                           ("status", "I"), ("retries", "I"), ("message", "T")], "pk": ["instance_id"], "order": "instance_id", "mutable": False},
    "anomalies": {"cols": [("id", "I"), ("ts", "R"), ("kind", "T"), ("severity", "T"), ("key", "T"), ("message", "T"), ("details", "T"), ("acknowledged", "I"),
                           ("blocking_event_id", "I"), ("analysis", "T"), ("analyzed_at", "R"), ("analysis_source", "T"), ("incident_id", "I")],
                  "pk": ["id"], "order": "id", "mutable": True},
    "incidents": {"cols": [("id", "I"), ("first_ts", "R"), ("last_ts", "R"), ("status", "T"), ("severity", "T"), ("title", "T"), ("root_cause", "T"),
                           ("root_anomaly_id", "I"), ("chain", "T"), ("kinds", "T"), ("entities", "T"), ("fingerprint", "T"), ("n_events", "I"), ("outcome", "T"),
                           ("cause_note", "T"), ("action_note", "T"), ("resolved_by", "T"), ("resolved_ts", "R")], "pk": ["id"], "order": "id", "mutable": True},
    "blocking_events": {"cols": [("id", "I"), ("head_session", "I"), ("head_login", "T"), ("head_program", "T"), ("first_seen", "R"), ("last_seen", "R"),
                                 ("resolved_at", "R"), ("max_wait_ms", "I"), ("max_blocked", "I"), ("first_chain", "T"), ("worst_chain", "T"), ("signature", "T"),
                                 ("analysis", "T"), ("root_cause", "T"), ("resolution", "T"), ("analyzed_at", "R"), ("analysis_source", "T")],
                        "pk": ["id"], "order": "id", "mutable": True},
    "audit": {"cols": [("id", "I"), ("ts", "R"), ("actor", "T"), ("action", "T"), ("session_id", "I"), ("detail", "T")], "pk": ["id"], "order": "id", "mutable": False},
    "annotations": {"cols": [("id", "I"), ("ts", "R"), ("text", "T"), ("kind", "T"), ("author", "T")], "pk": ["id"], "order": "id", "mutable": False},
    "deadlocks": {"cols": [("key", "T"), ("ts", "T"), ("seen_ts", "R"), ("xml", "T"), ("summary", "T")], "pk": ["key"], "order": "seen_ts", "mutable": False},
}
# 5-minute aggregates are built from `metrics` (not a table of the working database)
METRICS_COLS = [("ts", "R"), ("cpu_avg", "R"), ("cpu_max", "R"), ("batch_avg", "R"), ("blocked_max", "I"), ("active_max", "I"), ("running_jobs_max", "I"), ("ple_min", "I")]
TABLES["metrics_5m"] = {"cols": METRICS_COLS, "pk": ["ts"], "order": "ts", "mutable": False, "derived": True}
TAIL = 300          # rows re-sent at every sync for mutable tables
BATCH = 2000
_NAME = re.compile(r"^[A-Za-z0-9_]+$")


def _cols(t: str) -> list[str]:
    return [c for c, _ in TABLES[t]["cols"]]


# ------------------------------------------------------------------ backends
class FileBackend:
    kind = "file"

    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.Lock()
        sqlty = {"I": "INTEGER", "R": "REAL", "T": "TEXT"}
        for t, d in TABLES.items():
            cols = ", ".join(f'"{c}" {sqlty[ty]}' for c, ty in d["cols"])
            pk = ", ".join(["server"] + [f'"{c}"' for c in d["pk"]])
            self.conn.execute(f'CREATE TABLE IF NOT EXISTS {t}(server TEXT NOT NULL, {cols}, PRIMARY KEY({pk}))')
        self.conn.commit()

    def upsert(self, table: str, server: str, rows: list[tuple]) -> None:
        if not rows:
            return
        cols = ",".join(f'"{c}"' for c in ["server"] + _cols(table))
        ph = ",".join("?" * (len(_cols(table)) + 1))
        with self._lock:
            self.conn.executemany(f"INSERT OR REPLACE INTO {table}({cols}) VALUES({ph})", [(server, *r) for r in rows])
            self.conn.commit()

    def count(self, table: str, server: str | None = None) -> int:
        with self._lock:
            q, p = (f"SELECT COUNT(*) FROM {table} WHERE server=?", (server,)) if server else (f"SELECT COUNT(*) FROM {table}", ())
            return self.conn.execute(q, p).fetchone()[0]

    def read(self, table: str, after: tuple | None, limit: int) -> list[tuple]:
        """(server, *columns) rows ordered by (server, pk), strictly after the given key."""
        pk = ["server"] + TABLES[table]["pk"]
        cols = ",".join(f'"{c}"' for c in ["server"] + _cols(table))
        where, params = "", ()
        if after is not None:
            where, params = f" WHERE ({','.join(pk)}) > ({','.join('?' * len(pk))})", tuple(after)
        with self._lock:
            return [tuple(r) for r in self.conn.execute(f'SELECT {cols} FROM {table}{where} ORDER BY {",".join(pk)} LIMIT {int(limit)}', params)]

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            cur = self.conn.execute(sql, params)
            names = [d[0] for d in cur.description]
            return [dict(zip(names, r)) for r in cur.fetchall()]

    def purge(self, table: str, col: str, cutoff: float) -> None:
        with self._lock:
            self.conn.execute(f'DELETE FROM {table} WHERE "{col}" < ?', (cutoff,))
            self.conn.commit()

    def info(self) -> dict:
        p = Path(self.path)
        return {"kind": "file", "where": str(p), "size_mb": round(p.stat().st_size / 1048576, 1) if p.exists() else 0}

    def close(self):
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


class SqlServerBackend:
    """Dedicated database on SQL Server (pyodbc). The database is created on first use when the login may do it (history_sql_create_db)."""
    kind = "sqlserver"

    def __init__(self, cfg, connect=None):
        self.cfg = cfg
        self._connect = connect or self._pyodbc_connect
        db = cfg.history_sql_database
        if not _NAME.match(db or ""):
            raise ValueError("nome del database di storico non valido (solo lettere, numeri e _)")
        self.database = db
        self._lock = threading.Lock()
        self.conn = None
        self._open()

    # -- connection
    def conn_str(self, database: str) -> str:
        c = self.cfg
        server = c.history_sql_server or c.server
        auth = (f"UID={c.history_sql_user};PWD={c.history_sql_password};" if c.history_sql_auth == "sql" else "Trusted_Connection=yes;")
        enc = f"Encrypt={c.encrypt};" if c.encrypt else ""
        return (f"DRIVER={{{c.driver}}};SERVER={server};DATABASE={database};{auth}TrustServerCertificate={'yes' if c.trust_server_certificate else 'no'};"
                f"{enc}ApplicationName=QueryOptimizerHistory;")

    def _pyodbc_connect(self, database: str):
        import pyodbc
        return pyodbc.connect(self.conn_str(database), autocommit=True, timeout=self.cfg.connect_timeout_sec)

    def _open(self):
        if self.cfg.history_sql_create_db:
            try:
                m = self._connect("master")
                m.cursor().execute(f"IF DB_ID(N'{self.database}') IS NULL CREATE DATABASE [{self.database}]")
                m.close()
            except Exception as e:  # noqa: BLE001
                log.warning("creating the history database failed (it may already exist): %s", self._scrub(str(e)))
        self.conn = self._connect(self.database)
        cur = self.conn.cursor()
        tsty = {"I": "BIGINT", "R": "FLOAT", "T": "NVARCHAR(MAX)"}
        for t, d in TABLES.items():
            cols = ", ".join(f"[{c}] {('NVARCHAR(400)' if (c in d['pk'] and ty == 'T') else tsty[ty])}{' NOT NULL' if c in d['pk'] else ' NULL'}" for c, ty in d["cols"])
            pk = ", ".join(["[server]"] + [f"[{c}]" for c in d["pk"]])
            cur.execute(f"IF OBJECT_ID(N'dbo.{t}') IS NULL CREATE TABLE dbo.{t}([server] NVARCHAR(128) NOT NULL, {cols}, CONSTRAINT PK_{t} PRIMARY KEY({pk}))")

    def _scrub(self, text: str) -> str:
        pw = self.cfg.history_sql_password
        return text.replace(pw, "•••") if pw else text

    def upsert(self, table: str, server: str, rows: list[tuple]) -> None:
        if not rows:
            return
        d, cols = TABLES[table], _cols(table)
        sets = ", ".join(f"[{c}]=?" for c in cols if c not in d["pk"])
        where = " AND ".join(["[server]=?"] + [f"[{c}]=?" for c in d["pk"]])
        ins = f"INSERT INTO dbo.{table}([server],{','.join(f'[{c}]' for c in cols)}) VALUES({','.join('?' * (len(cols) + 1))})"
        pkidx = [cols.index(c) for c in d["pk"]]
        upd = f"UPDATE dbo.{table} SET {sets} WHERE {where}"
        with self._lock:
            cur = self.conn.cursor()
            for r in rows:
                nonpk = [r[i] for i, c in enumerate(cols) if c not in d["pk"]]
                cur.execute(f"{upd}; IF @@ROWCOUNT = 0 {ins}", (*nonpk, server, *[r[i] for i in pkidx], server, *r)) if nonpk else \
                    cur.execute(f"IF NOT EXISTS (SELECT 1 FROM dbo.{table} WHERE {where}) {ins}", (server, *[r[i] for i in pkidx], server, *r))

    def count(self, table: str, server: str | None = None) -> int:
        with self._lock:
            cur = self.conn.cursor()
            cur.execute(f"SELECT COUNT(*) FROM dbo.{table}" + (" WHERE [server]=?" if server else ""), (server,) if server else ())
            return int(cur.fetchone()[0])

    def read(self, table: str, after: tuple | None, limit: int) -> list[tuple]:
        pk = ["server"] + TABLES[table]["pk"]
        cols = ",".join(f"[{c}]" for c in pk[:1] + _cols(table))
        where, params = "", ()
        if after is not None:   # keyset paging over the composite key
            conds, params = [], []
            for i in range(len(pk)):
                conds.append(" AND ".join([f"[{pk[j]}]=?" for j in range(i)] + [f"[{pk[i]}]>?"]))
                params += list(after[:i]) + [after[i]]
            where = " WHERE " + " OR ".join(f"({c})" for c in conds)
        with self._lock:
            cur = self.conn.cursor()
            cur.execute(f"SELECT TOP {int(limit)} {cols} FROM dbo.{table}{where} ORDER BY {','.join(f'[{c}]' for c in pk)}", tuple(params))
            return [tuple(r) for r in cur.fetchall()]

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            cur = self.conn.cursor()
            cur.execute(sql, params)
            names = [d[0] for d in cur.description]
            return [dict(zip(names, r)) for r in cur.fetchall()]

    def purge(self, table: str, col: str, cutoff: float) -> None:
        with self._lock:
            self.conn.cursor().execute(f"DELETE FROM dbo.{table} WHERE [{col}] < ?", (cutoff,))

    def info(self) -> dict:
        return {"kind": "sqlserver", "where": f"{self.cfg.history_sql_server or self.cfg.server} / {self.database}"}

    def close(self):
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


def make_backend(cfg, kind: str | None = None):
    kind = kind or cfg.history_backend
    if kind == "file":
        path = cfg.history_file or str(Path(cfg.db_path).with_name("history.sqlite"))
        return FileBackend(path)
    if kind == "sqlserver":
        return SqlServerBackend(cfg)
    raise ValueError(f"archivio sconosciuto: {kind}")


# ------------------------------------------------------------------ migration between backends
def migrate(src, dst, tables: list[str] | None = None) -> dict:
    """Copy every row of `src` into `dst` (idempotent: rows are upserted). Returns per-table counts and whether they match."""
    res, ok = {}, True
    for t in tables or list(TABLES):
        after, n = None, 0
        while True:
            rows = src.read(t, after, BATCH)
            if not rows:
                break
            by: dict[str, list[tuple]] = {}
            for r in rows:
                by.setdefault(r[0], []).append(r[1:])
            for server, rs in by.items():
                dst.upsert(t, server, rs)
            n += len(rows)
            last = rows[-1]
            cols = _cols(t)
            after = (last[0], *[last[1 + cols.index(c)] for c in TABLES[t]["pk"]])
            if len(rows) < BATCH:
                break
        a, b = src.count(t), dst.count(t)
        res[t] = {"copied": n, "source": a, "target": b}
        ok = ok and b >= a
    return {"ok": ok, "tables": res}


# ------------------------------------------------------------------ the live sync from the working database
class Archiver:
    def __init__(self, cfg, db):
        self.cfg, self.db = cfg, db
        self.backend = None
        self.error: str | None = None
        self.last_sync: float = 0
        self.last_rows = 0
        self._lock = threading.Lock()

    def enabled(self) -> bool:
        return self.cfg.history_backend in ("file", "sqlserver")

    def _be(self):
        if self.backend is None or self.backend.kind != self.cfg.history_backend:
            if self.backend:
                self.backend.close()
            self.backend = make_backend(self.cfg)
        return self.backend

    def reset(self):
        if self.backend:
            self.backend.close()
        self.backend = None

    def _local_rows(self, table: str, wm, limit: int) -> list[tuple]:
        d = TABLES[table]
        cols = ",".join(f'"{c}"' for c in _cols(table))
        sql = f"SELECT {cols} FROM {table} WHERE \"{d['order']}\" > ? ORDER BY \"{d['order']}\" LIMIT {limit}"
        with self.db._lock:
            cur = self.db.conn.execute(sql, (wm,))
            return [tuple(r) for r in cur.fetchall()]

    def _metrics_rows(self, wm: float, now: float) -> list[tuple]:
        end = int(now // 300) * 300          # only closed buckets
        with self.db._lock:
            cur = self.db.conn.execute(
                "SELECT CAST(ts/300 AS INTEGER)*300 b, AVG(cpu_sql), MAX(cpu_sql), AVG(batch_per_sec), MAX(blocked_processes), MAX(active_requests), "
                "MAX(running_jobs), MIN(ple) FROM metrics WHERE ts > ? AND ts < ? GROUP BY b ORDER BY b LIMIT ?", (wm, end, BATCH))
            return [tuple(r) for r in cur.fetchall()]

    def sync(self, now: float | None = None) -> dict:
        """Copy what is new (and the tail of the mutable tables) to the archive. Never raises."""
        if not self.enabled():
            return {"ok": True, "skipped": "archivio spento"}
        now = now or time.time()
        server = self.cfg.server or "server"
        with self._lock:
            try:
                be, total = self._be(), 0
                wms = self.db.get_kv("archive_wm") or {}
                if wms.get("_backend") != self.cfg.history_backend or wms.get("_target") != be.info()["where"]:
                    wms = {"_backend": self.cfg.history_backend, "_target": be.info()["where"]}   # new target: copy everything again
                for t, d in TABLES.items():
                    wm = wms.get(t, -1 if d["order"] != "ts" and t != "deadlocks" else (-1.0))
                    while True:
                        rows = self._metrics_rows(wm, now) if d.get("derived") else self._local_rows(t, wm, BATCH)
                        if not rows:
                            break
                        be.upsert(t, server, rows)
                        total += len(rows)
                        wm = rows[-1][_cols(t).index(d["order"])]
                        wms[t] = wm
                        if len(rows) < BATCH:
                            break
                    if d["mutable"] and wm not in (-1, -1.0):
                        pk = d["pk"][0]
                        with self.db._lock:
                            cur = self.db.conn.execute(f"SELECT {','.join(_cols(t))} FROM {t} ORDER BY {pk} DESC LIMIT {TAIL}")
                            tail = [tuple(r) for r in cur.fetchall()]
                        be.upsert(t, server, tail)
                self.db.set_kv("archive_wm", wms)
                self._retention(be, now)
                self.last_sync, self.last_rows, self.error = now, total, None
                return {"ok": True, "rows": total}
            except Exception as e:  # noqa: BLE001
                self.error = self._clean(f"{type(e).__name__}: {e}")
                log.warning("history sync failed: %s", self.error)
                self.reset()
                return {"ok": False, "error": self.error}

    def _clean(self, text: str) -> str:
        pw = getattr(self.cfg, "history_sql_password", "")
        return (text.replace(pw, "•••") if pw else text)[:300]

    def _retention(self, be, now: float) -> None:
        days = self.cfg.history_retention_days
        if not days or now - getattr(self, "_ret_ts", 0) < 86400:
            return
        self._ret_ts = now
        cut = now - days * 86400
        for t, col in (("metrics_5m", "ts"), ("anomalies", "ts"), ("blocking_events", "first_seen"), ("audit", "ts"), ("job_runs", "run_start")):
            be.purge(t, col, cut)

    def maybe_sync(self, now: float) -> None:
        if self.enabled() and not self._lock.locked() and now - self.last_sync >= max(1, self.cfg.history_interval_min) * 60:
            self.sync(now)
            self.last_sync = now

    def migrate_to(self, target: str) -> dict:
        """Copy the current archive into the other backend. Does not change the setting: the caller does it after the counts match."""
        if target not in ("file", "sqlserver"):
            raise ValueError("destinazione non valida")
        self.sync()          # make sure the source is complete first
        src = self._be() if self.enabled() else None
        dst = make_backend(self.cfg, target)
        try:
            if src is None or src.kind == target:
                raise ValueError("L'archivio di partenza coincide con la destinazione (o è spento): niente da migrare.")
            res = migrate(src, dst)
            return {**res, "from": src.info(), "to": dst.info()}
        finally:
            if src is None or src.kind != target:
                dst.close()

    def restore_local(self, limit_days: int = 365) -> dict:
        """Put back into the working database the job runs/steps found in the archive and missing locally (after a reinstall)."""
        be = self._be()
        cut, n = time.time() - limit_days * 86400, 0
        for t in ("job_runs", "job_steps"):
            rows = be.query(f"SELECT * FROM {'dbo.' if be.kind == 'sqlserver' else ''}{t} WHERE [server]=?".replace("[server]", "server" if be.kind == "file" else "[server]"), (self.cfg.server,))
            cols = _cols(t)
            ph = ",".join("?" * len(cols))
            with self.db._lock:
                for r in rows:
                    if (r.get("run_start") or 0) >= cut:
                        cur = self.db.conn.execute(f"INSERT OR IGNORE INTO {t}({','.join(cols)}) VALUES({ph})", tuple(r[c] for c in cols))
                        n += cur.rowcount
                self.db.conn.commit()
        return {"ok": True, "restored": n}

    def status(self) -> dict:
        c = self.cfg
        out = {"backend": c.history_backend, "interval_min": c.history_interval_min, "last_sync": self.last_sync or None, "last_rows": self.last_rows,
               "error": self.error, "retention_days": c.history_retention_days, "server": c.server}
        if self.enabled():
            try:
                be = self._be()
                out["target"] = be.info()
                out["counts"] = {t: be.count(t, c.server) for t in ("job_runs", "anomalies", "incidents", "metrics_5m")}
            except Exception as e:  # noqa: BLE001
                out["error"] = self._clean(f"{type(e).__name__}: {e}")
        return out

    def job_history(self, job: str, days: int = 365, limit: int = 2000) -> list[dict]:
        """Runs of a job older than the working retention: read from the archive."""
        be = self._be()
        cut = time.time() - days * 86400
        q = ("SELECT instance_id, job, run_start, run_end, dur_s, status, retries FROM job_runs WHERE server=? AND job=? AND run_start>=? ORDER BY run_start DESC LIMIT ?"
             if be.kind == "file" else
             f"SELECT TOP {int(limit)} instance_id, job, run_start, run_end, dur_s, status, retries FROM dbo.job_runs WHERE [server]=? AND job=? AND run_start>=? ORDER BY run_start DESC")
        return be.query(q, (self.cfg.server, job, cut) + ((limit,) if be.kind == "file" else ()))
