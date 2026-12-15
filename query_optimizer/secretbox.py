"""v8.7: segreti di config.json cifrati con la protezione dati di Windows (DPAPI, ambito macchina).

Su Windows i valori segreti (password, token, client secret...) vengono scritti come "dpapi:<base64>": chi copia config.json su un
altro PC non li può leggere. Ambito macchina: li decifra qualunque processo di QOA su questo PC (icona, servizio, altro utente).
Su altri sistemi, o se DPAPI non è disponibile, restano in chiaro come prima. I valori in chiaro già presenti si leggono senza problemi."""
from __future__ import annotations

import base64
import logging
import sys

PREFIX = "dpapi:"
log = logging.getLogger(__name__)
_ENTROPY = b"QOA-config-v1"


def available() -> bool:
    return sys.platform == "win32"


def _blob(data: bytes):
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    return BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf, BLOB


def _call(fn_name: str, data: bytes) -> bytes:
    import ctypes
    inp, _keep, BLOB = _blob(data)
    ent, _keep2, _ = _blob(_ENTROPY)
    out = BLOB()
    fn = getattr(ctypes.windll.crypt32, fn_name)
    flags = 0x4 | 0x1          # CRYPTPROTECT_LOCAL_MACHINE | CRYPTPROTECT_UI_FORBIDDEN
    if fn_name == "CryptProtectData":
        ok = fn(ctypes.byref(inp), "QOA", ctypes.byref(ent), None, None, flags, ctypes.byref(out))
    else:
        ok = fn(ctypes.byref(inp), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out))
    if not ok:
        raise OSError(ctypes.GetLastError(), fn_name + " fallita")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(value):
    if not isinstance(value, str) or not value or value.startswith(PREFIX) or not available():
        return value
    try:
        return PREFIX + base64.b64encode(_call("CryptProtectData", value.encode("utf-8"))).decode("ascii")
    except Exception as e:  # noqa: BLE001  (meglio in chiaro che perso)
        log.warning("DPAPI non disponibile, segreto salvato in chiaro: %s", e)
        return value


def unprotect(value):
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return value
    if not available():
        log.error("config.json contiene un segreto cifrato con Windows: su questo sistema non si può leggere")
        return ""
    try:
        return _call("CryptUnprotectData", base64.b64decode(value[len(PREFIX):])).decode("utf-8")
    except Exception as e:  # noqa: BLE001
        log.error("Segreto cifrato non leggibile (config.json copiato da un altro PC?): %s. Reimpostalo nelle Impostazioni.", e)
        return ""


def decrypt_dict(d: dict, keys) -> dict:
    return {k: (unprotect(v) if k in keys else v) for k, v in d.items()}


def encrypt_dict(d: dict, keys) -> dict:
    return {k: (protect(v) if k in keys else v) for k, v in d.items()}
