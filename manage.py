"""Programma unico per gestire il monitor: impostazioni, password, diagnosi, servizio Windows.

  python manage.py                 menu interattivo
  python manage.py wizard          configurazione guidata (prima installazione)
  python manage.py show            mostra le impostazioni (i segreti restano nascosti)
  python manage.py set chiave=valore [chiave=valore ...]
  python manage.py password [--remove]
  python manage.py check           prova la connessione a SQL Server (varianti driver/Encrypt)
  python manage.py doctor          verifica cosa sta girando davvero (versione, cartella, servizio, porta)
  python manage.py service install|uninstall|status
  python manage.py start [--demo]  avvia il monitor in questa finestra
  python manage.py update <zip>    aggiorna con backup e ripristino automatico se la nuova versione non parte
  python manage.py rollback [nome] torna alla versione salvata;  backups: elenca i backup

Usa lo stesso config.json e le stesse regole della finestra ⚙ Impostazioni della dashboard."""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from query_optimizer.frozen import CLI, FROZEN, app_dir, self_cmd  # noqa: E402
ROOT = app_dir()

from query_optimizer import __version__  # noqa: E402
from query_optimizer import config_store as cs  # noqa: E402
from query_optimizer.auth import hash_password  # noqa: E402
from query_optimizer.config import Config  # noqa: E402
from query_optimizer.settings_schema import FIELDS, GROUPS, SECRETS  # noqa: E402

CFG = cs.config_path()


def current() -> dict:
    return {**Config().__dict__, **cs.read_raw(CFG)}


def ask(prompt: str, default: str = "") -> str:
    v = input(f"{prompt}" + (f" [{default}]" if default != "" else "") + ": ").strip()
    return v if v else default


def yesno(prompt: str, default: bool = False) -> bool:
    v = input(f"{prompt} ({'S/n' if default else 's/N'}): ").strip().lower()
    return default if not v else v in ("s", "si", "sì", "y", "yes")


def apply(updates: dict) -> bool:
    try:
        coerced = {k: (v if k in SECRETS or k in ("auth_password_hash", "auth_password") else cs.coerce(k, v)) for k, v in updates.items()}
        cs.save(coerced, CFG)
        return True
    except ValueError as e:
        print(f"  ✗ {e}")
        return False


# ------------------------------------------------------------------ commands
def cmd_show(_=None):
    cur = current()
    print(f"File: {CFG}\n")
    for g in GROUPS:
        print(f"== {g['title']}")
        for f in g["fields"]:
            v = cur.get(f["key"])
            shown = ("(impostato)" if v else "(vuoto)") if f["type"] == "secret" else (json.dumps(v, ensure_ascii=False) if f["type"] in ("list", "json") else v)
            print(f"  {f['key']:<28} {shown}   {f['label']}")
        print()
    pw = bool(cur.get("auth_password") or cur.get("auth_password_hash"))
    print(f"Password dashboard: {'impostata' if pw else 'NON impostata'}")


def cmd_set(args):
    if not args or any("=" not in a for a in args):
        print(f"Uso: {CLI} set chiave=valore [...]   (chiavi: vedi 'show')")
        return 1
    ups = {}
    for a in args:
        k, v = a.split("=", 1)
        if k not in FIELDS:
            print(f"  ✗ chiave sconosciuta: {k}")
            return 1
        if FIELDS[k]["type"] == "secret":
            ups[k] = v
        else:
            ups[k] = v
    if apply(ups):
        print("  ✔ salvato:", ", ".join(ups), "(riavvia il monitor per applicare)")
        return 0
    return 1


def cmd_password(args):
    if "--remove" in args:
        cur = current()
        if cur.get("host") not in ("127.0.0.1", "localhost", "::1"):
            print("  ✗ con host diverso da 127.0.0.1 non puoi rimuovere la password.")
            return 1
        cs.save({"auth_password_hash": "", "auth_password": ""}, CFG)
        print("  ✔ password rimossa")
        return 0
    pw = getpass.getpass("Nuova password (min 8 caratteri): ")
    if len(pw) < 8 or pw != getpass.getpass("Ripeti: "):
        print("  ✗ troppo corta o diversa.")
        return 1
    cs.save({"auth_password_hash": hash_password(pw), "auth_password": ""}, CFG)
    print("  ✔ password salvata (solo l'hash). Riavvia il monitor.")
    return 0


