"""Tabelle Power BI nel file SQLite di QOA (stessa connessione WAL del monitor).

Riprende lo schema del support DB del PBI Manager (orchestrator.db) con tre differenze:
* i tempi sono epoch (REAL) e non stringhe ISO: le query su intervalli usano gli indici;
* lo storico refresh è deduplicato per (dataset, requestId, inizio) invece di aggiungere una riga a ogni controllo
  (nel vecchio DB 2.762 righe erano quasi tutte ripetizioni dello stesso refresh);
* i dataset monitorati sono una colonna della tabella dataset, non una stringa nel file .env.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS pbi_datasets(
  dataset_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, workspace_name TEXT DEFAULT '', dataset_name TEXT DEFAULT '',
  monitored INTEGER DEFAULT 0, refreshable INTEGER, configured_by TEXT, web_url TEXT, source TEXT DEFAULT 'service', updated REAL);
CREATE INDEX IF NOT EXISTS ix_pbi_datasets_mon ON pbi_datasets(monitored);
CREATE TABLE IF NOT EXISTS pbi_refreshes(
  dataset_id TEXT NOT NULL, request_id TEXT NOT NULL DEFAULT '', start_ts REAL NOT NULL DEFAULT 0, end_ts REAL,
  status TEXT, error_code TEXT, error_message TEXT, refresh_type TEXT, triggered_by TEXT DEFAULT 'service', seen REAL,
  PRIMARY KEY(dataset_id, request_id, start_ts));
CREATE INDEX IF NOT EXISTS ix_pbi_refreshes_ts ON pbi_refreshes(start_ts);
CREATE TABLE IF NOT EXISTS pbi_dataset_tables(
  dataset_id TEXT NOT NULL, schema_name TEXT NOT NULL DEFAULT 'dbo', table_name TEXT NOT NULL,
  PRIMARY KEY(dataset_id, schema_name, table_name));
CREATE TABLE IF NOT EXISTS pbi_mappings(
  mapping_id INTEGER PRIMARY KEY AUTOINCREMENT, database_name TEXT NOT NULL DEFAULT 'master', schema_name TEXT NOT NULL DEFAULT 'dbo',
  table_name TEXT NOT NULL, job_type TEXT NOT NULL, job_name TEXT, proc_schema TEXT, proc_name TEXT,
  is_active INTEGER NOT NULL DEFAULT 1, notes TEXT, UNIQUE(database_name, schema_name, table_name));
CREATE INDEX IF NOT EXISTS ix_pbi_mappings_tbl ON pbi_mappings(table_name);
CREATE TABLE IF NOT EXISTS pbi_retry_policy(
  mapping_id INTEGER PRIMARY KEY, max_retries INTEGER DEFAULT 3, retry_delay_seconds INTEGER DEFAULT 60,
  backoff_factor REAL DEFAULT 2.0, auto_retry INTEGER DEFAULT 1, alert_after_attempt INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS pbi_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, dataset_id TEXT, schema_name TEXT, table_name TEXT, job_name TEXT,
  event_type TEXT, status TEXT, message TEXT, attempt INTEGER DEFAULT 0, duration_ms INTEGER, actor TEXT);
CREATE INDEX IF NOT EXISTS ix_pbi_log_ts ON pbi_log(ts);
CREATE TABLE IF NOT EXISTS pbi_rs_exec(
  ts REAL, item TEXT, user TEXT, dur_ms INTEGER, data_ms INTEGER, proc_ms INTEGER, render_ms INTEGER, status TEXT,
  action TEXT, source TEXT, rows INTEGER, PRIMARY KEY(item, user, ts));
CREATE INDEX IF NOT EXISTS ix_pbi_rs_exec_ts ON pbi_rs_exec(ts);
CREATE TABLE IF NOT EXISTS pbi_ds_meta(
  dataset_id TEXT PRIMARY KEY, deadline TEXT, days TEXT DEFAULT 'weekdays', note TEXT, contact TEXT, updated REAL);
CREATE INDEX IF NOT EXISTS ix_pbi_refreshes_ds ON pbi_refreshes(dataset_id, start_ts);
"""

JOB_TYPES = ("AGENT_JOB", "STORED_PROC", "VIEW")
STATUS_OK, STATUS_FAIL = "Completed", "Failed"


def iso_to_ts(v) -> float | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "T")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        try:
            d = datetime.fromisoformat(s[:19])
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


