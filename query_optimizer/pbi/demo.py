"""Dati simulati per la modalità demo della sezione Power BI (nessun tenant né SQL Server)."""
from __future__ import annotations

import random
import time
from datetime import datetime, timezone

WS = [("11111111-aaaa-4000-8000-000000000001", "Amilon Vendite"), ("11111111-aaaa-4000-8000-000000000002", "Marketing"),
      ("11111111-aaaa-4000-8000-000000000003", "Finance"), ("11111111-aaaa-4000-8000-000000000004", "Operations")]
DS = {
    WS[0][0]: ["Vendite Giornaliere", "Voucher Emessi", "Analisi Fasce e Sconti", "Clienti B2B", "Report PBI Cluster"],
    WS[1][0]: ["Campagne CRM", "ContactLab Canvas", "Sconti AON Portugal", "Usage Metrics Report"],
    WS[2][0]: ["Ricariche Zucchetti", "Fatturato Mensile", "Margini per Retailer", "Cash Flow"],
    WS[3][0]: ["Ordini Region", "Magazzino Ordini", "Ticketing Amilon", "SLA Fornitori", "Spiiky Users"],
}
TABLES = {  # tabella SQL -> (database, job)
    "FactVoucher": ("Amilon_DW_v4_0", "Amilon_DW_v4_0"), "FactSales": ("Amilon_DW_v4_0", "Amilon_DW_v4_0"),
    "DimCliente": ("Amilon_DW_v4_0", "Amilon_DW_v4_0"), "AnalisiFasceESconti": ("Amilon_Analisi", "GeneraFasceSconti"),
    "CampagneCRM": ("Amilon_DW_MKT", "Amilon_DW_MKT"), "ContactLabCanvas": ("Amilon_DW_MKT", "ContactLab_Import_AmilonCanvas"),
    "Ricariche": ("Amilon_Zucchetti", "Zucchetti_ExportRicariche_HOURLY"), "OrdiniRegion": ("Amilon_Import", "AMILON_IMPORT_REGION_ORDER"),
    "MagazzinoOrdini": ("Amilon_Import", "Magazzino_Ordini_Report"), "SpiikyUsers": ("Amilon_MS", "Align_Spiiky_Users"),
    "Ticketing": ("Amilon_MS", "Ticketing_Amilon"), "Margini": ("Amilon_DW_v4_0", "Amilon_DW_v4_0"),
}
JOB_STATUS = {"Align_Spiiky_Users": 0, "ContactLab_Import_AmilonCanvas": 0}
ERRORS = ["DM_GWPipeline_Gateway_DataSourceAccessError: impossibile connettersi a AMLSQLBI (timeout)",
          "ModelRefresh_ShortMessage_ProcessingError: la colonna 'IdRetailer' della tabella 'Margini' contiene un valore duplicato",
          "Il refresh è stato annullato perché ha superato il limite di 2 ore della capacità condivisa"]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _ds_id(i: int) -> str:
    return f"22222222-bbbb-4000-8000-{i:012d}"


