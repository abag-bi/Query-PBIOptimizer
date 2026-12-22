"""v9.5: prova il Setup su un Windows vero (GitHub Actions) PRIMA di pubblicare la Release.

    python tests/windows/check_setup.py dist/QOA-Setup-9.5.0.exe [QOA-Setup-9.3.0.exe]

1. installazione da zero in una cartella vuota: QOA parte da solo, risponde e non lascia finestre aperte;
2. aggiornamento dalla versione precedente (secondo argomento) con lo stesso comando usato da QOA: la nuova risponde,
   impostazioni e dati restano;
3. ripristino: un Setup che installa una QOA.exe rovinata, e uno con una QOA.exe che si chiude subito. In tutti e due i casi
   deve tornare a rispondere la versione di prima.

Chiude tutti i QOA.exe del computer e li installa in cartelle temporanee: da lanciare solo su una macchina di prova."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
STARTS = 12
SILENT = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]


def step(msg: str) -> None:
    print(f"\n=== {msg}", flush=True)


def version_of(setup: Path) -> str:
    return re.search(r"QOA-Setup-(\d+(?:\.\d+)+)\.exe$", setup.name).group(1)


def health(port: int) -> dict:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
            return json.loads(r.read())
    except Exception:  # noqa: BLE001
        return {}


def wait_version(port: int, version: str, seconds: int = 120) -> None:
    t0, seen = time.time(), ""
    while time.time() - t0 < seconds:
        seen = health(port).get("version", "")
        if seen == version:
            print(f"risponde la {version} dopo {time.time() - t0:.0f} s", flush=True)
            return
        time.sleep(1)
    raise AssertionError(f"sulla porta {port} attesa la {version}, risponde: {seen or 'nessuno'}")


def stop_qoa() -> None:
    subprocess.run(["taskkill", "/F", "/IM", "QOA.exe"], capture_output=True)
    time.sleep(2)


def visible_windows() -> list[str]:
    """Titoli delle finestre visibili dei processi QOA.exe (la console deve restare nascosta)."""
    import ctypes
    from ctypes import wintypes
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq QOA.exe", "/FO", "CSV", "/NH"], capture_output=True, text=True).stdout
    pids = {int(m) for m in re.findall(r'^"QOA\.exe","(\d+)"', out, re.M | re.I)}
    assert pids, "nessun processo QOA.exe"
    u, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and u.IsWindowVisible(hwnd):
            b = ctypes.create_unicode_buffer(200)
            u.GetWindowTextW(hwnd, b, 200)
            found.append(b.value or "(senza titolo)")
        return True
    u.EnumWindows(each, 0)
    return found


def console_hosts() -> list[str]:
    """Console aperte da QOA: ogni console ha un conhost.exe/OpenConsole.exe figlio. Su questa macchina una console può restare
    nascosta, ma con Windows Terminal (predefinito in Windows 11) si vedrebbe come finestra vuota: non deve proprio esserci."""
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name | ConvertTo-Json -Compress"],
                         capture_output=True, text=True).stdout
    ps = json.loads(out)
    qoa = {p["ProcessId"] for p in ps if p["Name"].lower() == "qoa.exe"}
    assert qoa, "nessun processo QOA.exe"
    return [p["Name"] for p in ps if p["ParentProcessId"] in qoa and p["Name"].lower() in ("conhost.exe", "openconsole.exe", "windowsterminal.exe")]


def check_commands(exe: Path) -> None:
    """Senza console i comandi devono comunque leggere e scrivere quando sono collegati a un altro programma."""
    data = exe.read_bytes()[:4096]
    pe = int.from_bytes(data[60:64], "little")
    assert int.from_bytes(data[pe + 92:pe + 94], "little") == 2, "QOA.exe è ancora un programma da console"
    r = subprocess.run([str(exe), "help"], capture_output=True, timeout=60)
    assert r.returncode == 0 and "QOA.exe password" in r.stdout.decode("utf-8"), r
    r = subprocess.run([str(exe), "set", "blocking_warn_sec=xx"], capture_output=True, timeout=60)
    assert r.returncode == 1 and "numero non valido" in r.stdout.decode("utf-8"), r
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "prova", "version": "1"}}}
    p = subprocess.Popen([str(exe), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env={**os.environ, "QOA_CONFIG": str(exe.parent / "config.json"), "QOA_MCP_COLLECTOR": "0"})
    killer = threading.Timer(60, p.kill)
    killer.start()
    try:
        p.stdin.write((json.dumps(init) + "\n").encode())
        p.stdin.flush()
        line = p.stdout.readline()
        assert b'"result"' in line, (line, p.stderr.read(2000) if not line else b"")
    finally:
        killer.cancel()
        p.kill()
    print("comandi e server MCP rispondono")


def run_setup(setup: Path, root: Path, log: Path) -> None:
    rc = subprocess.run([str(setup), *SILENT, "/TASKS=manual", f"/DIR={root}", f"/LOG={log}"], timeout=600).returncode
    assert rc == 0, f"il Setup {setup.name} è finito con codice {rc}"


def demo_root(base: Path, name: str, port: int) -> Path:
    """Cartella con le impostazioni già pronte (dati finti), come su un PC dove QOA è già stato configurato."""
    root = base / name
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"demo": True, "port": port, "blocking_warn_sec": 47}), encoding="utf-8")
    return root


def update(root: Path, setup: Path, new: str, previous: str) -> dict:
    """Stesso comando di selfupdate.install: una copia della versione attuale fa da guardiano."""
    upd = root / "data" / "updates"
    upd.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / "QOA.exe", upd / "QOA.prev.exe")
    subprocess.run([str(upd / "QOA.prev.exe"), "update-run", str(setup), new, str(root), previous], cwd=upd, timeout=900)
    return json.loads((root / "data" / "update_state.json").read_text(encoding="utf-8"))["last_result"]


def broken_setup(base: Path, name: str, exe: bytes) -> Path:
    """Setup vero, compilato con lo stesso QOA.iss, che contiene una QOA.exe che non funziona."""
    src = base / name
    (src / "installer").mkdir(parents=True)
    shutil.copy2(REPO / "installer" / "QOA.iss", src / "installer")
    for f in ("config.example.json", "servers.example.json"):
        shutil.copy2(REPO / f, src)
    (src / "QOA.exe").write_bytes(exe)
    iscc = shutil.which("ISCC") or str(Path(os.environ["ProgramFiles(x86)"]) / "Inno Setup 6" / "ISCC.exe")
    subprocess.run([iscc, "/Q", "/DAppVersion=99.0.0", str(src / "installer" / "QOA.iss")], check=True)
    return src / "dist" / "QOA-Setup-99.0.0.exe"


def check_install(base: Path, setup: Path, version: str) -> None:
    root = base / "nuova"
    run_setup(setup, root, base / "nuova-setup.log")
    assert (root / "config.json").exists(), "manca config.json"
    port = json.loads((root / "config.json").read_text(encoding="utf-8")).get("port", 8765)
    wait_version(port, version)
    time.sleep(3)
    assert not visible_windows(), f"finestre visibili: {visible_windows()}"
    assert not console_hosts(), f"console aperte: {console_hosts()}"
    print("nessuna finestra di console aperta")
    check_commands(root / "QOA.exe")
    step(f"{STARTS} avvii di seguito")          # un avvio che riesce solo qualche volta non deve passare
    for _ in range(STARTS):
        stop_qoa()
        subprocess.Popen([str(root / "QOA.exe"), "--no-browser"], cwd=root, creationflags=0x8 | 0x200, close_fds=True)
        wait_version(port, version)
    stop_qoa()
    log = (root / "data" / "tray.log").read_text(encoding="utf-8")
    assert "senza icona" not in log, "l'icona vicino all'orologio si chiude da sola"


def check_update(base: Path, old: Path, setup: Path, version: str) -> None:
    import winreg
    # la macchina di prova ha un profilo appena creato, senza la chiave Run: fino alla 9.3.0 QOA in quel caso si chiudeva
    # (corretto nella 9.5). Su un PC in uso la chiave c'è: la creo solo per poter partire dalla versione vecchia.
    winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run").Close()
    prev, port = version_of(old), 8791
    root = demo_root(base, "aggiornata", port)
    run_setup(old, root, base / "vecchia-setup.log")
    wait_version(port, prev)
    marker = root / "data" / "prova.txt"
    marker.write_text("resto qui", encoding="utf-8")
    r = update(root, setup, version, prev)
    assert r["ok"], r
    wait_version(port, version, 30)
    cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
    assert cfg["blocking_warn_sec"] == 47 and cfg["port"] == port and marker.exists(), "impostazioni o dati cambiati"
    assert not visible_windows() and not console_hosts(), f"finestre visibili: {visible_windows()} {console_hosts()}"
    stop_qoa()


def check_rollback(base: Path, setup: Path, version: str) -> None:
    port = 8792
    root = demo_root(base, "ripristino", port)
    run_setup(setup, root, base / "ripristino-setup.log")
    wait_version(port, version)
    whoami = (Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe").read_bytes()
    for name, exe in (("rovinata", b"questo non e' un programma"), ("si-chiude", whoami)):
        step(f"Ripristino, QOA.exe {name}")
        r = update(root, broken_setup(base, name, exe), "99.0.0", version)
        assert not r["ok"] and r.get("restored"), r
        wait_version(port, version, 90)
    stop_qoa()


def show_logs(base: Path) -> None:
    print(subprocess.run(["tasklist", "/FI", "IMAGENAME eq QOA*", "/V"], capture_output=True, text=True).stdout)
    for d in Path(tempfile.gettempdir()).glob("_MEI*"):
        print(d, len(list(d.rglob("*"))), "file, _sqlite3:", (d / "_sqlite3.pyd").exists())
    for f in [*base.glob("*/data/updates/update.log"), *base.glob("*/data/tray.log"), *base.glob("*/data/monitor.out.log")]:
        print(f"\n--- {f.relative_to(base)}\n" + f.read_text(encoding="utf-8", errors="replace")[-3000:], flush=True)


def main() -> int:
    setup = Path(sys.argv[1]).resolve()
    old = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
    version = version_of(setup)
    base = Path(tempfile.mkdtemp(prefix="qoa-prova-"))
    try:
        step(f"Installazione da zero della {version}")
        check_install(base, setup, version)
        if old:
            step(f"Aggiornamento {version_of(old)} -> {version}")
            check_update(base, old, setup, version)
        else:
            print("\nNessuna versione precedente pubblicata: aggiornamento non provato.")
        check_rollback(base, setup, version)
    except BaseException:
        show_logs(base)
        raise
    finally:
        stop_qoa()
    step("Tutto a posto: installazione, aggiornamento e ripristino funzionano")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
