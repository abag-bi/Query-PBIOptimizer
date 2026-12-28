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
# v9.8: avanzamento del download, letto dalla finestra di aggiornamento (barra con percentuale, velocità e tempo rimasto)
_dl = {"done": 0, "total": 0, "started": 0.0, "bps": 0.0, "active": False}


def _state_file(cfg=None) -> Path:
    d = ROOT / "data"
    d.mkdir(exist_ok=True)
    return d / "update_state.json"


def _load() -> dict:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def cached_state() -> dict:
    """What the last update check saved, without any network call."""
    return _load()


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
        raise RuntimeError(f"GitHub risponde {r.status_code}: " + ("repository privato o inesistente: serve un token di sola lettura (Impostazioni → Aggiornamenti)" if not getattr(cfg, "update_token", "") else "token non valido o senza accesso al repository"))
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
            "show_popup": bool(available and st.get("skipped") != lv and st.get("snooze_until", 0) <= now
                               and not (st.get("prompted_version") == lv and now - st.get("prompted_at", 0) < 3600)),
            "phase": _busy["phase"], "install_error": _busy["error"], "published": latest.get("published"),
            "size": (latest.get("asset") or {}).get("size"), "downloaded": _downloaded(latest.get("asset")),
            "download": {"done": _dl["done"], "total": _dl["total"], "bps": round(_dl["bps"]), "active": _dl["active"]},
            "typical_seconds": _typical_seconds(st),
            "last_result": (st.get("last_result") if st.get("last_result") and not st["last_result"].get("acked") else None)}


def _ulog(rootp: Path, msg: str) -> None:
    """data/updates/update.log: cosa fa l'aggiornamento e quanto ci mette (per capire un errore o una lentezza)."""
    try:
        d = rootp / "data" / "updates"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "update.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def _qoa_running() -> bool:
    if os.name != "nt":
        return False
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq QOA.exe", "/NH"], capture_output=True, text=True)
    return "qoa.exe" in (r.stdout or "").lower()


def _stop_qoa(rootp: Path, wait: float = 15) -> None:
    """Chiude subito tutti i QOA.exe (icona e monitor). Il guardiano gira come QOA.prev.exe e non viene toccato.
    Senza questo il Setup aspetta ~30 s che Windows chiuda «con garbo» un'app senza finestre."""
    if os.name != "nt":
        return
    subprocess.run(["schtasks", "/end", "/tn", "QueryOptimizerMonitor"], capture_output=True)
    subprocess.run(["taskkill", "/F", "/IM", "QOA.exe"], capture_output=True)
    t0 = time.time()
    while _qoa_running() and time.time() - t0 < wait:
        time.sleep(0.3)


def run_update(setup: str, expected: str, root: str, previous: str, wait_start: int = 120) -> dict:
    """v9.2.1, gira da QOA.prev.exe: chiude QOA, esegue il Setup in silenzio, aspetta che la nuova versione risponda;
    se non risponde rimette la precedente. Tutto con un ambiente pulito (vedi frozen.clean_env)."""
    from .frozen import clean_env
    rootp = Path(root)
    os.environ["QOA_CONFIG"] = str(rootp / "config.json")
    upd = rootp / "data" / "updates"
    t0 = time.time()
    _ulog(rootp, f"aggiornamento {previous} -> {expected}: chiudo QOA")
    from .selfcheck import write_stop_marker
    write_stop_marker(rootp / "data", "aggiornamento")
    _stop_qoa(rootp)
    t1 = time.time()
    _ulog(rootp, f"QOA chiuso in {t1 - t0:.1f} s, avvio il Setup")
    try:
        rc = subprocess.run([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", f"/DIR={rootp}",
                             f"/LOG={upd / 'setup.log'}"], env=clean_env(), timeout=900).returncode
    except Exception as e:  # noqa: BLE001
        rc = f"{type(e).__name__}: {e}"
    t2 = time.time()
    _ulog(rootp, f"Setup finito in {t2 - t1:.1f} s (codice {rc})")
    return _verify(rootp, expected, previous, wait_start if rc == 0 else 0, {"t_stop": round(t1 - t0, 1), "t_setup": round(t2 - t1, 1), "setup_rc": rc})


