"""Power BI Report Server (on-premises): legge il database del catalogo (ReportServer) in sola lettura.

* refresh pianificati dei modelli (.pbix): dbo.Subscriptions (EventType 'DataModelRefresh') + dbo.SubscriptionHistory
* esecuzioni dei report: dbo.ExecutionLog3 (durata, tempo dati / elaborazione / rendering, utente, esito)
I report compaiono nella sezione Power BI con id «rs:<percorso>», accanto ai dataset del Power BI Service.
Le query sono da verificare sul server reale: la struttura di SubscriptionHistory cambia tra le versioni di PBIRS."""
from __future__ import annotations

import logging
import random
import time

log = logging.getLogger("qoa.pbi.rs")

REFRESH_SQL = """
SELECT TOP 2000 sh.SubscriptionHistoryID AS hid, c.Path AS path, c.Name AS name, sh.StartTime AS start_time, sh.EndTime AS end_time,
       sh.Status AS status_code, sh.Message AS message
FROM dbo.SubscriptionHistory sh WITH (NOLOCK)
JOIN dbo.Subscriptions s WITH (NOLOCK) ON s.SubscriptionID = sh.SubscriptionID
JOIN dbo.Catalog c WITH (NOLOCK) ON c.ItemID = s.Report_OID
WHERE s.EventType = 'DataModelRefresh' AND sh.SubscriptionHistoryID > ?
ORDER BY sh.SubscriptionHistoryID
"""
EXEC_SQL = """
SELECT TOP 5000 ItemPath, UserName, TimeStart, TimeEnd, TimeDataRetrieval, TimeProcessing, TimeRendering, Status, ItemAction, Source, [RowCount]
FROM dbo.ExecutionLog3 WITH (NOLOCK) WHERE TimeStart > ? ORDER BY TimeStart
"""


def _status(code, message: str | None, end) -> str:
    if end is None:
        return "Unknown"
    m = (message or "").lower()
    if any(w in m for w in ("error", "errore", "fail", "non riusc")):
        return "Failed"
    return "Completed" if code in (None, 0, 1) else "Failed"


def _ts(v) -> float | None:
    if v is None:
        return None
    if hasattr(v, "timestamp"):
        return v.timestamp()
    from .store import iso_to_ts
    return iso_to_ts(v)


