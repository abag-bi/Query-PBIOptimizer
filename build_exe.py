"""Crea QOA.exe (un solo file) nella cartella qoa.   Su Windows:   python build_exe.py
Richiede Python 3.10+ e le dipendenze (pip install -r requirements.txt); il resto lo installa da solo."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEP = ";" if os.name == "nt" else ":"
NAME = "QOA"
# file di avvio sostituiti da QOA.exe (restano manage.py, supervisor.py, make_cert.py, check_connection.py, qoa_exe.py e query_optimizer/: servono per ricompilare)
LEGACY = ["start_dashboard.bat", "start_demo.bat", "settings.bat", "install.bat", "setup.bat", "install_autostart.bat", "uninstall_autostart.bat",
          "install_service.ps1", "uninstall_service.ps1", "launch_all.py", "set_password.py", "open_browser.py", "install.py"]


def sh(*a: str) -> None:
    print(">", " ".join(a))
    subprocess.check_call(list(a), cwd=HERE)


def make_installer() -> int:
    """QOA-Setup-<versione>.exe con Inno Setup (se non è installato: https://jrsoftware.org/isdl.php)."""
    iscc = shutil.which("ISCC") or next((str(Path(b) / "Inno Setup 6" / "ISCC.exe") for b in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "") + "\\Programs")
                                         if b and (Path(b) / "Inno Setup 6" / "ISCC.exe").exists()), None)
    if not iscc:
        print("Inno Setup non trovato: installalo (gratuito, https://jrsoftware.org/isdl.php) e rilancia con --installer.")
        return 1
    sys.path.insert(0, str(HERE))
    from query_optimizer import __version__
    subprocess.check_call([iscc, f"/DAppVersion={__version__}", str(HERE / "installer" / "QOA.iss")], cwd=HERE)
    print(f"Installer: {HERE / 'dist' / ('QOA-Setup-' + __version__ + '.exe')}")
    return 0


def main() -> int:
    sh(sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt", "pyinstaller>=6", "pystray>=0.19", "Pillow>=10")
    work = HERE / "build"
    args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--name", NAME,
            "--distpath", str(HERE / "dist"), "--workpath", str(work), "--specpath", str(work),
            "--paths", str(HERE),
            "--add-data", f"{HERE / 'query_optimizer' / 'static'}{SEP}query_optimizer/static",
            "--collect-submodules", "query_optimizer", "--collect-submodules", "uvicorn",
            "--collect-submodules", "mcp.server", "--collect-submodules", "mcp.shared", "--exclude-module", "mcp.cli", "--collect-data", "mcp", "--collect-all", "pywebpush", "--collect-all", "py_vapid", "--collect-all", "segno",
            "--collect-all", "msal", "--collect-all", "certifi",
            "--hidden-import", "manage",
            "--hidden-import", "make_cert", "--hidden-import", "check_connection", "--hidden-import", "supervisor",
            "--hidden-import", "cryptography", "--hidden-import", "h11", "--hidden-import", "anyio._backends._asyncio",
            str(HERE / "qoa_exe.py")]
    if os.name == "nt":   # driver ODBC e icona: solo su Windows (su Linux libodbc non c'è)
        args[-1:-1] = ["--hidden-import", "pyodbc", "--hidden-import", "pystray._win32"]
    else:
        args[-1:-1] = ["--exclude-module", "pyodbc", "--exclude-module", "pystray"]
    if (HERE / "query_optimizer" / "static" / "qoa.ico").exists():
        args[args.index("--onefile") + 1:args.index("--onefile") + 1] = ["--icon", str(HERE / "query_optimizer" / "static" / "qoa.ico")]
    subprocess.check_call(args, cwd=HERE)
    exe = HERE / "dist" / (NAME + (".exe" if os.name == "nt" else ""))
    dst = HERE / exe.name
    shutil.copy2(exe, dst)
    shutil.rmtree(work, ignore_errors=True)
    print(f"\nFatto: {dst}  ({dst.stat().st_size // 1_000_000} MB)")
    if "--installer" in sys.argv:
        rc = make_installer()
        if rc:
            return rc
    if "--keep-legacy" in sys.argv:
        return 0
    # prima di cancellare qualsiasi cosa, l'exe deve partire davvero
    try:
        out = subprocess.run([str(dst), "version"], capture_output=True, text=True, timeout=120, cwd=HERE).stdout.strip()
    except Exception as e:  # noqa: BLE001
        out = ""
        print("Prova dell'exe non riuscita:", e)
    if not out:
        print("L'exe non risponde: NON cancello i vecchi file di avvio.")
        return 1
    print(f"QOA.exe risponde (versione {out}). Elimino i file di avvio non più utili:")
    for name in LEGACY:
        f = HERE / name
        if f.exists():
            f.unlink()
            print("  eliminato", name)
    if "--installer" not in sys.argv:
        shutil.rmtree(HERE / "dist", ignore_errors=True)
    shutil.rmtree(HERE / ".venv", ignore_errors=True) if "--remove-venv" in sys.argv else None
    print("config.json e data/ non sono stati toccati. (Usa --keep-legacy per non eliminare nulla.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