def cmd_wizard(_=None):
    cur = current()
    print(f"\nConfigurazione guidata - scrive {CFG}\nInvio = tieni il valore tra [parentesi].\n")
    ups = {"server": ask("Server SQL Server", cur["server"]), "port": ask("Porta della dashboard", str(cur["port"]))}
    net = yesno("Vuoi aprire la dashboard anche da altri PC della rete?", cur["host"] not in ("127.0.0.1", "localhost"))
    ups["host"] = "0.0.0.0" if net else "127.0.0.1"
    has_pw = bool(cur.get("auth_password") or cur.get("auth_password_hash"))
    if net and not has_pw or yesno("Imposti/cambi la password della dashboard?", not has_pw):
        pw = getpass.getpass("Password (min 8): ")
        if len(pw) >= 8 and pw == getpass.getpass("Ripeti: "):
            ups["auth_password_hash"], ups["auth_password"] = hash_password(pw), ""
        else:
            print("  password non impostata (troppo corta o diversa).")
            if net:
                print("  → rete disattivata: senza password resto su 127.0.0.1")
                ups["host"] = "127.0.0.1"
    ups["claude_backend"] = ask("Claude: auto / cli / api / off", cur["claude_backend"])
    ups["allow_kill"] = "si" if yesno("Consenti il KILL delle sessioni (sempre con conferma)?", cur["allow_kill"]) else "no"
    if yesno("Configuro gli avvisi Teams?", bool(cur["notify_webhook_url"])):
        ups["notify_webhook_url"] = ask("URL webhook (Workflows)", cur["notify_webhook_url"])
        ups["public_url"] = ask("URL della dashboard per il link negli avvisi", cur["public_url"])
    if apply(ups):
        print(f"\n✔ Salvato in {CFG}")
        if yesno("Provo ora la connessione a SQL Server?", True):
            cmd_check()
        if os.name == "nt" and yesno("Installo l'avvio automatico all'accensione di Windows?", False):
            cmd_service(["install"])
    return 0


def cmd_check(_=None):
    return subprocess.call(self_cmd("check-connection", current()["server"]))


