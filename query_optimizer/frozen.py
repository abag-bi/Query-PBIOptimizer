"""Esecuzione come QOA.exe (PyInstaller) o da sorgente: percorsi e comando per rilanciare se stessi."""
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Cartella dei dati dell'utente (config.json, data/, certificati): accanto a QOA.exe, oppure la radice del sorgente."""
    return Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent


def self_cmd(*args: str) -> list[str]:
    """Comando per lanciare un sottocomando di QOA in un altro processo."""
    if FROZEN:
        return [sys.executable, *args]
    return [sys.executable, str(app_dir() / "qoa_exe.py"), *args]


def clean_env(base=None) -> dict:
    """Ambiente per lanciare un programma INDIPENDENTE (Setup, nuova versione, guardiano dell'aggiornamento).
    v9.2.1: un QOA.exe (PyInstaller onefile) avviato con le variabili _PYI_* ereditate crede di essere figlio del
    vecchio processo e usa la sua cartella temporanea con le librerie della versione precedente: la nuova versione
    non parte. Qui le togliamo e chiediamo al bootloader di ripartire da zero (PyInstaller >= 6.9)."""
    import os
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if not k.upper().startswith("_PYI_") and k.upper() not in ("_MEIPASS2", "QOA_PARENT_PID", "QOA_SUPERVISED")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000, False, pid)      # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102   # WAIT_TIMEOUT = ancora in vita
        finally:
            k.CloseHandle(h)
    import os
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def die_with_parent(interval: float = 2.0) -> None:
    """Il monitor termina da solo se muore chi lo ha avviato (finestra console chiusa, icona tray chiusa, supervisore terminato).
    Controlla QOA_PARENT_PID (impostato da tray e supervisore) e, in QOA.exe, anche il processo «bootloader» PyInstaller."""
    import os
    import threading
    import time
    pids = []
    if os.environ.get("QOA_PARENT_PID", "").isdigit():
        pids.append(int(os.environ["QOA_PARENT_PID"]))
    if FROZEN and os.getppid() > 1:
        pids.append(os.getppid())
    if not pids:
        return

    def watch():
        while True:
            time.sleep(interval)
            if any(not pid_alive(p) for p in pids):
                os._exit(0)
    threading.Thread(target=watch, daemon=True, name="parent-watch").start()


def rotate_log(path, max_bytes: int = 5_000_000, keep: int = 3) -> None:
    """Rotazione semplice all'avvio: monitor.out.log -> .1 -> .2 ... (il log dello stdout del monitor altrimenti cresce senza limite)."""
    import os
    p = Path(path)
    try:
        if not p.exists() or p.stat().st_size < max_bytes:
            return
        for i in range(keep - 1, 0, -1):
            src, dst = p.with_name(f"{p.name}.{i}"), p.with_name(f"{p.name}.{i + 1}")
            if src.exists():
                os.replace(src, dst)
        os.replace(p, p.with_name(p.name + ".1"))
    except OSError:
        pass


CLI = "QOA.exe" if FROZEN else "python manage.py"