def guard(setup_pid: int, expected: str, root: str, previous: str, wait_setup: int = 900, wait_start: int = 180) -> dict:
    """Compatibilità (aggiornamenti lanciati da versioni <= 9.2.0): aspetta il Setup già avviato, poi verifica."""
    from .frozen import pid_alive
    rootp = Path(root)
    os.environ["QOA_CONFIG"] = str(rootp / "config.json")
    t0 = time.time()
    while pid_alive(setup_pid) and time.time() - t0 < wait_setup:
        time.sleep(0.5)
    return _verify(rootp, expected, previous, wait_start, {"t_setup": round(time.time() - t0, 1)})


def _verify(rootp: Path, expected: str, previous: str, wait_start: int, extra: dict) -> dict:
    import shutil
    t0 = time.time()
    started = False
    ok, seen = False, ""
    while time.time() - t0 < wait_start:
        ok, seen = _wait_version(expected, min(10, wait_start - (time.time() - t0)))
        if ok:
            break
        if not started and os.name == "nt" and not _qoa_running():    # il Setup non l'ha riavviato: lo avvio io
            started = True
            _ulog(rootp, "QOA non è ripartito dopo il Setup: lo avvio")
            try:
                _restart(rootp)
            except OSError as e:      # v9.5: exe rovinato: prima il guardiano si fermava qui senza rimettere la versione precedente
                _ulog(rootp, f"la nuova QOA.exe non si avvia ({e}): rimetto subito la precedente")
                break
    res = {"ts": time.time(), "version": expected, "ok": ok, "seen": seen, **extra, "t_start": round(time.time() - t0, 1)}
    _ulog(rootp, f"nuova versione {'pronta' if ok else 'NON partita'} dopo {res['t_start']} s" + (f" (risponde la {seen})" if seen and not ok else ""))
    if not ok:
        logtxt = ""
        try:
            logtxt = (rootp / "data" / "updates" / "setup.log").read_text(encoding="utf-8", errors="replace")[-600:]
        except OSError:
            pass
        restored = False
        try:
            prev = rootp / "data" / "updates" / "QOA.prev.exe"
            if prev.exists() and seen != previous:
                _stop_qoa(rootp)
                shutil.copy2(prev, rootp / "QOA.exe")
                restored = True
            _restart(rootp)
        except Exception as e:  # noqa: BLE001
            logtxt += f"\nripristino non riuscito: {e}"
        _ulog(rootp, "rimessa la versione precedente" if restored else "versione precedente non rimessa")
        res.update(error=("la nuova versione non è partita" + (f" (risponde la {seen})" if seen else "")), restored=restored, log=logtxt)
    st = _load_at(rootp)
    st["last_result"] = res
    _save_at(rootp, st)
    return res


def _wait_version(expected: str, seconds: float) -> tuple[bool, str]:
    from .config import load_config
    from .localurl import base, urlopen
    seen = ""
    t0 = time.time()
    while time.time() - t0 < seconds:
        try:
            cfg = load_config()
            seen = json.loads(urlopen(base(cfg) + "/api/health", timeout=2).read()).get("version", "")
            if seen == expected:
                return True, seen
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    return False, seen


def _restart(rootp: Path) -> None:
    from .frozen import clean_env
    flags = (0x08000000 | 0x00000200) if os.name == "nt" else 0
    if os.name == "nt" and subprocess.run(["schtasks", "/query", "/tn", "QueryOptimizerMonitor"], capture_output=True).returncode == 0:
        subprocess.run(["schtasks", "/run", "/tn", "QueryOptimizerMonitor"], capture_output=True)
    else:
        subprocess.Popen([str(rootp / "QOA.exe"), "--no-browser"], cwd=str(rootp), creationflags=flags, close_fds=True, env=clean_env())


