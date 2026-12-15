#!/usr/bin/env python3
"""Installer unico di Query Optimizer & Analyzer (Windows, Linux, macOS).

  python install.py                         installa nella cartella di questo file (ambiente virtuale, dipendenze, config.json)
  python install.py --from-zip qoa-v6.0.1.zip --dir C:\\qoa     scompatta lo zip nella cartella indicata e installa lì
  python install.py --server AMLSQLBI --yes --service           senza domande, con avvio automatico (Windows)
  python install.py --demo                  prova senza SQL Server
  python install.py --check                 solo verifiche (Python, driver ODBC, porta) senza modificare nulla

Non sovrascrive mai config.json né data/. Per aggiornare una versione esistente: python manage.py update <zip>."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def say(msg: str) -> None:
    print(msg, flush=True)


def checks(port: int = 8765) -> list[tuple[str, bool, str]]:
    res = [("Python 3.10 o più recente", sys.version_info >= (3, 10), f"trovato {sys.version.split()[0]}")]
    try:
        import pyodbc  # noqa: F401
        drivers = [d for d in pyodbc.drivers() if "SQL Server" in d]
        res.append(("Driver ODBC per SQL Server", bool(drivers), ", ".join(drivers) or "nessuno: installa «ODBC Driver 18 for SQL Server»"))
    except ImportError:
        res.append(("Driver ODBC per SQL Server", True, "pyodbc non ancora installato: si controlla dopo l'installazione delle dipendenze"))
    s = socket.socket()
    try:
        free = s.connect_ex(("127.0.0.1", port)) != 0
    finally:
        s.close()
    res.append((f"Porta {port} libera", free, "libera" if free else "occupata (un'altra copia è già in esecuzione?)"))
    return res


def unpack(zip_path: Path, target: Path) -> Path:
    sys.path.insert(0, str(HERE))
    from query_optimizer import updater  # same validation as updates (zip-slip, completeness)
    info = updater.inspect_zip(zip_path)
    target.mkdir(parents=True, exist_ok=True)
    z = zipfile.ZipFile(zip_path)
    for n in info["names"]:
        rel = n[len(info["prefix"]):]
        if not rel:
            continue
        d = target / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        if rel in ("config.json",) and d.exists():
            continue
        d.write_bytes(z.read(n))
    return target


def venv_python(root: Path) -> Path:
    return root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Installer di Query Optimizer & Analyzer")
    ap.add_argument("--dir", help="cartella di installazione (default: quella di questo file)")
    ap.add_argument("--from-zip", dest="zip", help="zip di rilascio da scompattare")
    ap.add_argument("--server", help="nome/indirizzo dell'istanza SQL Server")
    ap.add_argument("--yes", action="store_true", help="non fare domande")
    ap.add_argument("--demo", action="store_true", help="solo prova, senza SQL Server")
    ap.add_argument("--service", action="store_true", help="installa l'avvio automatico (Windows)")
    ap.add_argument("--check", action="store_true", help="solo verifiche")
    ap.add_argument("--no-venv", action="store_true", help="usa il Python corrente senza creare .venv")
    a = ap.parse_args(argv)

    say("== Verifiche ==")
    bad = False
    for name, ok, detail in checks():
        say(f"  {'✔' if ok else '✗'} {name}: {detail}")
        bad = bad or (not ok and "Python" in name)
    if bad:
        say("Installa Python 3.10+ e rilancia.")
        return 1
    if a.check:
        return 0

    root = Path(a.dir).resolve() if a.dir else HERE
    if a.zip:
        say(f"== Scompatto {a.zip} in {root} ==")
        unpack(Path(a.zip), root)
    elif not (root / "query_optimizer").exists():
        say("Cartella senza query_optimizer: usa --from-zip oppure lancia l'installer dalla cartella del programma.")
        return 1

    py = Path(sys.executable)
    if not a.no_venv:
        if not venv_python(root).exists():
            say("== Creo l'ambiente virtuale ==")
            subprocess.check_call([sys.executable, "-m", "venv", str(root / ".venv")])
        py = venv_python(root)
    say("== Installo le dipendenze ==")
    subprocess.check_call([str(py), "-m", "pip", "install", "-q", "-r", str(root / "requirements.txt")])

    cfgp = root / "config.json"
    if not cfgp.exists():
        server = a.server or ("DEMO" if a.demo else ("" if a.yes else input("Nome/indirizzo dell'istanza SQL Server: ").strip()))
        base = json.loads((root / "config.example.json").read_text(encoding="utf-8")) if (root / "config.example.json").exists() else {}
        if server:
            base["server"] = server
        cfgp.write_text(json.dumps(base, indent=2, ensure_ascii=False), encoding="utf-8")
        say(f"== Creato {cfgp.name} ==")
    else:
        say("== config.json esistente: non lo tocco ==")

    if not a.demo and (a.server or not a.yes):
        say("== Provo la connessione a SQL Server ==")
        subprocess.call([str(py), str(root / "manage.py"), "check"], cwd=root)

    if a.service and os.name == "nt":
        say("== Installo l'avvio automatico ==")
        subprocess.call([str(py), str(root / "manage.py"), "service", "install"], cwd=root)
    say("\nFatto. Avvio: " + (f"{py} manage.py start" + (" --demo" if a.demo else "")) + "   → http://127.0.0.1:8765 (https://localhost:8765 se hai creato il certificato con make_cert.py)")
    say("Aggiornamenti futuri: python manage.py update <zip>  (con backup e ripristino automatico se non parte)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