def _task_info() -> str:
    if os.name != "nt":
        return "n/d (non Windows)"
    r = subprocess.run(["schtasks", "/query", "/tn", "QueryOptimizerMonitor", "/fo", "LIST", "/v"], capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        return "nessuna attività pianificata 'QueryOptimizerMonitor'"
    keep = [l.strip() for l in r.stdout.splitlines() if l.split(":")[0].strip() in ("Stato", "Status", "Esegui", "Task To Run", "Pianificazione", "Schedule Type", "Tipo di pianificazione")]
    return "\n    ".join(keep)


def cmd_doctor(_=None):
    cur = current()
    mine = hashlib.sha1(str(ROOT).encode()).hexdigest()[:8]
    print(f"Questa cartella : {ROOT}  (v{__version__}, id {mine})")
    print(f"Configurazione  : {CFG}  ({'trovata' if CFG.exists() else 'NON trovata: uso i valori predefiniti, esegui wizard'})")
    if FROZEN:
        print(f"Programma       : {sys.executable}")
    else:
        print(f"Ambiente .venv  : {'presente' if (ROOT / '.venv').exists() else 'ASSENTE - esegui setup.bat in questa cartella'}")
    try:
        import pyodbc
        print("Driver ODBC     :", [d for d in pyodbc.drivers() if "SQL Server" in d] or "nessuno!")
    except ImportError:
        print("Driver ODBC     : pyodbc non disponibile" + (" (reinstalla QOA)" if FROZEN else " (esegui setup.bat)"))
    print(f"Attività Windows: {_task_info()}")
    port = int(cur["port"])
    try:
        from query_optimizer.config import load_config as _lc
        from query_optimizer.localurl import base as _lbase, urlopen as _lopen
        _base = _lbase(_lc(), port)
        h = json.loads(_lopen(f"{_base}/api/health", timeout=4).read())
        same = h.get("instance") == mine
        print(f"Porta {port}      : un monitor risponde - versione {h.get('version', '?')} (id {h.get('instance', '?')})")
        if same:
            print("  ✔ è QUESTA cartella: stai vedendo la versione corrente.")
        else:
            print("  ✗ NON è questa cartella: sta girando un'ALTRA installazione (probabilmente la vecchia).")
            print("    Chiudila (Pianificazione attività → termina, oppure Gestione attività → pythonw.exe / python.exe),")
            print(f"    poi '{CLI} service install' da questa cartella e ricarica il browser con Ctrl+F5.")
    except Exception:  # noqa: BLE001
        print(f"Porta {port}      : nessun monitor in ascolto (o richiede login diverso). Avvia " + ("QOA (icona) o 'QOA.exe service install'." if FROZEN else "con start_dashboard.bat o 'service install'."))
    try:   # can Claude (CLI) start the data server (MCP)? same check as the dashboard's
        from query_optimizer.analyzer import ClaudeAnalyzer
        from query_optimizer.config import load_config
        from query_optimizer.storage import Storage
        c = load_config()
        an = ClaudeAnalyzer(c, Storage(c.db_path))
        b, why = an.backend()
        print(f"Claude          : {why}")
        r = an.check_mcp(40)
        print(f"Server MCP      : {'OK' if r['ok'] else 'NON RAGGIUNGIBILE'} ({r['python']}, {r['seconds']} s)")
        if not r["ok"]:
            print(f"  ✗ {r['error']}\n  → {r.get('hint', '')}" + (f"\n  stderr: {r['stderr']}" if r.get("stderr") else ""))
    except Exception as e:  # noqa: BLE001
        print(f"Server MCP      : controllo non riuscito ({type(e).__name__}: {e})")
    try:   # what the running collector says about itself
        import time as _t
        from query_optimizer.config import load_config as _lc
        from query_optimizer.localurl import base as _lbase, urlopen as _lopen
        with _lopen(f"{_lbase(_lc(), port)}/api/status", timeout=5) as _r:
            st = json.loads(_r.read().decode())
        lo = st.get("last_ok")
        print(f"Collector       : ultima lettura riuscita {'mai' if not lo else str(int(st['now'] - lo)) + ' s fa'}"
              f"; avviato {int(st['now'] - st['started'])} s fa" if st.get("started") else "Collector       : (stato non disponibile)")
        if st.get("last_error"):
            print(f"  ✗ ultimo errore: {st['last_error']}")
            print("    → se parla di driver/login/certificato/timeout: controlla config.json (server, driver, encrypt) e lancia 'python check_connection.py'")
        elif not lo:
            print("  … nessuna lettura ancora riuscita e nessun errore: la prima lettura è in corso o bloccata. Riprova tra 1 minuto.")
        if st.get("slow_running_since"):
            print(f"  ciclo lento (storico job, Query Store...) in corso da {int(st['now'] - st['slow_running_since'])} s: è normale la prima volta (può durare qualche minuto)")
        for k, v in (st.get("slow_errors") or {}).items():
            print(f"  ! {k}: {str(v)[:200]}")
    except Exception as e:  # noqa: BLE001
        print(f"Collector       : /api/status non leggibile ({type(e).__name__}: {e})")
    log = ROOT / "data" / "monitor.log"
    if log.exists():
        print(f"\nUltime righe di {log.name}:")
        print("  " + "\n  ".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-5:]))


def _service_exe(what: str) -> int:
    """Con QOA.exe: attività pianificata all'avvio di Windows (come install_service.ps1, senza PowerShell)."""
    name = "QueryOptimizerMonitor"
    if what == "uninstall":
        return subprocess.call(["schtasks", "/delete", "/tn", name, "/f"])
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
    print(f"(serve un prompt come amministratore; il monitor girerà come {user}, serve la sua password per l'accesso Windows a SQL Server)")
    pw = getpass.getpass("Password dell'utente Windows: ")
    tr = f'"{sys.executable}" supervisor --port {current()["port"]}'
    r = subprocess.call(["schtasks", "/create", "/tn", name, "/tr", tr, "/sc", "onstart", "/ru", user, "/rp", pw, "/rl", "limited", "/f"])
    if r == 0:
        subprocess.call(["schtasks", "/run", "/tn", name])
        print(f"Attività '{name}' creata e avviata. Log: {ROOT / 'data' / 'monitor.log'}")
    return r