def _load_at(rootp: Path) -> dict:
    try:
        return json.loads((rootp / "data" / "update_state.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_at(rootp: Path, st: dict) -> None:
    (rootp / "data").mkdir(exist_ok=True)
    tmp = rootp / "data" / "update_state.tmp"
    tmp.write_text(json.dumps(st), encoding="utf-8")
    os.replace(tmp, rootp / "data" / "update_state.json")


def ack_result() -> None:
    st = _load()
    if st.get("last_result"):
        st["last_result"]["acked"] = True
        _save(st)


def _first_line(notes: str) -> str:
    for ln in (notes or "").splitlines():
        ln = ln.strip()
        if ln.startswith("#"):      # titoli della Release: meglio la prima novità vera
            continue
        ln = ln.lstrip("*-• ").strip()
        if ln:
            return ln[:160]
    return ""


def push_new_version(cfg, db, push) -> dict | None:
    """v9.2: una notifica push per ogni nuova versione (telefoni e browser iscritti). Non per una versione saltata
    né mentre l'avviso è rinviato; ignora la soglia di gravità ma rispetta «Non avvisarmi per» del dispositivo.
    Ricorda la versione notificata nel database dell'istanza (con più server ognuna avvisa i propri iscritti)."""
    if push is None or not getattr(cfg, "update_push", True) or not push.available:
        return None
    s = status(cfg)
    lv = s.get("latest") or ""
    if not s.get("available") or s.get("skipped") or s.get("snoozed") or db.get_kv("update_pushed") == lv:
        return None
    first = _first_line(s.get("notes", ""))
    payload = {"title": f"QOA {lv} disponibile", "tag": "qoa-update", "kind": "update", "severity": "info",
               "body": f"Stai usando la {s.get('current')}." + (f" Novità: {first.rstrip('.')}." if first else "")
               + (" Apri QOA per installarla." if s.get("installable") else " Scaricala dalla pagina della Release."),
               "url": "/sql?aggiorna=1", "murl": "/m/"}
    res = push.send(payload, lambda sub: not push._muted(sub, "update"))
    if res.get("sent"):
        db.set_kv("update_pushed", lv)
        db.audit("monitor", "update_push", None, {"version": lv, "sent": res["sent"]})
    return res


def start_push_watch(cfg, db, push, stop: threading.Event, every_sec: int = 1800) -> threading.Thread:
    """Push e download anticipato della nuova versione. Controlla ogni mezz'ora (GitHub viene interrogato solo ogni update_interval_hours, vedi status)."""
    def run():
        if stop.wait(60):          # lascia partire prima il resto
            return
        while True:
            try:
                push_new_version(cfg, db, push)
            except Exception:  # noqa: BLE001
                pass
            try:
                prefetch(cfg)
            except Exception:  # noqa: BLE001
                pass
            if stop.wait(every_sec):
                return
    t = threading.Thread(target=run, name="qoa-update-push", daemon=True)
    t.start()
    return t


def mark_prompted(version: str) -> None:
    """Chi mostra il popup (dashboard o icona) lo segna: per un'ora l'altro non lo ripete."""
    st = _load()
    st["prompted_version"], st["prompted_at"] = version, time.time()
    _save(st)


def snooze(hours: float) -> None:
    st = _load()
    st["snooze_until"] = time.time() + hours * 3600
    _save(st)


def skip(version: str) -> None:
    st = _load()
    st["skipped"] = version
    _save(st)


def _typical_seconds(st: dict) -> int:
    """Durata dell'ultimo aggiornamento riuscito su questo PC (chiusura + Setup + riavvio), per la percentuale stimata. Senza storia: 60 s."""
    lr = st.get("last_result") or {}
    t = sum(float(lr.get(k) or 0) for k in ("t_stop", "t_setup", "t_start")) if lr.get("ok") else 0
    return int(max(15, min(t, 600))) if t else 60


def _downloaded(asset: dict | None) -> bool:
    """Controllo veloce (solo dimensione, senza SHA-256) per dire nella finestra «già scaricato»."""
    try:
        if not asset or not asset.get("size"):
            return False
        f = ROOT / "data" / "updates" / asset["name"]
        return f.exists() and f.stat().st_size == asset["size"]
    except (OSError, KeyError):
        return False


def _ready(dest: Path, asset: dict) -> bool:
    import hashlib
    try:
        if not dest.exists() or (asset.get("size") and dest.stat().st_size != asset["size"]):
            return False
        dg = (asset.get("digest") or "")
        if not dg.startswith("sha256:"):
            return bool(asset.get("size"))
        h = hashlib.sha256()
        with open(dest, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return dg[7:].lower() == h.hexdigest()
    except OSError:
        return False


def prefetch(cfg) -> bool:
    """v9.2.1: scarica il Setup in anticipo appena esce una nuova versione, così «Installa ora» parte subito."""
    if not FROZEN or _busy["phase"] != "idle":
        return False
    s = status(cfg)
    latest = (_load().get("latest") or {})
    if not s.get("available") or s.get("skipped") or not latest.get("asset"):
        return False
    download(cfg, latest["asset"], ROOT / "data" / "updates")
    return True


def download(cfg, asset: dict, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / asset["name"]
    if _ready(dest, asset):          # v9.2.1: già scaricato (in anticipo o da un tentativo precedente): niente attesa
        return dest
    lock = dest_dir / "download.lock"      # con più server (multi) scarica una sola istanza alla volta
    t0 = time.time()
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 600:
                    lock.unlink(missing_ok=True)
                    continue
            except OSError:
                continue
            if time.time() - t0 > 300:
                raise RuntimeError("un altro download dell'aggiornamento è in corso")
            time.sleep(1)
    try:
        if _ready(dest, asset):
            return dest
        return _download(cfg, asset, dest_dir, dest)
    finally:
        lock.unlink(missing_ok=True)


def _download(cfg, asset: dict, dest_dir: Path, dest: Path) -> Path:
    import hashlib

    import requests
    for old in dest_dir.glob("QOA-Setup-*.exe*"):
        old.unlink(missing_ok=True)
    part = dest.with_suffix(".part")
    h = hashlib.sha256()
    _dl.update(done=0, total=int(asset.get("size") or 0), started=time.time(), bps=0.0, active=True)
    try:
        with requests.get(asset["api_url"], headers=_headers(cfg, "application/octet-stream"), stream=True, timeout=60, allow_redirects=True) as r:
            r.raise_for_status()
            if not _dl["total"]:
                _dl["total"] = int(r.headers.get("Content-Length") or 0)
            with open(part, "wb") as f:
                for chunk in r.iter_content(256 << 10):
                    f.write(chunk)
                    h.update(chunk)
                    _dl["done"] += len(chunk)
                    el = time.time() - _dl["started"]
                    if el > 0.5:
                        _dl["bps"] = _dl["done"] / el
    finally:
        _dl["active"] = False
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
            import shutil
            upd = ROOT / "data" / "updates"
            setup = download(cfg, latest["asset"], upd)
            _busy["phase"] = "installing"
            prev = upd / "QOA.prev.exe"           # copia della versione attuale: il guardiano la rimette se la nuova non parte
            shutil.copy2(sys.executable, prev)
            flags = (0x08000000 | 0x00000200) if os.name == "nt" else 0   # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            # v9.2.1: il guardiano (copia della versione attuale) chiude QOA, esegue il Setup e controlla la nuova versione.
            # Ambiente pulito: altrimenti il Setup e la nuova versione ereditano le variabili di PyInstaller di questo processo.
            from .frozen import clean_env
            subprocess.Popen([str(prev), "update-run", str(setup), str(latest.get("version")), str(ROOT), __version__],
                             creationflags=flags, close_fds=True, cwd=str(upd), env=clean_env())
            time.sleep(60)    # il Setup chiude questo processo prima
            _busy["phase"] = "idle"
        except Exception as e:  # noqa: BLE001
            _busy.update(phase="idle", error=str(e))
    threading.Thread(target=work, daemon=True, name="selfupdate").start()
    return {"ok": True, "phase": "downloading", "version": latest.get("version")}
