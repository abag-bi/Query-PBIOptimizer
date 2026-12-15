"""Autenticazione Power BI per QOA (lato server, perché il monitor gira come servizio).

* service_principal: client credentials (tenant + client id + secret), come nel PBI Manager.
* delegated: account Microsoft con *device code*: la pagina Power BI mostra un codice da inserire su
  microsoft.com/devicelogin; il token (e il refresh token) restano nella cache MSAL in data/pbi_msal_cache.json,
  quindi il login si rifà solo quando scade il refresh token (di solito 90 giorni di inattività).
  Il login interattivo con browser del PBI Manager non è possibile da un servizio senza desktop.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

log = logging.getLogger("qoa.pbi.auth")

SCOPES = [
    "https://analysis.windows.net/powerbi/api/Dataset.Read.All",
    "https://analysis.windows.net/powerbi/api/Dataset.ReadWrite.All",
    "https://analysis.windows.net/powerbi/api/Workspace.Read.All",
    "https://analysis.windows.net/powerbi/api/Report.Read.All",
]


class DelegatedAuth:
    def __init__(self, client_id: str, tenant: str, cache_file: Path):
        import msal  # dipendenza opzionale: pip install msal
        self.client_id, self.cache_file = client_id, Path(cache_file)
        self._cache = msal.SerializableTokenCache()
        if self.cache_file.exists():
            try:
                self._cache.deserialize(self.cache_file.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001  (cache corrotta: verrà riscritta al login)
                pass
        self._app = msal.PublicClientApplication(client_id=client_id, authority=f"https://login.microsoftonline.com/{tenant or 'organizations'}",
                                                 token_cache=self._cache)
        self._lock = threading.Lock()
        self.flow: dict | None = None        # device flow in corso (per la UI)
        self.flow_error: str | None = None
        self.last_error: str | None = None   # motivo per cui il rinnovo silenzioso del token è fallito

    def _save(self) -> None:
        if self._cache.has_state_changed:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            self.cache_file.write_text(self._cache.serialize(), encoding="utf-8")

    def token(self) -> str | None:
        with self._lock:
            accounts = self._app.get_accounts()
            if not accounts:
                return None
            res = self._app.acquire_token_silent(SCOPES, account=accounts[0])
            self._save()
            if res and res.get("access_token"):
                self.last_error = None
                return res["access_token"]
            # l'account c'è ma Microsoft non rinnova il token (sessione scaduta, MFA richiesta, password cambiata, accesso condizionale...)
            self.last_error = (res or {}).get("error_description") or (res or {}).get("error") or "il refresh token non è più valido"
            self.last_error = str(self.last_error).split("\n")[0][:300]
            return None

    get_token_silent = token      # nome usato dal client (compatibile col PBI Manager)

    def account(self) -> str | None:
        acc = self._app.get_accounts()
        return acc[0].get("username") if acc else None

    def start_device_flow(self) -> dict:
        flow = self._app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            desc = flow.get("error_description") or flow.get("error") or "errore sconosciuto"
            if "AADSTS65002" in desc or "AADSTS7000218" in desc:
                desc += ("\nServe un'app Entra ID di tipo public client: App registrations → New registration → "
                         "Authentication → 'Allow public client flows' = Sì; API permissions → Power BI Service → Delegated.")
            if "AADSTS50059" in desc or "AADSTS90002" in desc or "AADSTS700016" in desc:
                desc += ("\nManca il Tenant ID (l'app Entra è single-tenant). Impostazioni → Power BI → Tenant ID: incolla "
                         "'Directory (tenant) ID' dalla pagina Panoramica dell'app in Entra ID, salva e riprova «Accedi».")
            raise RuntimeError(desc)
        self.flow, self.flow_error = flow, None

        def wait():
            try:
                res = self._app.acquire_token_by_device_flow(flow)   # blocca finché l'utente completa (o scade il codice)
                with self._lock:
                    self._save()
                if "access_token" not in res:
                    self.flow_error = res.get("error_description") or res.get("error") or "login non completato"
                    if "AADSTS50059" in self.flow_error:
                        self.flow_error += " — Manca il Tenant ID: Impostazioni → Power BI → Tenant ID (Directory ID dell'app in Entra)."
            except Exception as e:  # noqa: BLE001
                self.flow_error = str(e)
            finally:
                self.flow = None
        threading.Thread(target=wait, daemon=True, name="pbi-device-flow").start()
        return {"user_code": flow["user_code"], "verification_uri": flow.get("verification_uri", "https://microsoft.com/devicelogin"),
                "message": flow.get("message", ""), "expires_at": flow.get("expires_at", time.time() + 900)}

    def logout(self) -> None:
        with self._lock:
            for a in self._app.get_accounts():
                self._app.remove_account(a)
            self._save()


def make_client(cfg, data_dir: Path, cache: dict):
    """Ritorna (client | None, stato) secondo la configurazione. `cache` conserva l'oggetto DelegatedAuth tra le chiamate."""
    from .client import PowerBIClient
    mode = (cfg.pbi_auth_mode or "delegated").lower()
    if mode == "service_principal":
        if not (cfg.pbi_tenant_id and cfg.pbi_client_id and cfg.pbi_client_secret):
            return None, {"mode": mode, "ok": False, "why": "Servono Tenant ID, Client ID e Client secret (Impostazioni → Power BI)."}
        key = ("sp", cfg.pbi_tenant_id, cfg.pbi_client_id, cfg.pbi_client_secret)
        if cache.get("key") != key:
            cache.clear()
            cache.update(key=key, client=PowerBIClient.from_service_principal(cfg.pbi_tenant_id, cfg.pbi_client_id, cfg.pbi_client_secret, parallel=cfg.pbi_parallel))
        return cache["client"], {"mode": mode, "ok": True, "account": f"app {cfg.pbi_client_id[:8]}…"}
    if not cfg.pbi_client_id:
        return None, {"mode": mode, "ok": False, "why": "Manca il Client ID dell'app Entra ID (Impostazioni → Power BI)."}
    key = ("del", cfg.pbi_tenant_id, cfg.pbi_client_id)
    if cache.get("key") != key:
        try:
            auth = DelegatedAuth(cfg.pbi_client_id, cfg.pbi_tenant_id, data_dir / "pbi_msal_cache.json")
        except ImportError:
            return None, {"mode": mode, "ok": False, "why": "Libreria msal non installata: .venv\\Scripts\\pip install msal"}
        cache.clear()
        cache.update(key=key, auth=auth, client=PowerBIClient.from_delegated_auth(auth, parallel=cfg.pbi_parallel))
    auth = cache["auth"]
    acc = auth.account()
    if acc and cache["client"] is not None:
        getattr(auth, "token", lambda: None)()      # prova il rinnovo ora: così lo stato dice la verità invece di «connesso» con token scaduto
    last_err = getattr(auth, "last_error", None)
    expired = bool(acc and last_err)
    st = {"mode": mode, "ok": bool(acc) and not expired, "expired": expired, "reason": last_err if expired else None, "account": acc, "flow": bool(auth.flow), "flow_error": auth.flow_error}
    if not acc:
        st["why"] = "Accesso non ancora fatto: premi «Accedi con Microsoft»."
    elif expired:
        st["why"] = f"La sessione Microsoft è scaduta ({last_err}). Premi «Accedi con Microsoft» per rinnovarla."
    return (cache["client"] if acc and not expired else None), st
