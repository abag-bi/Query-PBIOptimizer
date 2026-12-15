"""Read / validate / save config.json (shared by the dashboard settings window and manage.py)."""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import fields as dc_fields
from pathlib import Path

from .config import ROOT, Config
from .settings_schema import FIELDS, SECRETS


def config_path(path: str | None = None) -> Path:
    return Path(path or os.environ.get("QOA_CONFIG", ROOT / "config.json"))


def read_raw(path: Path) -> dict:
    """config.json con i segreti già decifrati (v8.7: su Windows sono salvati cifrati, vedi secretbox)."""
    from .secretbox import decrypt_dict
    from .settings_schema import SECRETS
    return decrypt_dict(json.loads(path.read_text(encoding="utf-8")), SECRETS) if path.exists() else {}


def coerce(key: str, value):
    """Convert a UI/CLI value to the field's type. Raises ValueError with a readable message."""
    f = FIELDS.get(key)
    if f is None:
        raise ValueError(f"impostazione sconosciuta: {key}")
    t = f["type"]
    if t == "bool":
        if isinstance(value, str):
            if value.strip().lower() in ("1", "true", "si", "sì", "yes", "on"):
                return True
            if value.strip().lower() in ("0", "false", "no", "off", ""):
                return False
            raise ValueError(f"{f['label']}: valore sì/no non valido")
        return bool(value)
    if t in ("int", "float"):
        try:
            v = int(value) if t == "int" else float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{f['label']}: numero non valido") from None
        if "min" in f and v < f["min"] or "max" in f and v > f["max"]:
            raise ValueError(f"{f['label']}: deve essere tra {f.get('min', '-∞')} e {f.get('max', '∞')}")
        return v
    if t == "choice":
        if value not in f["choices"]:
            raise ValueError(f"{f['label']}: scegli tra {', '.join(c or '(vuoto)' for c in f['choices'])}")
        return value
    if t == "list":
        if isinstance(value, list):
            return [str(x).strip() for x in value if str(x).strip()]
        return [x.strip() for x in str(value).replace(",", "\n").splitlines() if x.strip()]
    if t == "json":
        if isinstance(value, str):
            try:
                value = json.loads(value or "[]")
            except json.JSONDecodeError as e:
                raise ValueError(f"{f['label']}: JSON non valido ({e.msg})") from None
        if not isinstance(value, (list, dict)):
            raise ValueError(f"{f['label']}: JSON non valido (lista o oggetto)")
        return value
    return str(value if value is not None else "").strip()


def validate(merged: dict) -> None:
    """Cross-field rules. `merged` is the full effective config as a dict."""
    host = merged.get("host", "127.0.0.1")
    has_auth = bool(merged.get("auth_password") or merged.get("auth_password_hash") or merged.get("auth_token") or merged.get("auth_ldap_server"))
    if host not in ("127.0.0.1", "localhost", "::1") and not has_auth:
        raise ValueError("Con un indirizzo di ascolto diverso da 127.0.0.1 serve prima una password (sezione Password).")
    for r in (merged.get("auth_ldap_groups") or {}):
        if r not in ("viewer", "operator", "admin"):
            raise ValueError(f"Gruppi AD: ruolo sconosciuto «{r}» (usa viewer, operator, admin).")
    if merged.get("auth_ldap_server") and not str(merged["auth_ldap_server"]).lower().startswith(("ldap://", "ldaps://")):
        raise ValueError("Server Active Directory: l'indirizzo deve iniziare con ldap:// o ldaps://.")
    from .slack import validate_settings
    validate_settings(merged)
    if merged.get("history_backend") == "sqlserver":
        import re
        if not re.match(r"^[A-Za-z0-9_]+$", merged.get("history_sql_database") or ""):
            raise ValueError("Storico: nome del database non valido (solo lettere, numeri e _).")
        if merged.get("history_sql_auth") == "sql" and not (merged.get("history_sql_user") and merged.get("history_sql_password")):
            raise ValueError("Storico: con l'autenticazione SQL servono utente e password.")
    if bool(merged.get("ssl_certfile")) != bool(merged.get("ssl_keyfile")):
        raise ValueError("HTTPS: servono sia il certificato sia la chiave privata (oppure nessuno dei due).")
    if merged.get("blocking_critical_sec", 120) <= merged.get("blocking_warn_sec", 30):
        raise ValueError("Blocco: la soglia critica deve essere maggiore di quella di avviso.")
    if merged.get("log_crit_pct", 95) <= merged.get("log_warn_pct", 85):
        raise ValueError("Log transazioni: la soglia critica deve essere maggiore di quella di avviso.")


def save(updates: dict, path: Path | None = None) -> dict:
    """Merge `updates` (already coerced) into config.json atomically, keeping one .bak. Returns the new raw dict."""
    p = path or config_path()
    raw = read_raw(p)
    names = {f.name for f in dc_fields(Config)}
    new = {**raw, **{k: v for k, v in updates.items() if k in names}}
    validate({**Config().__dict__, **new})
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        shutil.copy2(p, p.with_suffix(".json.bak"))
    tmp = p.with_suffix(".json.tmp")
    from .secretbox import encrypt_dict
    from .settings_schema import SECRETS
    tmp.write_text(json.dumps(encrypt_dict(new, SECRETS), indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return new


def public_values(cfg: Config) -> dict:
    """Current values for the UI; secrets are never sent, only whether they are set."""
    out = {}
    for k, f in FIELDS.items():
        v = getattr(cfg, k)
        out[k] = {"set": bool(v)} if f["type"] == "secret" else v
    return out


def password_state(cfg: Config) -> dict:
    return {"password": bool(cfg.auth_password or cfg.auth_password_hash), "token": bool(cfg.auth_token)}


def secret_keys() -> tuple:
    return SECRETS
