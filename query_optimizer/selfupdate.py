"""v8.6: aggiornamento da GitHub Releases.

Controlla l'ultima Release del repository (config: update_repo, update_token), confronta con la versione in uso e, se l'utente accetta,
scarica QOA-Setup-<versione>.exe e lo esegue in modo silenzioso sopra l'installazione attuale (il Setup chiude QOA, aggiorna, lo riavvia).
Lo stato (versione saltata, rinvio) sta in data/update_state.json ed è condiviso da dashboard e icona della tray."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import __version__
from .config import ROOT
from .frozen import FROZEN
from .updater import _vkey

API = "https://api.github.com"
_lock = threading.Lock()
_busy = {"phase": "idle", "error": None, "version": None}


def _state_file(cfg=None) -> Path:
    d = ROOT / "data"
    d.mkdir(exist_ok=True)
    return d / "update_state.json"


def _load() -> dict:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save(st: dict) -> None:
    with _lock:
        tmp = _state_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(st), encoding="utf-8")
        os.replace(tmp, _state_file())


def _headers(cfg, accept="application/vnd.github+json") -> dict:
    h = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "QOA-updater"}
    tok = (getattr(cfg, "update_token", "") or "").strip()
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def parse_tag(tag: str) -> str:
    m = re.search(r"\d+(?:\.\d+)*", tag or "")
    return m.group(0) if m else ""


def pick_asset(assets: list[dict]) -> dict | None:
    for a in assets or []:
        if re.fullmatch(r"QOA-Setup-.*\.exe", a.get("name", "")):
            return a
    return None


def fetch_latest(cfg) -> dict:
    """Ultima Release: {version, notes, url, asset:{name,size,api_url,digest}|None}. Solleva RuntimeError con un messaggio comprensibile."""
    import requests
    repo = (getattr(cfg, "update_repo", "") or "").strip()
    if not repo:
        raise RuntimeError("repository non impostato")
    try:
        r = requests.get(f"{API}/repos/{repo}/releases/latest", headers=_headers(cfg), timeout=10)
    except requests.RequestException as e:
        raise RuntimeError(f"GitHub non raggiungibile ({type(e).__name__})") from e
    if r.status_code in (401, 403, 404):
        raise RuntimeError(f"GitHub risponde {r.status_code}: " + ("repository privato o inesistente: serve un token di sola lettura (Impostazioni → Sistema → Aggiornamenti)" if not getattr(cfg, "update_token", "") else "token non valido o senza accesso al repository"))
    r.raise_for_status()
    j = r.json()
    a = pick_asset(j.get("assets"))
    return {"version": parse_tag(j.get("tag_name", "")), "tag": j.get("tag_name"), "notes": (j.get("body") or "")[:800], "url": j.get("html_url"),
            "published": j.get("published_at"),
            "asset": {"name": a["name"], "size": a.get("size"), "api_url": a["url"], "digest": a.get("digest")} if a else None}


def status(cfg, force: bool = False) -> dict:
    """Stato per UI/tray. Interroga GitHub al massimo ogni update_interval_hours (o subito con force)."""
    st = _load()
    enabled = bool(getattr(cfg, "update_check", True)) and bool((getattr(cfg, "update_repo", "") or "").strip())
    every = max(1, int(getattr(cfg, "update_interval_hours", 6) or 6)) * 3600
    if enabled and (force or time.time() - st.get("last_check", 0) > every):
        st["last_check"] = time.time()
        try:
            st["latest"], st["error"] = fetch_latest(cfg), None
        except Exception as e:  # noqa: BLE001
            st["error"] = str(e)
        _save(st)
    latest = st.get("latest") or {}
    lv = latest.get("version") or ""
    available = bool(enabled and lv and _vkey(lv) > _vkey(__version__))
    now = time.time()
    return {"enabled": enabled, "current": __version__, "latest": lv, "available": available, "notes": latest.get("notes", ""), "url": latest.get("url"),
            "installable": bool(FROZEN and latest.get("asset")), "frozen": FROZEN, "error": st.get("error"), "last_check": st.get("last_check"),
            "skipped": bool(available and st.get("skipped") == lv), "snoozed": bool(st.get("snooze_until", 0) > now),
            "show_popup": bool(available and st.get("skipped") != lv and st.get("snooze_until", 0) <= now),
            "phase": _busy["phase"], "install_error": _busy["error"]}


def snooze(hours: float) -> None:
    st = _load()
    st["snooze_until"] = time.time() + hours * 3600
    _save(st)


def skip(version: str) -> None:
    st = _load()
    st["skipped"] = version
    _save(st)


def download(cfg, asset: dict, dest_dir: Path) -> Path:
    import hashlib

    import requests
    dest_dir.mkdir(parents=True, exist_ok=True)
    for old in dest_dir.glob("QOA-Setup-*.exe*"):
        old.unlink(missing_ok=True)
    dest = dest_dir / asset["name"]
    part = dest.with_suffix(".part")
    h = hashlib.sha256()
    with requests.get(asset["api_url"], headers=_headers(cfg, "application/octet-stream"), stream=True, timeout=60, allow_redirects=True) as r:
        r.raise_for_status()
        with open(part, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                h.update(chunk)
    size = part.stat().st_size
    if asset.get("size") and size != asset["size"]:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"download incompleto ({size} di {asset['size']} byte)")
    dg = (asset.get("digest") or "")
    if dg.startswith("sha256:") and dg[7:].lower() != h.hexdigest():
        part.unlink(missing_ok=True)
        raise RuntimeError("il file scaricato non corrisponde alla firma SHA-256 della Release")
    os.replace(part, dest)
    return dest


def install(cfg) -> dict:
    """Scarica il Setup e lo lancia in silenzio. Il Setup chiude QOA, aggiorna i file e lo riavvia da solo."""
    if not FROZEN:
        return {"ok": False, "error": "disponibile solo con QOA.exe: da sorgente aggiorna il codice a mano"}
    if _busy["phase"] in ("downloading", "installing"):
        return {"ok": True, "phase": _busy["phase"]}
    st = _load()
    latest = st.get("latest") or {}
    if not latest.get("asset"):
        return {"ok": False, "error": "la Release non contiene il file QOA-Setup"}
    _busy.update(phase="downloading", error=None, version=latest.get("version"))

    def work():
        try:
            setup = download(cfg, latest["asset"], ROOT / "data" / "updates")
            _busy["phase"] = "installing"
            flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            subprocess.Popen([str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", f"/DIR={ROOT}"],
                             creationflags=flags, close_fds=True)
            time.sleep(60)    # il Setup chiude questo processo prima
            _busy["phase"] = "idle"
        except Exception as e:  # noqa: BLE001
            _busy.update(phase="idle", error=str(e))
    threading.Thread(target=work, daemon=True, name="selfupdate").start()
    return {"ok": True, "phase": "downloading", "version": latest.get("version")}
