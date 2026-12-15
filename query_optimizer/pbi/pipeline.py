"""Pipeline di orchestrazione (dal PBI Orchestrator), per un dataset:

  1. stato dell'ultimo refresh Power BI; se Completed non fa nulla
  2. tabelle collegate al dataset (Monitor → «Collega tutti al dataset» o mapping espliciti)
  3. per ogni tabella: mapping → job SQL Agent / stored procedure / vista
  4. ultimo esito del job; se in errore → retry secondo la policy (backoff esponenziale)
  5. se tutte le tabelle sono pronte → avvia il refresh Power BI e ne attende l'esito

Differenze rispetto al PBI Manager:
* il mapping si cerca nei database sorgente del dataset (prima solo nel database del .env: mapping omonimi in altri DB
  venivano ignorati) e le righe «datasource» (cache dei database) non sono più trattate come tabelle;
* ogni passo finisce nel log Power BI di QOA e negli avvisi; nessuna email/Teams separata: usa i canali del monitor.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from .store import iso_to_ts

log = logging.getLogger("qoa.pbi.pipeline")


@dataclass
class PipelineResult:
    dataset_id: str
    tables_checked: int = 0
    tables_ok: int = 0
    tables_failed: int = 0
    pbi_refresh_triggered: bool = False
    pbi_refresh_status: str | None = None
    error: str | None = None
    steps: list = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.tables_failed == 0 and self.pbi_refresh_status == "Completed"


class Pipeline:
    def __init__(self, store, sql, pbi, cfg, alert=None, sleep=time.sleep, actor: str = "pipeline"):
        self.store, self.sql, self.pbi, self.cfg, self.alert, self.sleep, self.actor = store, sql, pbi, cfg, alert, sleep, actor

    def _log(self, ev, st, msg, **kw):
        self.store.log(ev, st, msg, actor=self.actor, **kw)

    def run(self, workspace_id: str, dataset_id: str, force_refresh: bool = False) -> PipelineResult:
        t0 = time.monotonic()
        res = PipelineResult(dataset_id)
        try:
            hist = self.pbi.get_refresh_history(workspace_id, dataset_id, top=1, raise_errors=True)
        except Exception as e:  # noqa: BLE001
            res.error = f"Impossibile leggere lo stato Power BI: {e}"
            self._log("CHECK_REFRESH", "ERROR", res.error, dataset_id=dataset_id)
            return res
        self.store.save_refreshes(dataset_id, hist)
        last = hist[0]["status"] if hist else "Unknown"
        self._log("CHECK_REFRESH", "INFO", f"Stato refresh Power BI: {last}", dataset_id=dataset_id)
        if last == "Completed" and not force_refresh:
            return res
        if last == "Unknown" and hist and not hist[0].get("endTime"):
            self._log("CHECK_REFRESH", "INFO", "Refresh già in corso: nessuna azione.", dataset_id=dataset_id)
            res.pbi_refresh_status = "Unknown"
            return res

        tables = [t for t in self.store.dataset_tables(dataset_id) if t["schema_name"].lower() != "datasource"]
        dbs = [t["table_name"] for t in self.store.dataset_tables(dataset_id) if t["schema_name"].lower() == "datasource"]
        if not tables:
            self._log("NO_TABLES_CONFIGURED", "WARN", "Nessuna tabella collegata al dataset: uso «Collega tutti al dataset» nel Monitor.",
                      dataset_id=dataset_id)
        for t in tables:
            res.tables_checked += 1
            if self._ensure_table_ready(t["schema_name"], t["table_name"], dataset_id, dbs):
                res.tables_ok += 1
            else:
                res.tables_failed += 1
                self._log("PIPELINE_ABORTED", "ERROR", "Pipeline interrotta: tabella non recuperabile.", dataset_id=dataset_id,
                          schema_name=t["schema_name"], table_name=t["table_name"])
                return res

        t_trig = time.time()
        try:
            rid = self.pbi.trigger_refresh(workspace_id, dataset_id)
            res.pbi_refresh_triggered = True
            self._log("PBI_TRIGGER", "INFO", f"Refresh Power BI avviato (request_id={rid})", dataset_id=dataset_id)
        except Exception as e:  # noqa: BLE001
            res.error = f"Errore avvio refresh Power BI: {e}"
            self._log("PBI_TRIGGER", "ERROR", res.error, dataset_id=dataset_id)
            return res

        deadline = time.time() + self.cfg.pbi_refresh_timeout_sec
        final = None
        while time.time() < deadline:
            self.sleep(30)
            h = self.pbi.get_refresh_history(workspace_id, dataset_id, top=1)
            if h:
                self.store.save_refreshes(dataset_id, h, triggered_by=self.actor)
                # solo il refresh appena avviato: subito dopo l'avvio l'API può ancora mostrare come primo quello vecchio
                mine = [x for x in h if (rid != "unknown" and x.get("requestId") == rid) or (iso_to_ts(x.get("startTime")) or 0) >= t_trig - 120]
                if mine and mine[0].get("status") in ("Completed", "Failed", "Cancelled", "Disabled"):
                    final = mine[0]
                    break
        if final is None:
            res.error = f"Refresh Power BI non completato entro {self.cfg.pbi_refresh_timeout_sec}s"
            self._log("PBI_REFRESH_TIMEOUT", "ERROR", res.error, dataset_id=dataset_id)
            return res
        res.pbi_refresh_status = final["status"]
        ok = final["status"] == "Completed"
        self._log("PBI_REFRESH_DONE", "SUCCESS" if ok else "ERROR",
                  f"Refresh Power BI terminato: {final['status']}" + (f" | errore: {final.get('_errorMessage')}" if final.get("_errorMessage") else ""),
                  dataset_id=dataset_id, duration_ms=int((time.monotonic() - t0) * 1000))
        return res

    # ---------------------------------------------------------------------
    def _mapping(self, schema: str, table: str, dbs: list[str]) -> dict | None:
        rows = [m for m in self.store.mappings(dbs or None) if m["schema_name"].lower() == schema.lower() and m["table_name"].lower() == table.lower()]
        if not rows and dbs:
            rows = [m for m in self.store.mappings(None, q=table) if m["schema_name"].lower() == schema.lower() and m["table_name"].lower() == table.lower()]
        return rows[0] if rows else None

    def _ensure_table_ready(self, schema: str, table: str, dataset_id: str, dbs: list[str]) -> bool:
        m = self._mapping(schema, table, dbs)
        if not m:
            self._log("NO_MAPPING", "WARN", f"Nessun mapping per {schema}.{table}: considerata pronta.", dataset_id=dataset_id,
                      schema_name=schema, table_name=table)
            return True
        if not m["is_active"] or m["job_type"] == "VIEW":
            return True
        ctx = {"dataset_id": dataset_id, "schema_name": schema, "table_name": table,
               "job_name": m["job_name"] or f"{m['proc_schema']}.{m['proc_name']}"}
        pol = self.store.policy(m["mapping_id"])
        if m["job_type"] == "AGENT_JOB":
            job = m["job_name"]
            if not self.sql.job_exists(job):
                self._log("JOB_NOT_FOUND", "ERROR", f"Job '{job}' non trovato in msdb.", **ctx)
                return False
            last = self.sql.last_runs([job]).get(job)
            self._log("JOB_STATUS_CHECK", "INFO", f"Ultimo run: {last['status']} @ {last['last_run']}" if last else "Nessuna esecuzione precedente", **ctx)
            if last and last["status"] == "Succeeded":
                return True
            self._log("JOB_ERROR", "WARN", f"Job in errore: {last['status'] if last else 'NEVER_RUN'} | {(last or {}).get('outcome_msg') or ''}"[:2000], **ctx)

            def action():
                if job not in self.sql.running_jobs():
                    self.sql.start_job(job)
                    self._log("JOB_START", "INFO", f"Avviato job '{job}'", **ctx)
                r = self.sql.wait_for_job(job, self.cfg.pbi_job_timeout_sec)
                if not r or r["status"] != "Succeeded":
                    raise RuntimeError(f"Job '{job}' fallito ({(r or {}).get('status')}): {(r or {}).get('outcome_msg') or ''}"[:1000])
            return self._retry(action, pol, ctx, is_running=lambda: job in self.sql.running_jobs())
        if m["job_type"] == "STORED_PROC":
            return self._retry(lambda: self.sql.execute_procedure(m["database_name"], m["proc_schema"] or "dbo", m["proc_name"]), pol, ctx)
        return True

    def _retry(self, action, pol: dict, ctx: dict, is_running=None) -> bool:
        if not pol.get("auto_retry", 1):
            self._log("MANUAL_RETRY_REQUIRED", "WARN", f"Retry automatico disattivato per '{ctx['job_name']}': serve un intervento manuale.", **ctx)
            if self.alert:
                self.alert("warning", f"Power BI: retry manuale richiesto per {ctx['job_name']}", ctx)
            return False
        last = None
        n = int(pol.get("max_retries", 3) or 1)
        for attempt in range(1, n + 1):
            delay = int(pol.get("retry_delay_seconds", 60) * (pol.get("backoff_factor", 2.0) ** (attempt - 1)))
            if is_running and is_running():
                self.sleep(delay)
                continue
            if attempt > 1:
                self.sleep(delay)
            try:
                action()
                self._log("RETRY_SUCCESS", "SUCCESS", f"Completato al tentativo {attempt}/{n}", attempt=attempt, **ctx)
                return True
            except Exception as e:  # noqa: BLE001
                last = str(e)
                self._log("RETRY_ATTEMPT", "ERROR", last, attempt=attempt, **ctx)
                if self.alert and attempt >= int(pol.get("alert_after_attempt", 1)):
                    self.alert("warning", f"Power BI: tentativo {attempt}/{n} fallito per {ctx['job_name']}", {**ctx, "error": last[:300]})
        self._log("RETRY_EXHAUSTED", "ERROR", f"'{ctx['job_name']}': esauriti {n} tentativi. Ultimo errore: {last}", attempt=n, **ctx)
        if self.alert:
            self.alert("critical", f"Power BI: esauriti i tentativi per {ctx['job_name']}", {**ctx, "error": (last or "")[:300]})
        return False