class PbiStore:
    def __init__(self, db):
        self.db = db          # query_optimizer.storage.Storage
        with db._lock:
            db.conn.executescript(SCHEMA)

    def _x(self, sql: str, params: tuple = ()) -> int:
        """execute che ritorna il numero di righe toccate (Storage.execute ritorna lastrowid)."""
        with self.db._lock:
            cur = self.db.conn.execute(sql, params)
            self.db.conn.commit()
            return cur.rowcount

    # ---------- dataset ----------
    def upsert_dataset(self, ds: dict, workspace_id: str, workspace_name: str = "", monitored: bool | None = None) -> None:
        self.db.execute(
            "INSERT INTO pbi_datasets(dataset_id, workspace_id, workspace_name, dataset_name, refreshable, configured_by, web_url, updated, monitored) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(dataset_id) DO UPDATE SET workspace_id=excluded.workspace_id, "
            "workspace_name=CASE WHEN excluded.workspace_name<>'' THEN excluded.workspace_name ELSE workspace_name END, "
            "dataset_name=CASE WHEN excluded.dataset_name<>'' THEN excluded.dataset_name ELSE dataset_name END, "
            "refreshable=COALESCE(excluded.refreshable, refreshable), configured_by=COALESCE(excluded.configured_by, configured_by), "
            "web_url=COALESCE(excluded.web_url, web_url), updated=excluded.updated"
            + (", monitored=excluded.monitored" if monitored is not None else ""),
            (ds.get("id") or ds.get("dataset_id"), workspace_id, workspace_name or "", ds.get("name") or ds.get("dataset_name") or "",
             None if ds.get("isRefreshable") is None else int(bool(ds.get("isRefreshable"))), ds.get("configuredBy"), ds.get("webUrl"),
             time.time(), int(bool(monitored)) if monitored is not None else 0))

    def set_monitored(self, dataset_ids: list[str], on: bool) -> int:
        n = 0
        for d in dataset_ids:
            n += self._x("UPDATE pbi_datasets SET monitored=? WHERE dataset_id=?", (int(on), d))
        return n

    def monitored(self) -> list[dict]:
        # come nel PBI Manager, i report «Usage Metrics» automatici di Power BI non si monitorano
        return self.db.query("SELECT * FROM pbi_datasets WHERE monitored=1 AND lower(COALESCE(dataset_name,'')) NOT LIKE '%usage metrics%' "
                             "ORDER BY workspace_name, dataset_name")

    def dataset(self, dataset_id: str) -> dict | None:
        r = self.db.query("SELECT * FROM pbi_datasets WHERE dataset_id=?", (dataset_id,))
        return r[0] if r else None

    # ---------- refresh ----------
    def save_refreshes(self, dataset_id: str, items: list[dict], triggered_by: str = "service") -> list[dict]:
        """Salva i refresh letti dall'API; ritorna quelli nuovi o cambiati di stato (per gli avvisi)."""
        changed = []
        now = time.time()
        for it in items:
            st = iso_to_ts(it.get("startTime")) or 0.0
            rid = it.get("requestId") or it.get("id") or ""
            rid = str(rid)
            old = self.db.query("SELECT status FROM pbi_refreshes WHERE dataset_id=? AND request_id=? AND start_ts=?", (dataset_id, rid, st))
            status = it.get("status") or "Unknown"
            if old and old[0]["status"] == status:
                continue
            self.db.execute(
                "INSERT INTO pbi_refreshes(dataset_id, request_id, start_ts, end_ts, status, error_code, error_message, refresh_type, triggered_by, seen) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(dataset_id, request_id, start_ts) DO UPDATE SET end_ts=excluded.end_ts, "
                "status=excluded.status, error_code=excluded.error_code, error_message=excluded.error_message, seen=excluded.seen",
                (dataset_id, rid, st, iso_to_ts(it.get("endTime")), status, (it.get("_errorCode") or "")[:200] or None,
                 (it.get("_errorMessage") or "")[:2000] or None, it.get("refreshType"), triggered_by, now))
            changed.append({**it, "status": status, "start_ts": st, "is_new": not old})
        return changed

    def latest_refresh(self) -> dict[str, dict]:
        rows = self.db.query("SELECT r.* FROM pbi_refreshes r JOIN (SELECT dataset_id, MAX(start_ts) m FROM pbi_refreshes GROUP BY dataset_id) x "
                             "ON x.dataset_id=r.dataset_id AND x.m=r.start_ts")
        return {r["dataset_id"]: r for r in rows}

    def durations(self, dataset_id: str, limit: int = 60) -> list[dict]:
        return self.db.query("SELECT start_ts, end_ts, status, error_code, error_message, request_id, refresh_type, triggered_by FROM pbi_refreshes "
                             "WHERE dataset_id=? ORDER BY start_ts DESC LIMIT ?", (dataset_id, limit))

    def p90_minutes(self, dataset_id: str) -> float | None:
        rows = self.db.query("SELECT (end_ts-start_ts)/60.0 m FROM pbi_refreshes WHERE dataset_id=? AND status='Completed' AND end_ts>start_ts "
                             "ORDER BY start_ts DESC LIMIT 60", (dataset_id,))
        v = sorted(r["m"] for r in rows)
        if len(v) < 5:
            return None
        return v[min(len(v) - 1, int(round(0.9 * (len(v) - 1))))]

    def median_minutes(self, dataset_id: str) -> float | None:
        rows = self.db.query("SELECT (end_ts-start_ts)/60.0 m FROM pbi_refreshes WHERE dataset_id=? AND status='Completed' AND end_ts>start_ts "
                             "ORDER BY start_ts DESC LIMIT 30", (dataset_id,))
        v = sorted(r["m"] for r in rows)
        return v[len(v) // 2] if v else None

    # ---------- scadenza, note e referente per dataset (v8.1) ----------
    def meta_all(self) -> dict[str, dict]:
        return {r["dataset_id"]: r for r in self.db.query("SELECT * FROM pbi_ds_meta")}

    def set_meta(self, dataset_id: str, deadline: str | None, days: str, note: str, contact: str) -> None:
        if deadline:
            import re
            if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", deadline):
                raise ValueError("Scadenza nel formato HH:MM, per esempio 07:30")
            h, m = deadline.split(":")
            deadline = f"{int(h):02d}:{m}"
        if days not in ("weekdays", "all"):
            days = "weekdays"
        self.db.execute("INSERT INTO pbi_ds_meta(dataset_id, deadline, days, note, contact, updated) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(dataset_id) DO UPDATE SET deadline=excluded.deadline, days=excluded.days, note=excluded.note, "
                        "contact=excluded.contact, updated=excluded.updated",
                        (dataset_id, deadline or None, days, (note or "")[:1000], (contact or "")[:200], time.time()))

    # ---------- tabelle del dataset e mapping ----------
    def dataset_tables(self, dataset_id: str) -> list[dict]:
        return self.db.query("SELECT schema_name, table_name FROM pbi_dataset_tables WHERE dataset_id=? ORDER BY schema_name, table_name", (dataset_id,))

    def add_dataset_table(self, dataset_id: str, schema: str, table: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO pbi_dataset_tables(dataset_id, schema_name, table_name) VALUES(?,?,?)", (dataset_id, schema, table))

    def del_dataset_table(self, dataset_id: str, schema: str, table: str) -> int:
        return self._x("DELETE FROM pbi_dataset_tables WHERE dataset_id=? AND schema_name=? AND table_name=?", (dataset_id, schema, table))

    def mappings(self, databases: list[str] | None = None, q: str = "", limit: int = 5000) -> list[dict]:
        sql, p = ("SELECT m.*, r.max_retries, r.retry_delay_seconds, r.backoff_factor, r.auto_retry, r.alert_after_attempt "
                  "FROM pbi_mappings m LEFT JOIN pbi_retry_policy r ON r.mapping_id=m.mapping_id WHERE 1=1"), []
        if databases:
            sql += " AND lower(m.database_name) IN (" + ",".join("?" * len(databases)) + ")"
            p += [d.lower() for d in databases]
        if q:
            sql += " AND (m.table_name LIKE ? OR m.job_name LIKE ? OR m.proc_name LIKE ? OR m.database_name LIKE ?)"
            p += [f"%{q}%"] * 4
        sql += " ORDER BY m.database_name, m.schema_name, m.table_name LIMIT ?"
        p.append(limit)
        return self.db.query(sql, tuple(p))

    def upsert_mapping(self, m: dict) -> int:
        jt = (m.get("job_type") or "AGENT_JOB").upper()
        if jt not in JOB_TYPES:
            raise ValueError("Tipo non valido: usa AGENT_JOB, STORED_PROC o VIEW")
        if not (m.get("schema_name") and m.get("table_name") and m.get("database_name")):
            raise ValueError("Schema, tabella e database sono obbligatori.")
        if jt == "AGENT_JOB" and not m.get("job_name"):
            raise ValueError("Nome job obbligatorio per AGENT_JOB.")
        if jt == "STORED_PROC" and not m.get("proc_name"):
            raise ValueError("Nome procedura obbligatorio per STORED_PROC.")
        self.db.execute(
            "INSERT INTO pbi_mappings(database_name, schema_name, table_name, job_type, job_name, proc_schema, proc_name, is_active, notes) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(database_name, schema_name, table_name) DO UPDATE SET job_type=excluded.job_type, "
            "job_name=excluded.job_name, proc_schema=excluded.proc_schema, proc_name=excluded.proc_name, is_active=excluded.is_active, notes=excluded.notes",
            (m["database_name"], m["schema_name"], m["table_name"], jt, m.get("job_name") or None, m.get("proc_schema") or None,
             m.get("proc_name") or None, int(m.get("is_active", 1) not in (0, "0", False)), m.get("notes")))
        mid = self.db.query("SELECT mapping_id FROM pbi_mappings WHERE database_name=? AND schema_name=? AND table_name=?",
                            (m["database_name"], m["schema_name"], m["table_name"]))[0]["mapping_id"]
        if any(k in m for k in ("max_retries", "retry_delay_seconds", "backoff_factor", "auto_retry", "alert_after_attempt")):
            self.db.execute(
                "INSERT INTO pbi_retry_policy(mapping_id, max_retries, retry_delay_seconds, backoff_factor, auto_retry, alert_after_attempt) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(mapping_id) DO UPDATE SET max_retries=excluded.max_retries, retry_delay_seconds=excluded.retry_delay_seconds, "
                "backoff_factor=excluded.backoff_factor, auto_retry=excluded.auto_retry, alert_after_attempt=excluded.alert_after_attempt",
                (mid, int(m.get("max_retries", 3)), int(m.get("retry_delay_seconds", 60)), float(m.get("backoff_factor", 2.0)),
                 int(m.get("auto_retry", 1) not in (0, "0", False)), int(m.get("alert_after_attempt", 1))))
        return mid

    def delete_mapping(self, mid: int) -> int:
        self.db.execute("DELETE FROM pbi_retry_policy WHERE mapping_id=?", (mid,))
        return self._x("DELETE FROM pbi_mappings WHERE mapping_id=?", (mid,))

    def policy(self, mid: int) -> dict:
        r = self.db.query("SELECT * FROM pbi_retry_policy WHERE mapping_id=?", (mid,))
        return r[0] if r else {"max_retries": 3, "retry_delay_seconds": 60, "backoff_factor": 2.0, "auto_retry": 1, "alert_after_attempt": 1}

    # ---------- log ----------
    def log(self, event_type: str, status: str, message: str = "", dataset_id: str | None = None, schema_name: str | None = None,
            table_name: str | None = None, job_name: str | None = None, attempt: int = 0, duration_ms: int | None = None,
            actor: str | None = None) -> None:
        self.db.execute("INSERT INTO pbi_log(ts, dataset_id, schema_name, table_name, job_name, event_type, status, message, attempt, duration_ms, actor) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (time.time(), dataset_id, schema_name, table_name, job_name, event_type, status,
                                                          (message or "")[:4000], attempt, duration_ms, actor))

    def logs(self, limit: int = 300, dataset_id: str | None = None, status: str | None = None, q: str = "") -> list[dict]:
        sql, p = "SELECT l.*, d.dataset_name, d.workspace_name FROM pbi_log l LEFT JOIN pbi_datasets d ON d.dataset_id=l.dataset_id WHERE 1=1", []
        if dataset_id:
            sql += " AND l.dataset_id=?"; p.append(dataset_id)
        if status:
            sql += " AND l.status=?"; p.append(status)
        if q:
            sql += " AND (l.message LIKE ? OR l.job_name LIKE ? OR l.event_type LIKE ? OR d.dataset_name LIKE ?)"; p += [f"%{q}%"] * 4
        sql += " ORDER BY l.ts DESC LIMIT ?"; p.append(limit)
        return self.db.query(sql, tuple(p))

    def purge(self, days: int) -> None:
        cut = time.time() - days * 86400
        self.db.execute("DELETE FROM pbi_refreshes WHERE start_ts < ? AND start_ts > 0", (cut,))
        self.db.execute("DELETE FROM pbi_log WHERE ts < ?", (cut,))
        self.db.execute("DELETE FROM pbi_rs_exec WHERE ts < ?", (cut,))

    # ---------- import dal vecchio PBI Manager ----------
    def import_legacy(self, db_path: str, env_path: str | None = None) -> dict:
        """Copia dataset, tabelle collegate, mapping, retry policy, storico refresh e log da orchestrator.db.
        Dal file .env legge SOLO la riga MONITORED_DATASETS (nessun secret)."""
        p = Path(db_path)
        if not p.exists():
            raise FileNotFoundError(f"File non trovato: {db_path}")
        src = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        src.row_factory = sqlite3.Row
        out = {"datasets": 0, "monitored": 0, "tables": 0, "mappings": 0, "policies": 0, "refreshes": 0, "logs": 0}
        tabs = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        try:
            if "pbi_dataset_meta" in tabs:
                for r in src.execute("SELECT * FROM pbi_dataset_meta"):
                    self.upsert_dataset({"id": r["dataset_id"], "name": r["dataset_name"]}, r["workspace_id"], r["workspace_name"])
                    out["datasets"] += 1
            if "dataset_tables" in tabs:
                for r in src.execute("SELECT dataset_id, schema_name, table_name FROM dataset_tables"):
                    self.add_dataset_table(r["dataset_id"], r["schema_name"], r["table_name"]); out["tables"] += 1
            idmap = {}
            if "table_job_mapping" in tabs:
                for r in src.execute("SELECT * FROM table_job_mapping"):
                    d = dict(r)
                    try:
                        idmap[d["mapping_id"]] = self.upsert_mapping({**d, "database_name": d.get("database_name") or "master"})
                        out["mappings"] += 1
                    except ValueError:
                        pass
            if "retry_policy" in tabs:
                for r in src.execute("SELECT * FROM retry_policy"):
                    mid = idmap.get(r["mapping_id"])
                    if mid:
                        self.db.execute("INSERT OR REPLACE INTO pbi_retry_policy(mapping_id, max_retries, retry_delay_seconds, backoff_factor, auto_retry, alert_after_attempt) "
                                        "VALUES(?,?,?,?,?,?)", (mid, r["max_retries"], r["retry_delay_seconds"], r["backoff_factor"], r["auto_retry"], r["alert_after_attempt"]))
                        out["policies"] += 1
            if "pbi_refresh_history" in tabs:
                for r in src.execute("SELECT * FROM pbi_refresh_history"):
                    it = {"requestId": r["request_id"] or "", "status": r["pbi_status"], "startTime": r["start_time"], "endTime": r["end_time"],
                          "_errorCode": r["error_code"], "_errorMessage": r["error_message"]}
                    if self.save_refreshes(r["dataset_id"], [it], triggered_by=(r["triggered_by"] or "legacy").lower()):
                        out["refreshes"] += 1
            if "orchestration_log" in tabs:
                for r in src.execute("SELECT * FROM orchestration_log"):
                    self.db.execute("INSERT INTO pbi_log(ts, dataset_id, schema_name, table_name, job_name, event_type, status, message, attempt, duration_ms, actor) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (iso_to_ts(r["log_ts"]) or time.time(), r["dataset_id"], r["schema_name"], r["table_name"],
                                                                      r["job_name"], r["event_type"], r["status"], r["message"], r["attempt_number"], r["duration_ms"], "pbi-manager"))
                    out["logs"] += 1
        finally:
            src.close()
        env = Path(env_path) if env_path else p.parent / ".env"
        if env.exists():
            for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip().startswith("MONITORED_DATASETS="):
                    for entry in line.split("=", 1)[1].split(","):
                        parts = entry.strip().split(":")
                        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
                            if not self.dataset(parts[1].strip()):
                                self.upsert_dataset({"id": parts[1].strip()}, parts[0].strip())
                            out["monitored"] += self.set_monitored([parts[1].strip()], True)
        self.log("IMPORT_LEGACY", "SUCCESS", json.dumps(out), actor="import")
        return out