class ReportServer:
    def __init__(self, cfg, store, sqlside=None, demo: bool = False):
        self.cfg, self.store, self.sql, self.demo = cfg, store, sqlside, demo

    def poll(self) -> dict:
        if self.demo:
            return self._demo()
        server_cfg = self.cfg
        if self.cfg.pbi_rs_server:
            import copy
            server_cfg = copy.copy(self.cfg)
            server_cfg.server = self.cfg.pbi_rs_server
        from .sqlside import SqlSide
        sql = SqlSide(server_cfg)
        db = self.cfg.pbi_rs_database or "ReportServer"
        wm = self.store.db.get_kv("pbi_rs_wm") or {"hid": 0, "exec": time.time() - 7 * 86400}
        new_ref = 0
        for r in sql.query(REFRESH_SQL, (wm["hid"],), database=db):
            did = "rs:" + r["path"]
            if not self.store.dataset(did):
                self.store.upsert_dataset({"id": did, "name": r["name"]}, "report-server", "Report Server")
                self.store.db.execute("UPDATE pbi_datasets SET source='rs', monitored=1 WHERE dataset_id=?", (did,))
            st = _status(r["status_code"], r["message"], r["end_time"])
            self.store.save_refreshes(did, [{"requestId": f"rs-{r['hid']}", "startTime": _ts(r["start_time"]), "endTime": _ts(r["end_time"]),
                                             "status": st, "_errorMessage": r["message"] if st == "Failed" else None, "refreshType": "Scheduled"}],
                                      triggered_by="report-server")
            wm["hid"] = max(wm["hid"], int(r["hid"]))
            new_ref += 1
        import datetime as _dt
        since = _dt.datetime.fromtimestamp(wm["exec"])
        rows = sql.query(EXEC_SQL, (since,), database=db)
        self._save_exec(rows)
        if rows:
            wm["exec"] = max(_ts(r["TimeStart"]) or 0 for r in rows)
        self.store.db.set_kv("pbi_rs_wm", wm)
        return {"refreshes": new_ref, "executions": len(rows)}

    def _save_exec(self, rows):
        with self.store.db._lock:
            self.store.db.conn.executemany(
                "INSERT OR IGNORE INTO pbi_rs_exec(ts,item,user,dur_ms,data_ms,proc_ms,render_ms,status,action,source,rows) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [(_ts(r["TimeStart"]), r["ItemPath"], r["UserName"], int(((_ts(r["TimeEnd"]) or 0) - (_ts(r["TimeStart"]) or 0)) * 1000),
                  r["TimeDataRetrieval"], r["TimeProcessing"], r["TimeRendering"], r["Status"], r["ItemAction"], r["Source"], r["RowCount"]) for r in rows])
            self.store.db.conn.commit()

    def _demo(self) -> dict:
        if self.store.db.get_kv("pbi_rs_demo"):
            return {"refreshes": 0, "executions": 0}
        rnd = random.Random(3)
        now = time.time()
        items = ["/Vendite/Cruscotto Direzione", "/Vendite/Voucher per canale", "/Finance/Conto economico", "/Operations/Ordini evasi"]
        users = ["ECRMITALIA\\m.rossi", "ECRMITALIA\\l.bianchi", "ECRMITALIA\\a.verdi", "ECRMITALIA\\powerbi"]
        rows = []
        for i in range(900):
            it = rnd.choice(items)
            ts = now - rnd.uniform(0, 7 * 86400)
            slow = 3.5 if it.endswith("Direzione") else 1
            d = int(rnd.lognormvariate(8.2, 0.7) * slow)
            rows.append({"TimeStart": ts, "TimeEnd": ts + d / 1000, "ItemPath": it, "UserName": rnd.choice(users), "TimeDataRetrieval": int(d * .6),
                         "TimeProcessing": int(d * .25), "TimeRendering": int(d * .15), "Status": "rsSuccess" if rnd.random() > .02 else "rsProcessingAborted",
                         "ItemAction": rnd.choice(["QueryData", "ConceptualSchema", "ASModelStream"]), "Source": "Live", "RowCount": rnd.randint(10, 5000)})
        self._save_exec(rows)
        for it in items:
            did = "rs:" + it
            self.store.upsert_dataset({"id": did, "name": it.rsplit("/", 1)[1]}, "report-server", "Report Server")
            self.store.db.execute("UPDATE pbi_datasets SET source='rs', monitored=1 WHERE dataset_id=?", (did,))
            h = []
            for d in range(10):
                st = now - d * 86400 - 3 * 3600
                fail = it.endswith("economico") and d in (0, 3)
                h.append({"requestId": f"rs-{it}-{d}", "startTime": st, "endTime": st + rnd.uniform(200, 1500), "status": "Failed" if fail else "Completed",
                          "_errorMessage": "Impossibile connettersi all'origine dati 'Amilon_DW_v4_0'" if fail else None, "refreshType": "Scheduled"})
            self.store.save_refreshes(did, h, triggered_by="report-server")
        self.store.db.set_kv("pbi_rs_demo", True)
        return {"refreshes": 40, "executions": len(rows)}


def report_stats(db, hours: int, slow_sec: int) -> dict:
    since = time.time() - hours * 3600
    per = db.query("SELECT item, COUNT(*) n, COUNT(DISTINCT user) users, AVG(dur_ms) avg_ms, MAX(dur_ms) max_ms, AVG(data_ms) data_ms, "
                   "AVG(proc_ms) proc_ms, AVG(render_ms) render_ms, SUM(CASE WHEN status<>'rsSuccess' THEN 1 ELSE 0 END) errors, "
                   "SUM(CASE WHEN dur_ms > ? THEN 1 ELSE 0 END) slow FROM pbi_rs_exec WHERE ts >= ? GROUP BY item ORDER BY avg_ms DESC", (slow_sec * 1000, since))
    for p in per:                     # p95 per report (poche centinaia di righe: in Python è più semplice che in SQLite)
        v = [r["dur_ms"] for r in db.query("SELECT dur_ms FROM pbi_rs_exec WHERE item=? AND ts>=? ORDER BY dur_ms", (p["item"], since))]
        p["p95_ms"] = v[min(len(v) - 1, int(0.95 * (len(v) - 1)))] if v else None
    users = db.query("SELECT user, COUNT(*) n, AVG(dur_ms) avg_ms FROM pbi_rs_exec WHERE ts >= ? GROUP BY user ORDER BY n DESC LIMIT 15", (since,))
    hourly = db.query("SELECT CAST(ts/3600 AS INTEGER)*3600 h, COUNT(*) n, AVG(dur_ms) avg_ms, MAX(dur_ms) max_ms FROM pbi_rs_exec WHERE ts >= ? GROUP BY h ORDER BY h", (since,))
    return {"reports": per, "users": users, "hourly": hourly}
