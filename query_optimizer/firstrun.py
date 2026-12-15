"""v9: prima configurazione (dal Setup o dalla finestra di benvenuto nel browser): server, porta, password, accesso da rete, Power BI."""
from __future__ import annotations


def apply_setup(data: dict) -> list[str]:
    """Applica le scelte e ritorna le righe di esito. Chiavi: server, port, password, phone (bool), pbi_tenant_id, pbi_client_id."""
    from . import config_store as cs
    from .auth import hash_password
    log = []
    upd = {}
    if str(data.get("server", "")).strip():
        upd["server"] = str(data["server"]).strip()
    if str(data.get("port", "")).strip().isdigit():
        upd["port"] = int(data["port"])
    for k in ("pbi_tenant_id", "pbi_client_id"):
        if str(data.get(k, "")).strip():
            upd[k] = str(data[k]).strip()
    if upd.get("pbi_client_id"):
        upd["pbi_enabled"] = True
    pw = str(data.get("password") or "")
    if len(pw) >= 8:
        upd.update(auth_password_hash=hash_password(pw), auth_password="")
        log.append("password impostata")
    if data.get("phone"):
        if len(pw) >= 8 or cs.read_raw(cs.config_path()).get("auth_password_hash"):
            upd["host"] = "0.0.0.0"
            log.append("accesso da rete attivo (0.0.0.0)")
        else:
            log.append("accesso da rete NON attivato: serve una password di almeno 8 caratteri")
    try:
        cs.save(upd)
        log.append("impostazioni salvate: " + ", ".join(k for k in upd if "password" not in k))
    except Exception as e:  # noqa: BLE001
        log.append(f"ERRORE salvataggio: {e}")
    if data.get("phone"):
        try:
            import make_cert
            make_cert.main([])
            log.append("certificato HTTPS creato")
        except Exception as e:  # noqa: BLE001
            log.append(f"certificato non creato: {e}")
    return log