class DemoPbiClient:
    parallel = 8

    def __init__(self, seed: int = 7):
        self.rnd = random.Random(seed)
        self.datasets: dict[str, dict] = {}
        self.hist: dict[str, list] = {}
        now = time.time()
        i = 0
        for ws, names in DS.items():
            for name in names:
                i += 1
                did = _ds_id(i)
                self.datasets[did] = {"id": did, "name": name, "ws": ws, "isRefreshable": True, "configuredBy": "ECRMITALIA\\alessandro.bagnari",
                                      "webUrl": f"https://app.powerbi.com/groups/{ws}/datasets/{did}"}
                base = self.rnd.uniform(3, 55) * 60
                flaky = name in ("Spiiky Users", "ContactLab Canvas", "Margini per Retailer")
                h = []
                for d in range(14, -1, -1):
                    for hour in ((6, 13) if i % 3 == 0 else (5,)):
                        st = now - d * 86400 - (now % 86400) + hour * 3600 + self.rnd.uniform(0, 1200)
                        if st > now - 120:
                            continue
                        dur = base * self.rnd.uniform(0.8, 1.35) * (2.6 if (name == "Vendite Giornaliere" and d == 0) else 1)
                        fail = flaky and self.rnd.random() < 0.45 or self.rnd.random() < 0.03
                        status = "Failed" if fail else "Completed"
                        end = st + (dur * 0.3 if fail else dur)
                        it = {"requestId": f"r-{i}-{d}-{hour}", "id": i * 1000 + d, "refreshType": "Scheduled", "startTime": _iso(st),
                              "status": status, "endTime": _iso(min(end, now - 30))}
                        if fail:
                            it["serviceExceptionJson"] = '{"errorCode":"ModelRefreshFailed","errorDescription":"%s"}' % self.rnd.choice(ERRORS)
                        h.append(it)
                if name in ("Vendite Giornaliere", "Ordini Region"):        # in corso adesso
                    h.append({"requestId": f"r-{i}-now", "refreshType": "Scheduled", "startTime": _iso(now - (95 if name == "Vendite Giornaliere" else 12) * 60),
                              "status": "Unknown"})
                self.hist[did] = sorted(h, key=lambda x: x["startTime"], reverse=True)

    # --- API come PowerBIClient ---
    def list_workspaces(self):
        return [{"id": w, "name": n, "type": "Workspace"} for w, n in WS]

    def list_datasets(self, ws):
        return [{k: v for k, v in d.items() if k != "ws"} for d in self.datasets.values() if d["ws"] == ws]

    def get_refresh_history(self, ws, ds, top=10, raise_errors=False):
        import json
        out = []
        for it in self.hist.get(ds, [])[:top]:
            if it.get("refreshType") == "ViaApi" and it["status"] == "Unknown":     # refresh avviato dalla demo: finisce alla seconda lettura
                it["_reads"] = it.get("_reads", 0) + 1
                if it["_reads"] >= 2:
                    it.update(status="Completed", endTime=_iso(time.time()))
            it = {k: v for k, v in it.items() if k != "_reads"}
            svc = json.loads(it.get("serviceExceptionJson") or "{}")
            it["_errorCode"], it["_errorMessage"] = svc.get("errorCode", ""), svc.get("errorDescription", "")
            out.append(it)
        return out

    def last_refresh_many(self, pairs, top=5):
        return {ds: self.get_refresh_history(ws, ds, top) for ws, ds in pairs}

    def get_dataset_datasources(self, ws, ds):
        name = self.datasets[ds]["name"]
        return sorted({TABLES[t][0] for t in self._tables_for(name)})

    def _tables_for(self, name):
        n = name.lower()
        pick = [t for t in TABLES if any(w in t.lower() for w in n.replace("e ", " ").split() if len(w) > 4)]
        return pick or ["FactSales", "DimCliente"]

    def get_model_table_sources_scanner(self, ws, ds):
        return [{"model_name": t, "source_schema": "dbo", "source_table": t} for t in self._tables_for(self.datasets[ds]["name"])]

    def get_model_table_sources(self, ws, ds):
        return []

    def get_model_tables(self, ws, ds, candidate_names=None):
        return self._tables_for(self.datasets[ds]["name"])

    def trigger_refresh(self, ws, ds, notify_option="MailOnFailure"):
        it = {"requestId": f"r-manual-{int(time.time())}", "refreshType": "ViaApi", "startTime": _iso(time.time()), "status": "Unknown"}
        self.hist.setdefault(ds, []).insert(0, it)
        return it["requestId"]

    def list_gateways(self):
        return [{"id": "gw-1", "name": "AMLSQLBI-Gateway", "type": "Resource", "gatewayStatus": "Live"}]

    def get_refresh_schedule(self, ws, ds):
        return {"enabled": True, "days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], "times": ["05:00"], "localTimeZoneId": "W. Europe Standard Time"}

    def verify_connectivity(self):
        return True


class DemoSql:
    parallel = 4
    connection_string = "DEMO"

    def __init__(self):
        self.started: list[str] = []

    def get_available_databases(self):
        return sorted({db for db, _ in TABLES.values()})

    def last_runs(self, jobs):
        now = time.time()
        out = {}
        for j in dict.fromkeys(jobs):
            if not j:
                continue
            st = JOB_STATUS.get(j, 1)
            out[j] = {"job_name": j, "run_status": st, "status": {0: "Failed", 1: "Succeeded"}[st], "outcome_msg": "Esito simulato",
                      "last_run": datetime.fromtimestamp(now - 3 * 3600).strftime("%Y-%m-%d %H:%M:%S"), "run_duration_sec": 600 + len(j) * 40}
        return out

    def running_jobs(self):
        return {"AMILON_IMPORT_REGION_ORDER": datetime.fromtimestamp(time.time() - 900).strftime("%Y-%m-%d %H:%M:%S")}

    def job_exists(self, job):
        return any(j == job for _, j in TABLES.values())

    def start_job(self, job):
        self.started.append(job)
        JOB_STATUS[job] = 1

    def execute_procedure(self, database, schema, proc):
        pass

    def wait_for_job(self, job, timeout, poll=15):
        return self.last_runs([job]).get(job)

    def query_in_db(self, db, sql):
        if "sysjobsteps" in sql:
            return [(job, True, 1, "step 1", f"EXEC dbo.usp_Load_{t}", db2) for t, (db2, job) in TABLES.items()]
        if "sys.views" in sql:
            return [("dbo", f"vw_{t}", "dbo", t) for t, (d, _) in TABLES.items() if d == db][:2]
        if "sql_modules" in sql:
            return []
        return [("dbo", f"usp_Load_{t}", "dbo", t) for t, (d, _) in TABLES.items() if d == db]
