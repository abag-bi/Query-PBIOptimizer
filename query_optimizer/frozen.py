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


def setup_io(interactive: bool = False) -> bool:
    """v9.6: QOA.exe è compilato «a finestre» (senza console). Con la console Windows Terminal apriva comunque una finestra vuota:
    ignora la richiesta di nasconderla. Qui si rimette a posto quello che un programma senza console non ha:
    - input/output collegati a un file o a un altro programma (log del monitor, server MCP) continuano a funzionare;
    - i comandi interattivi (settings, doctor, password...) aprono una console loro;
    - i programmi lanciati da QOA (schtasks, claude...) non aprono finestre.
    Ritorna True se ha aperto una console."""
    if not FROZEN or sys.platform != "win32":
        return False
    import ctypes
    import io
    import msvcrt
    import os
    import subprocess
    k = ctypes.windll.kernel32
    k.GetStdHandle.restype = k.GetConsoleWindow.restype = ctypes.c_void_p
    k.GetFileType.argtypes = [ctypes.c_void_p]
    init = subprocess.Popen.__init__

    def quiet(self, *a, **kw):
        if len(a) < 14 and not k.GetConsoleWindow() and not kw.get("creationflags", 0) & (0x8 | 0x10):   # DETACHED | NEW_CONSOLE
            kw["creationflags"] = kw.get("creationflags", 0) | 0x08000000                                 # CREATE_NO_WINDOW
        init(self, *a, **kw)
    subprocess.Popen.__init__ = quiet

    streams = (("stdin", -10, "r"), ("stdout", -11, "w"), ("stderr", -12, "w"))
    for name, num, mode in streams:
        cur = getattr(sys, name)
        if cur is not None:
            cur.reconfigure(encoding="utf-8", errors="replace")     # collegato a un file o a un programma: sempre UTF-8
            continue
        h = k.GetStdHandle(num)
        if not h or h == ctypes.c_void_p(-1).value or k.GetFileType(h) not in (1, 3):       # 1 = file, 3 = pipe
            continue
        try:
            fd = msvcrt.open_osfhandle(h, os.O_RDONLY if mode == "r" else os.O_APPEND)
            f = open(fd, mode + "b", closefd=False)
            setattr(sys, name, io.TextIOWrapper(f, encoding="utf-8", errors="replace", line_buffering=mode == "w"))
        except OSError:
            pass
    opened = False
    if interactive and sys.stdout is None and k.AllocConsole():
        opened = True
        k.SetConsoleTitleW("QOA")
        k.SetConsoleOutputCP(65001)
        sys.stdin = open("CONIN$", encoding=f"cp{k.GetConsoleCP()}", errors="replace")
        sys.stdout = sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
    for name, _, mode in streams:
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, mode, encoding="utf-8"))
    return opened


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
