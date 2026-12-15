"""
Power BI REST API client (portato dal PBI Manager in QOA v8).

Novità v8: sessione HTTP con pool dimensionato sul parallelismo, gestione 429/503 con Retry-After,
lettura dello stato di molti dataset in parallelo (last_refresh_many).

Supporta due modalità di autenticazione:
- Service Principal (client_credentials) — tramite factory `from_service_principal()`
- Account delegato Microsoft (MSAL)       — tramite factory `from_delegated_auth()`

Internamente usa un `token_provider` callable: qualsiasi callable che
ritorna un access token valido è accettato.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable, List, Optional

import requests

logger = logging.getLogger(__name__)

PBI_BASE = "https://api.powerbi.com/v1.0/myorg"
_SP_TOKEN_URL = "https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
_PBI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"


def _check(resp) -> None:
    """Come raise_for_status, ma il messaggio contiene anche la spiegazione di Power BI (es. 403: manca il permesso, 401: token scaduto)."""
    if resp.ok:
        return
    body = ""
    try:
        j = resp.json()
        e = j.get("error") if isinstance(j, dict) else None
        body = (e.get("message") or e.get("code") or "") if isinstance(e, dict) else str(e or "")
    except Exception:  # noqa: BLE001
        body = (resp.text or "")[:200]
    hint = {401: " (token non valido o scaduto: rifai l'accesso)", 403: " (permesso mancante: l'utente o l'app non ha accesso a questa risorsa)"}.get(resp.status_code, "")
    raise requests.HTTPError(f"HTTP {resp.status_code} {resp.reason or ''}: {body[:200]}{hint}".replace("  ", " "), response=resp)


@dataclass
class RefreshStatus:
    request_id: str
    status: str            # Completed | Failed | Unknown | Disabled | Cancelled
    start_time: Optional[str]
    end_time: Optional[str]
    error_code: Optional[str]
    error_message: Optional[str]

    @property
    def is_ok(self) -> bool:
        return self.status == "Completed"

    @property
    def is_failed(self) -> bool:
        return self.status in ("Failed", "Unknown", "Disabled")


@dataclass
class DatasetTable:
    name: str
    source_type: Optional[str] = None  # es. "Sql", "OleDb", ecc.


def _make_sp_token_provider(
    tenant_id: str, client_id: str, client_secret: str
) -> Callable[[], str]:
    """
    Factory per un token provider Service Principal.
    Il token viene rinnovato automaticamente prima della scadenza.
    """
    state: dict = {"token": None, "expiry": 0.0}
    session = requests.Session()

    def _provider() -> str:
        if not state["token"] or time.time() >= state["expiry"] - 60:
            resp = session.post(
                _SP_TOKEN_URL.format(tenant_id=tenant_id),
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": _PBI_SCOPE,
                },
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
            state["token"] = data["access_token"]
            state["expiry"] = time.time() + data.get("expires_in", 3600)
            logger.debug("SP token acquisito, scade in %ds.", data.get("expires_in", 3600))
        return state["token"]

    return _provider


class PowerBIClient:
    """
    Client per le Power BI REST API.

    Non istanziare direttamente — usa i factory methods:
        client = PowerBIClient.from_service_principal(tenant_id, client_id, secret)
        client = PowerBIClient.from_delegated_auth(msal_auth_instance)
    """

    def __init__(self, token_provider: Callable[[], str], parallel: int = 8):
        self._token_provider = token_provider
        self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json"})
        self.parallel = max(1, int(parallel or 1))
        adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=max(10, self.parallel * 2))
        self._session.mount("https://", adapter)

    # ── Factories ─────────────────────────────────────────────────────────────

    @classmethod
    def from_service_principal(
        cls,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        parallel: int = 8,
    ) -> "PowerBIClient":
        if not all([tenant_id, client_id, client_secret]):
            raise ValueError(
                "PBI_TENANT_ID, PBI_CLIENT_ID e PBI_CLIENT_SECRET sono obbligatori."
            )
        return cls(_make_sp_token_provider(tenant_id, client_id, client_secret), parallel=parallel)

    @classmethod
    def from_delegated_auth(cls, auth, parallel: int = 8) -> "PowerBIClient":
        """
        `auth` deve essere un'istanza di core.pbi_auth.DelegatedPBIAuth.
        Il token viene recuperato dalla cache MSAL (nessun browser a ogni chiamata).
        """
        def _provider() -> str:
            token = auth.get_token_silent()
            if not token:
                raise RuntimeError(
                    "Power BI non autenticato: accedi dalla pagina Power BI → Impostazioni."
                )
            return token

        return cls(_provider, parallel=parallel)

    # ── Auth ──────────────────────────────────────────────────────────────────

    def _get_token(self) -> str:
        return self._token_provider()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._get_token()}"}

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _get(self, url: str, **kwargs) -> dict:
        for attempt in range(3):     # v8: rispetta i limiti del servizio invece di fallire subito
            resp = self._session.get(url, headers=self._headers(), timeout=30, **kwargs)
            if resp.status_code in (429, 503) and attempt < 2:
                try:
                    wait = min(30.0, float(resp.headers.get("Retry-After", "5")))
                except ValueError:
                    wait = 5.0
                time.sleep(wait)
                continue
            _check(resp)
            return resp.json()
        _check(resp)
        return resp.json()

    def last_refresh_many(self, pairs: list[tuple[str, str]], top: int = 5) -> dict:
        """Storico breve di molti dataset in parallelo: {dataset_id: [refresh...] | Exception}.
        Nel PBI Manager 'Aggiorna tutti da PBI' faceva una chiamata alla volta (centinaia di secondi con 300 dataset)."""
        out: dict = {}
        if not pairs:
            return out

        def one(p):
            ws, ds = p
            try:
                return ds, self.get_refresh_history(ws, ds, top=top, raise_errors=True)
            except Exception as exc:  # noqa: BLE001
                return ds, exc
        with ThreadPoolExecutor(max_workers=self.parallel, thread_name_prefix="pbi-api") as pool:
            for ds, res in pool.map(one, pairs):
                out[ds] = res
        return out

    def _post(self, url: str, json_body: Optional[dict] = None) -> requests.Response:
        resp = self._session.post(
            url, headers=self._headers(), json=json_body or {}, timeout=30
        )
        _check(resp)
        return resp

    # ── API calls ─────────────────────────────────────────────────────────────

    def list_workspaces(self) -> list:
        """GET /groups — lista tutti i workspace accessibili all'utente/SP."""
        data = self._get(f"{PBI_BASE}/groups")
        return data.get("value", [])

    def list_datasets(self, workspace_id: str) -> list:
        """GET /groups/{groupId}/datasets — dataset nel workspace."""
        data = self._get(f"{PBI_BASE}/groups/{workspace_id}/datasets")
        return data.get("value", [])

    def get_refresh_history(
        self, workspace_id: str, dataset_id: str, top: int = 10, raise_errors: bool = False
    ) -> list:
        """GET /groups/{groupId}/datasets/{datasetId}/refreshes — storico refresh."""
        url = (
            f"{PBI_BASE}/groups/{workspace_id}"
            f"/datasets/{dataset_id}/refreshes?$top={top}"
        )
        try:
            data = self._get(url)
        except requests.HTTPError as exc:
            if raise_errors:
                raise
            logger.warning("Impossibile recuperare refresh history dataset=%s: %s",
                           dataset_id, exc)
            return []
        items = data.get("value", [])
        # Normalizza serviceExceptionJson
        for item in items:
            svc = item.get("serviceExceptionJson") or {}
            if isinstance(svc, str):
                import json as _json
                try:
                    svc = _json.loads(svc)
                except Exception:
                    svc = {}
            item["_errorCode"] = svc.get("errorCode", "")
            item["_errorMessage"] = svc.get("errorDescription", "")
        return items

    def get_last_refresh_status(self, workspace_id: str, dataset_id: str) -> RefreshStatus:
        """
        GET /groups/{workspaceId}/datasets/{datasetId}/refreshes?$top=1

        Ritorna lo stato dell'ultimo refresh. Se non ci sono refresh,
        ritorna status="Unknown".
        """
        url = (
            f"{PBI_BASE}/groups/{workspace_id}"
            f"/datasets/{dataset_id}/refreshes?$top=1"
        )
        try:
            data = self._get(url)
        except requests.HTTPError as exc:
            logger.error(
                "Errore GET refresh status workspace=%s dataset=%s: %s",
                workspace_id, dataset_id, exc,
            )
            raise

        items = data.get("value", [])
        if not items:
            return RefreshStatus(
                request_id="", status="Unknown",
                start_time=None, end_time=None,
                error_code=None, error_message=None,
            )

        r = items[0]
        svc_exc = r.get("serviceExceptionJson") or {}
        if isinstance(svc_exc, str):
            import json as _json
            try:
                svc_exc = _json.loads(svc_exc)
            except Exception:
                svc_exc = {}

        status = RefreshStatus(
            request_id=r.get("requestId", ""),
            status=r.get("status", "Unknown"),
            start_time=r.get("startTime"),
            end_time=r.get("endTime"),
            error_code=svc_exc.get("errorCode"),
            error_message=svc_exc.get("errorDescription"),
        )
        logger.info(
            "PBI refresh status: workspace=%s dataset=%s status=%s",
            workspace_id, dataset_id, status.status,
        )
        return status

    def get_dataset_datasources(self, workspace_id: str, dataset_id: str) -> list[str]:
        """
        Restituisce i nomi dei database SQL sorgente del dataset
        via GET /groups/{ws}/datasets/{ds}/datasources.
        """
        url = (
            f"{PBI_BASE}/groups/{workspace_id}"
            f"/datasets/{dataset_id}/datasources"
        )
        try:
            data = self._get(url)
        except Exception as exc:
            logger.warning(
                "Impossibile recuperare datasources per dataset=%s: %s",
                dataset_id, exc,
            )
            raise

        seen: set[str] = set()
        databases: list[str] = []
        for ds in data.get("value", []):
            conn = ds.get("connectionDetails", {})
            database = conn.get("database", "")
            logger.debug(
                "Datasource: type=%s server=%s db=%s",
                ds.get("datasourceType"), conn.get("server", ""), database,
            )
            if database and database not in seen:
                seen.add(database)
                databases.append(database)
        return databases

    # ── M-expression parser ────────────────────────────────────────────────────

    @staticmethod
    def _parse_source_table(query_def: str) -> tuple[str, str] | None:
        """
        Estrae (schema, table) da un'espressione M di Power Query.

        Gestisce i pattern più comuni generati automaticamente da PBI quando
        si importa da SQL Server:
          Pattern 1: Source{[Schema="dbo", Item="TableName"]}[Data]
          Pattern 2: Source{[Item="TableName", Schema="dbo"]}[Data]
          Pattern 3: Query SQL inline  SELECT ... FROM dbo.TableName
        """
        import re

        # Pattern 1 & 2: Schema="x", Item="y" (ordine qualsiasi)
        m = re.search(
            r'\[\s*Schema\s*=\s*"([^"]+)"\s*,\s*Item\s*=\s*"([^"]+)"\s*\]',
            query_def, re.IGNORECASE,
        )
        if m:
            return m.group(1), m.group(2)

        m = re.search(
            r'\[\s*Item\s*=\s*"([^"]+)"\s*,\s*Schema\s*=\s*"([^"]+)"\s*\]',
            query_def, re.IGNORECASE,
        )
        if m:
            return m.group(2), m.group(1)

        # Pattern 3: SQL inline — FROM [schema].[table] o FROM schema.table
        m = re.search(
            r'\bFROM\s+(?:\[([^\]]+)\]|\b(\w+)\b)\s*\.\s*(?:\[([^\]]+)\]|\b(\w+)\b)',
            query_def, re.IGNORECASE,
        )
        if m:
            schema = m.group(1) or m.group(2)
            table  = m.group(3) or m.group(4)
            return schema, table

        return None

    def get_model_table_sources_scanner(
        self,
        workspace_id: str,
        dataset_id: str,
    ) -> list[dict]:
        """
        Usa la Power BI Scanner API (Admin) per ottenere le sorgenti SQL reali
        di ogni tabella del modello semantico.

        Richiede che l'utente autenticato sia Power BI Service Administrator.
        Non richiede scopi aggiuntivi oltre ai delegated già configurati.

        Flusso:
          1. POST /admin/workspaces/getInfo?datasetExpressions=true
          2. Poll GET /admin/workspaces/scanResult/{scanId} fino a "Succeeded"
          3. Cerca il dataset e parsea le espressioni M per ogni tabella

        Ritorna lista di dict: {model_name, source_schema, source_table}
        Ritorna [] se l'utente non è Power BI Admin o se si verifica un errore.
        """
        import time

        admin_base = f"{PBI_BASE}/admin"

        # ── 1. Avvia la scansione ─────────────────────────────────────────────
        try:
            resp = self._session.post(
                f"{admin_base}/workspaces/getInfo"
                "?lineage=false&datasourceDetails=false"
                "&datasetSchema=true&datasetExpressions=true",
                headers=self._headers(),
                json={"workspaces": [workspace_id]},
                timeout=30,
            )
        except Exception as exc:
            logger.debug("Scanner API: errore connessione — %s", exc)
            return []

        if not resp.ok:
            if resp.status_code in (401, 403):
                logger.debug(
                    "Scanner API: HTTP %s — utente non è Power BI Service Admin",
                    resp.status_code,
                )
            else:
                logger.debug("Scanner API: HTTP %s — %s", resp.status_code, resp.text[:200])
            return []

        scan_id = resp.json().get("id")
        if not scan_id:
            logger.debug("Scanner API: scan ID mancante nella risposta")
            return []

        logger.info("Scanner API: scansione avviata, scanId=%s", scan_id)

        # ── 2. Poll per i risultati (max 30s) ─────────────────────────────────
        for attempt in range(10):
            time.sleep(3)
            try:
                poll = self._session.get(
                    f"{admin_base}/workspaces/scanResult/{scan_id}",
                    headers=self._headers(),
                    timeout=30,
                )
            except Exception as exc:
                logger.debug("Scanner API poll errore: %s", exc)
                break

            if not poll.ok:
                logger.debug("Scanner API poll HTTP %s", poll.status_code)
                break

            data = poll.json()
            status = data.get("status", "")
            logger.debug("Scanner API poll #%d: status=%s", attempt + 1, status)

            if status != "Succeeded":
                continue

            # ── 3. Cerca il dataset e parsea le espressioni M ─────────────────
            results: list[dict] = []
            for ws in data.get("workspaces", []):
                for ds in ws.get("datasets", []):
                    if ds.get("id", "").lower() != dataset_id.lower():
                        continue
                    for tbl in ds.get("tables", []):
                        model_name = tbl.get("name", "")
                        for src in tbl.get("source", []):
                            expr = src.get("expression", "")
                            if not expr:
                                continue
                            parsed = self._parse_source_table(expr)
                            if parsed:
                                src_schema, src_table = parsed
                                results.append({
                                    "model_name":    model_name,
                                    "source_schema": src_schema,
                                    "source_table":  src_table,
                                })
                                logger.debug(
                                    "Scanner: modello='%s' → SQL='%s.%s'",
                                    model_name, src_schema, src_table,
                                )
                            else:
                                logger.debug(
                                    "Scanner: nessuna sorgente SQL per tabella='%s', "
                                    "expr='%.100s'", model_name, expr,
                                )
            logger.info(
                "Scanner API: %d sorgenti SQL risolte per dataset=%s",
                len(results), dataset_id,
            )
            return results

        logger.debug("Scanner API: timeout o errore nel poll per dataset=%s", dataset_id)
        return []

    def get_model_table_sources(
        self,
        workspace_id: str,
        dataset_id: str,
    ) -> list[dict]:
        """
        Legge le tabelle del modello semantico PBI con la loro ORIGINE SQL.

        Usa EVALUATE INFO.TABLES() + EVALUATE INFO.PARTITIONS() via executeQueries.
        NOTA: funziona solo per dataset Premium/PPU con XMLA abilitato — per dataset
        standard (import/DirectQuery su capacità condivisa) il server ritorna HTTP 400
        poiché INFO.* sono funzioni XMLA-only. In quel caso ritorna [] silenziosamente
        e si usa il probe come fallback.

        Ritorna lista di dict: {model_name, source_schema, source_table}
        """
        eq_url = f"{PBI_BASE}/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"

        def _dax(query: str) -> list[dict]:
            resp = self._session.post(
                eq_url,
                headers=self._headers(),
                json={"queries": [{"query": query}],
                      "serializerSettings": {"includeNulls": True}},
                timeout=30,
            )
            if not resp.ok:
                # 400 = funzione non supportata (non Premium/XMLA)
                # 403/401 = permessi insufficienti
                # Fall-through silenzioso al probe in entrambi i casi
                logger.debug(
                    "INFO.TABLES HTTP %s dataset=%s (non Premium/XMLA o permessi) — %s",
                    resp.status_code, dataset_id, resp.text[:200],
                )
                raise RuntimeError(f"HTTP {resp.status_code}")
            rows = (
                resp.json()
                .get("results", [{}])[0]
                .get("tables", [{}])[0]
                .get("rows", [])
            )
            return rows

        try:
            tbl_rows = _dax("EVALUATE INFO.TABLES()")
            if not tbl_rows:
                return []
            sample = tbl_rows[0]
            key_id   = next((k for k in sample if k.lower() == "[id]"), None)
            key_name = next((k for k in sample if k.lower() == "[name]"), None)
            if not key_id or not key_name:
                return []

            id_to_name = {
                r[key_id]: r[key_name]
                for r in tbl_rows
                if r.get(key_id) is not None and r.get(key_name)
            }
            logger.info("INFO.TABLES OK: %d tabelle per dataset=%s → %s",
                        len(id_to_name), dataset_id, list(id_to_name.values())[:8])

            part_rows = _dax("EVALUATE INFO.PARTITIONS()")
            if not part_rows:
                return []
            sample = part_rows[0]
            key_tid  = next((k for k in sample if k.lower() == "[tableid]"), None)
            key_qdef = next((k for k in sample if k.lower() == "[querydefinition]"), None)
            if not key_tid or not key_qdef:
                return []

            results: list[dict] = []
            for pr in part_rows:
                tid  = pr.get(key_tid)
                qdef = pr.get(key_qdef) or ""
                model_name = id_to_name.get(tid, "")
                if not model_name or not qdef:
                    continue
                parsed = self._parse_source_table(qdef)
                if parsed:
                    src_schema, src_table = parsed
                    results.append({
                        "model_name":    model_name,
                        "source_schema": src_schema,
                        "source_table":  src_table,
                    })
                    logger.debug("Sorgente: modello='%s' → SQL='%s.%s'",
                                 model_name, src_schema, src_table)

            logger.info("get_model_table_sources: %d/%d sorgenti risolte per dataset=%s",
                        len(results), len(id_to_name), dataset_id)
            return results

        except Exception:
            # INFO.* non disponibile via REST API per questo dataset — usare probe
            return []

    def get_model_tables(
        self,
        workspace_id: str,
        dataset_id: str,
        candidate_names: list[str] | None = None,
    ) -> list[str]:
        """
        Recupera i nomi delle tabelle del modello semantico PBI (nomi logici).
        Usato come fallback quando get_model_table_sources non è disponibile.

        Strategia:
        1. INFO.TABLES() via executeQueries
        2. Probe parallelo su candidate_names con EVALUATE TOPN(0, 'name')
        """
        eq_url = f"{PBI_BASE}/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"

        # ── Strategia 1: INFO.TABLES() ────────────────────────────────────────
        for dax in (
            "EVALUATE FILTER(INFO.TABLES(), NOT [IsHidden])",
            "EVALUATE INFO.TABLES()",
        ):
            try:
                resp = self._session.post(
                    eq_url,
                    headers=self._headers(),
                    json={"queries": [{"query": dax}],
                          "serializerSettings": {"includeNulls": True}},
                    timeout=30,
                )
                if resp.ok:
                    rows = (
                        resp.json()
                        .get("results", [{}])[0]
                        .get("tables", [{}])[0]
                        .get("rows", [])
                    )
                    names = [r.get("[Name]", "") for r in rows if r.get("[Name]")]
                    if names:
                        logger.info(
                            "INFO.TABLES() OK: %d tabelle per dataset=%s",
                            len(names), dataset_id,
                        )
                        return names
                else:
                    logger.debug(
                        "INFO.TABLES() HTTP %s dataset=%s — %s",
                        resp.status_code, dataset_id, resp.text[:200],
                    )
                    if resp.status_code in (403, 401):
                        break  # nessun senso riprovare con variante
            except Exception as exc:
                logger.debug("INFO.TABLES() exception dataset=%s: %s", dataset_id, exc)
                break

        # ── Strategia 2: probe parallelo per ogni candidato ──────────────────
        if not candidate_names:
            return []

        logger.info(
            "Probe parallelo %d tabelle candidate per dataset=%s …",
            len(candidate_names), dataset_id,
        )

        session = self._session
        headers = self._headers()

        def _probe_one(name: str) -> str | None:
            safe = name.replace("'", "''")
            try:
                r = session.post(
                    eq_url,
                    headers=headers,
                    json={"queries": [{"query": f"EVALUATE TOPN(0, '{safe}')"}],
                          "serializerSettings": {"includeNulls": True}},
                    timeout=10,
                )
                if r.ok:
                    return name
                if r.status_code in (401, 403):
                    raise PermissionError(f"HTTP {r.status_code}")
            except PermissionError:
                raise
            except Exception as exc:
                logger.debug("Probe '%s' eccezione: %s", name, exc)
            return None

        found: list[str] = []
        aborted = False
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = {pool.submit(_probe_one, n): n for n in candidate_names}
            for fut in as_completed(futures):
                if aborted:
                    fut.cancel()
                    continue
                try:
                    result = fut.result()
                    if result:
                        found.append(result)
                except PermissionError:
                    logger.warning(
                        "Probe bloccato da permessi per dataset=%s. "
                        "Impossibile determinare tabelle del modello automaticamente.",
                        dataset_id,
                    )
                    aborted = True

        if aborted:
            return []

        logger.info(
            "Probe completato: %d/%d tabelle trovate nel modello",
            len(found), len(candidate_names),
        )
        return found


    def trigger_refresh(
        self,
        workspace_id: str,
        dataset_id: str,
        notify_option: str = "MailOnFailure",
    ) -> str:
        """
        POST /groups/{workspaceId}/datasets/{datasetId}/refreshes

        Avvia un refresh asincrono e ritorna il requestId dall'header Location.
        """
        url = f"{PBI_BASE}/groups/{workspace_id}/datasets/{dataset_id}/refreshes"
        body = {"notifyOption": notify_option} if notify_option else {}
        try:
            resp = self._post(url, json_body=body)
        except requests.HTTPError as exc:      # i service principal non possono chiedere la mail di notifica
            if notify_option and exc.response is not None and exc.response.status_code == 400:
                resp = self._post(url, json_body={"notifyOption": "NoNotification"})
            else:
                raise

        # Il requestId è nell'header Location: .../refreshes/{requestId} (o nell'header RequestId)
        location = resp.headers.get("Location", "")
        request_id = location.rsplit("/", 1)[-1] if location else (resp.headers.get("RequestId") or "unknown")
        logger.info(
            "PBI refresh avviato: workspace=%s dataset=%s request_id=%s",
            workspace_id, dataset_id, request_id,
        )
        return request_id

    def wait_for_refresh(
        self,
        workspace_id: str,
        dataset_id: str,
        poll_interval: int = 30,
        timeout: int = 3600,
    ) -> RefreshStatus:
        """
        Polling ogni `poll_interval` secondi fino a completamento o timeout.
        """
        terminal_states = {"Completed", "Failed", "Cancelled", "Unknown"}
        deadline = time.time() + timeout
        attempt = 0

        while time.time() < deadline:
            attempt += 1
            status = self.get_last_refresh_status(workspace_id, dataset_id)
            if status.status in terminal_states:
                logger.info(
                    "PBI refresh terminato: dataset=%s status=%s (poll #%d)",
                    dataset_id, status.status, attempt,
                )
                return status
            logger.debug(
                "PBI refresh in corso: dataset=%s status=%s (poll #%d, attendo %ds)",
                dataset_id, status.status, attempt, poll_interval,
            )
            time.sleep(poll_interval)

        raise TimeoutError(
            f"PBI refresh non completato entro {timeout}s "
            f"per dataset {dataset_id} (ultimi {attempt} poll)"
        )

    def list_gateways(self) -> list:
        try:
            return self._get(f"{PBI_BASE}/gateways").get("value", [])
        except Exception as exc:  # noqa: BLE001  (serve essere admin del gateway)
            logger.debug("gateways: %s", exc)
            return []

    def get_refresh_schedule(self, workspace_id: str, dataset_id: str) -> dict:
        try:
            return self._get(f"{PBI_BASE}/groups/{workspace_id}/datasets/{dataset_id}/refreshSchedule")
        except Exception as exc:  # noqa: BLE001
            logger.debug("refreshSchedule %s: %s", dataset_id, exc)
            return {}

    def verify_connectivity(self) -> bool:
        """Test di connettività: ritorna True se le credenziali sono valide."""
        try:
            workspaces = self.list_workspaces()
            logger.info("Connessione PBI OK: %d workspace accessibili.", len(workspaces))
            return True
        except Exception as exc:
            logger.error("Connessione PBI FALLITA: %s", exc)
            return False