def cmd_service(args):
    if os.name != "nt":
        print("Il servizio Windows è disponibile solo su Windows.")
        return 1
    what = (args or [""])[0]
    if what == "status":
        print(_task_info())
        return 0
    if FROZEN and what in ("install", "uninstall"):
        return _service_exe(what)
    script = {"install": "install_service.ps1", "uninstall": "uninstall_service.ps1"}.get(what)
    if not script:
        print(f"Uso: {CLI} service install|uninstall|status")
        return 1
    print("(serve PowerShell come amministratore; per 'install' ti chiede la password del tuo utente Windows)")
    return subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / script), *( ["-Port", str(current()["port"])] if what == "install" else [])])


def cmd_start(args):
    return subprocess.call(self_cmd("run", *(["--demo"] if "--demo" in args else [])), cwd=ROOT)


def cmd_update(args):
    """update <zip> [--force] [--with-db]: installa una nuova versione con backup e ripristino automatico se non parte."""
    from query_optimizer import updater
    if FROZEN:
        print("  " + updater.EXE_MSG)
        return 1
    files = [a for a in args if not a.startswith("--")]
    if not files:
        print("Uso: python manage.py update <file.zip> [--force] [--with-db]")
        return 1
    try:
        r = updater.apply(ROOT, Path(files[0]), force="--force" in args, with_db="--with-db" in args)
    except updater.UpdateError as e:
        print(f"  ✗ {e}")
        return 1
    if r["ok"]:
        print(f"  ✔ aggiornato da {r['from']} a {r['to']} (backup: {r['backup']}). Riavvia il monitor per usare la nuova versione.")
        return 0
    print(f"  ✗ {r['error']}")
    return 1


def cmd_rollback(args):
    """rollback [nome-backup]: torna alla versione salvata (l'ultima se non indichi il nome)."""
    from query_optimizer import updater
    try:
        r = updater.rollback(ROOT, args[0] if args else None)
    except updater.UpdateError as e:
        print(f"  ✗ {e}")
        return 1
    print(f"  ✔ ripristinata la versione {r['to']} da {r['backup']}. Riavvia il monitor.")
    return 0


def cmd_backups(_=None):
    from query_optimizer import updater
    bs = updater.list_backups(ROOT)
    print(f"Versione in uso: {__version__}")
    for b in bs:
        print(f"  {b['name']}  (versione {b['version']}, {b['size_mb']} MB)")
    if not bs:
        print("  nessun backup")
    return 0


def menu():
    items = [("Configurazione guidata", cmd_wizard), ("Mostra impostazioni", cmd_show), ("Cambia password dashboard", lambda: cmd_password([])),
             ("Prova connessione SQL Server", cmd_check), ("Diagnosi: cosa sta girando?", cmd_doctor),
             ("Installa avvio automatico (servizio)", lambda: cmd_service(["install"])), ("Rimuovi avvio automatico", lambda: cmd_service(["uninstall"])),
             ("Avvia il monitor qui", lambda: cmd_start([]))]
    while True:
        print(f"\n=== Query Optimizer & Analyzer v{__version__} - impostazioni ===")
        for i, (t, _) in enumerate(items, 1):
            print(f"  {i}. {t}")
        print("  0. Esci")
        c = input("Scelta: ").strip()
        if c in ("0", "q", ""):
            return 0
        if c.isdigit() and 1 <= int(c) <= len(items):
            items[int(c) - 1][1]()
        input("\n[Invio per continuare]")


def main(argv: list[str]) -> int:
    if not argv:
        return menu()
    cmd, rest = argv[0], argv[1:]
    table = {"wizard": cmd_wizard, "show": cmd_show, "set": cmd_set, "password": cmd_password, "check": cmd_check,
             "doctor": cmd_doctor, "service": cmd_service, "start": cmd_start, "update": cmd_update, "rollback": cmd_rollback, "backups": cmd_backups}
    if cmd in ("-h", "--help", "help") or cmd not in table:
        print(__doc__)
        return 0
    return table[cmd](rest) or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
