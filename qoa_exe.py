"""Punto d'ingresso unico: QOA.exe (o `python qoa_exe.py`).

  QOA.exe [--no-browser]   icona nell'area di notifica: avvia il monitor e apre la dashboard (senza console)
  QOA.exe run [--demo]     monitor in una finestra con il log
  QOA.exe password         imposta/cambia la password della dashboard      (= manage password)
  QOA.exe settings         menu interattivo delle impostazioni              (= manage)
  QOA.exe show | set k=v | wizard | doctor | service install|uninstall|status | backups
  QOA.exe cert [nomi...]   crea il certificato HTTPS per l'app telefono   [--trust-this-pc]
  QOA.exe check            prova la connessione a SQL Server
  QOA.exe mcp              server MCP per la CLI di Claude (lo avvia il monitor da solo)
  QOA.exe supervisor       monitor con riavvio automatico (lo usa il servizio Windows)
  QOA.exe open             apre la dashboard nel browser
  QOA.exe startup on|off   avvio automatico della tray al login di Windows
  QOA.exe multi            più server SQL insieme, da servers.json (una istanza per server)
  QOA.exe version"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from query_optimizer import __version__  # noqa: E402
from query_optimizer.frozen import FROZEN, app_dir, self_cmd  # noqa: E402

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "QOA"


def _cfg():
    from query_optimizer.config import load_config
    return load_config()


def _url() -> str:
    from query_optimizer.localurl import browser_url
    return browser_url(_cfg())


def _alive(timeout: float = 2) -> bool:
    try:
        from query_optimizer.localurl import urlopen
        return urlopen(_url().replace("localhost", "127.0.0.1") + "/api/health", timeout=timeout).status == 200
    except Exception:  # noqa: BLE001
        return False


def cmd_open() -> int:
    for _ in range(60):
        if _alive():
            break
        time.sleep(1)
    print("Apro", _url())
    webbrowser.open(_url())
    return 0


def _just_updated(minutes: float = 15) -> bool:
    """v9.3: un aggiornamento è appena passato (data/updates/update.log scritto da poco)."""
    try:
        return time.time() - (app_dir() / "data" / "updates" / "update.log").stat().st_mtime < minutes * 60
    except OSError:
        return False


def _browser_seen(max_age: float = 12) -> bool:
    """Una scheda della dashboard ha appena chiamato il monitor (la vede /api/health)."""
    import json
    try:
        from query_optimizer.localurl import urlopen
        h = json.loads(urlopen(_url().replace("localhost", "127.0.0.1") + "/api/health", timeout=2).read())
        return h.get("browser_seen_sec") is not None and h["browser_seen_sec"] < max_age
    except Exception:  # noqa: BLE001
        return False


def open_when_ready(wait_tab: float | None = None) -> bool:
    """Apre la dashboard quando il monitor risponde, ma NON se una scheda già aperta si ricollega da sola
    (dopo un aggiornamento o un riavvio la vecchia scheda si ricarica: prima se ne aprivano due). Ritorna True se ha aperto."""
    for _ in range(90):
        if _alive():
            break
        time.sleep(1)
    wait_tab = wait_tab if wait_tab is not None else (25 if _just_updated() else 6)
    t0 = time.time()
    while time.time() - t0 < wait_tab:
        if _browser_seen():
            return False
        time.sleep(1)
    webbrowser.open(_url())
    return True


def _detach_from_console(args: list[str]) -> bool:
    """v9.3: la tray non deve lasciare una finestra di console aperta. Se questo processo ha una console visibile
    (doppio clic, Esegui di Windows, Windows Terminal come terminale predefinito) si rilancia senza console e chiude questa.
    Ritorna True se il chiamante deve uscire."""
    if os.name != "nt" or os.environ.get("QOA_DETACHED") == "1":
        return False
    import ctypes
    if not ctypes.windll.kernel32.GetConsoleWindow():
        return False
    from query_optimizer.frozen import clean_env
    # non DETACHED_PROCESS: annulla CREATE_NO_WINDOW e il nuovo processo si apriva una console sua, vuota
    flags = 0x00000200 | 0x08000000                   # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    try:
        subprocess.Popen(self_cmd(*args), cwd=app_dir(), creationflags=flags, close_fds=True,
                         env={**clean_env(), "QOA_DETACHED": "1"}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        _hide_console()
        return False
    return True


def _startup(on: bool | None) -> bool:
    """HKCU\\...\\Run: legge (on=None) o imposta l'avvio automatico della tray. Solo Windows."""
    if os.name != "nt":
        return False
    import winreg
    cmd = f'"{sys.executable}"' if FROZEN else f'"{sys.executable}" "{HERE / "qoa_exe.py"}"'
    # v9.5: CreateKeyEx e non OpenKey. In un profilo Windows nuovo la chiave Run non esiste ancora: l'errore chiudeva
    # l'icona appena avviata, e con lei il monitor
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
        if on is None:
            try:
                return winreg.QueryValueEx(k, NAME)[0] == cmd
            except OSError:
                return False
        if on:
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, NAME)
            except OSError:
                pass
    return on


def _hide_console() -> None:
    if os.name == "nt":
        import ctypes
        w = ctypes.windll.kernel32.GetConsoleWindow()
        if w:
            ctypes.windll.user32.ShowWindow(w, 0)


def _tray_log(msg: str) -> None:
    """v9.5: data/tray.log. L'icona gira senza console: prima, se si chiudeva da sola, non restava traccia del perché."""
    try:
        from query_optimizer.frozen import rotate_log
        d = app_dir() / "data"
        d.mkdir(exist_ok=True)
        rotate_log(d / "tray.log", max_bytes=500_000, keep=1)
        with open(d / "tray.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"[{os.getpid()}] {msg}\n")
    except OSError:
        pass


# ---------- avviso di aggiornamento dall'icona: scelte pure (senza pystray né Windows, per i test) ----------

def update_menu_version(s: dict) -> str:
    """Version offered by the «Installa QOA X…» menu entry; empty = entry hidden."""
    return s.get("latest") or "" if s.get("available") and not s.get("skipped") else ""


def update_should_notify(s: dict, asked: str | None) -> bool:
    """Automatic notification: only when the dashboard popup would show too, once per version."""
    return bool(s.get("show_popup")) and asked != s.get("latest")


def update_action(s: dict, dashboard_alive: bool) -> str:
    """What a click does when there is something new: "release" (download page), "dashboard" or "box" (Windows popup)."""
    if not s.get("installable") and s.get("url"):
        return "release"
    return "dashboard" if dashboard_alive else "box"


def update_nothing_new(s: dict) -> str:
    """Sentence for «Cerca aggiornamenti» when there is nothing to install."""
    if s.get("error"):
        return f"Non riesco a controllare: {s['error']}"
    if not s.get("enabled", True):
        return "Il controllo degli aggiornamenti è spento (Impostazioni → Aggiornamenti)."
    return f"Sei aggiornato: versione {s['current']}."


def tray_notify(icon, text: str, fallback) -> None:
    """Notification of the tray icon; where pystray cannot (NotImplementedError or other failure) run the fallback."""
    try:
        icon.notify(text, "QOA")
    except Exception:  # noqa: BLE001
        fallback()


def cmd_tray(args: list[str]) -> int:
    demo = "--demo" in args
    no_browser = "--no-browser" in args
    if _alive():                       # già in esecuzione: apri solo il browser
        if not no_browser:
            webbrowser.open(_url())
        return 0
    if _detach_from_console(args):     # riparte senza console; questa finestra si chiude
        return 0
    try:
        import pystray
        from PIL import Image
    except ImportError:
        print("pystray/Pillow non disponibili: avvio senza icona (usa Ctrl+C per fermare).")
        if not no_browser:
            threading.Thread(target=open_when_ready, daemon=True).start()
        return cmd_run([a for a in args if a != "--no-browser"])
    _hide_console()
    log = app_dir() / "data"
    log.mkdir(exist_ok=True)
    state = {"proc": None, "stop": False, "restarts": 0, "update": "", "icon": None}
    flags = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW

    def spawn():
        from query_optimizer.frozen import rotate_log
        rotate_log(log / "monitor.out.log")
        out = open(log / "monitor.out.log", "ab")
        multi = (app_dir() / "servers.json").exists() and not demo     # v9: più server da Impostazioni → Server
        state["proc"] = subprocess.Popen(self_cmd("multi") if multi else self_cmd("run", *(["--demo"] if demo else [])), cwd=app_dir(), stdout=out, stderr=out,
                                         creationflags=flags, env={**os.environ, "QOA_SUPERVISED": "1", "QOA_PARENT_PID": str(os.getpid())})
        _tray_log(f"monitor avviato (pid {state['proc'].pid})")

    def watch():
        spawn()
        if not no_browser:
            threading.Thread(target=open_when_ready, daemon=True).start()
        while not state["stop"]:
            time.sleep(5)
            p = state["proc"]
            if p.poll() is not None and not state["stop"]:
                state["restarts"] += 1
                _tray_log(f"monitor chiuso (codice {p.returncode}), lo riavvio")
                time.sleep(min(5 * state["restarts"], 60))
                spawn()

    def icon_image():
        for cand in (Path(getattr(sys, "_MEIPASS", HERE)) / "query_optimizer" / "static" / "m-icon-192.png", HERE / "query_optimizer" / "static" / "m-icon-192.png"):
            if cand.exists():
                return Image.open(cand)
        return Image.new("RGB", (64, 64), "#4f9cf9")

    def quit_(icon, _item=None):
        state["stop"] = True
        p = state["proc"]
        if p and p.poll() is None:
            from query_optimizer.selfcheck import write_stop_marker      # v9.9: terminate() non dà tempo di annotarlo
            write_stop_marker(app_dir() / "data", "Esci")
            p.terminate()
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
        icon.stop()

    def startup_on() -> bool:
        try:
            return _startup(None)
        except OSError:                  # registro non accessibile (criteri aziendali): il menu resta, senza spunta
            return False

    def toggle_startup(icon, item):
        _startup(not _startup(None))

    def open_path(path: Path):
        return lambda *_: (os.startfile(str(path)) if os.name == "nt" else webbrowser.open(path.as_uri()))   # noqa: B023

    def ask_update(s: dict, manual: bool = False) -> None:
        """Popup di Windows con tre scelte: Sì = installa ora, No = più tardi (24 h), Annulla = salta questa versione."""
        from query_optimizer import selfupdate
        if os.name != "nt":
            webbrowser.open(s.get("url") or "")
            return
        import ctypes
        txt = (f"È disponibile QOA {s['latest']} (tu hai la {s['current']}).\n\n"
               + ("Sì = installa ora (QOA si chiude, si aggiorna e riparte da solo)\nNo = ricordamelo tra 24 ore\nAnnulla = salta questa versione"
                  if s.get("installable") else "Questa copia non può aggiornarsi da sola. Premi Sì per aprire la pagina di download."))
        r = ctypes.windll.user32.MessageBoxW(0, txt, "QOA - nuova versione", 0x3 | 0x40 | 0x40000)   # YESNOCANCEL | INFO | TOPMOST
        if r == 6:
            if s.get("installable"):
                selfupdate.install(_cfg())
            else:
                webbrowser.open(s.get("url") or "")
        elif r == 7:
            selfupdate.snooze(24)
        elif r == 2:
            selfupdate.skip(s["latest"])

    def message_box(text: str) -> None:
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, "QOA", 0x40 | 0x40000)

    def set_update(s: dict) -> None:
        v = update_menu_version(s)
        if v != state["update"]:
            state["update"] = v
            if state["icon"]:
                state["icon"].update_menu()

    def open_update(s: dict) -> None:
        action = update_action(s, _alive())
        if action == "release":
            webbrowser.open(s["url"])
        elif action == "dashboard":
            webbrowser.open(_url() + "/sql#aggiorna")      # updatepop.js apre la finestra, anche se era stata rimandata
        else:
            ask_update(s, manual=True)                     # la dashboard non risponde: resta il popup di Windows

    def update_loop():
        from query_optimizer import selfupdate
        time.sleep(30)
        while not state["stop"]:
            try:
                s = selfupdate.status(_cfg())
                set_update(s)
                if update_should_notify(s, state.get("asked")):
                    state["asked"] = s["latest"]
                    selfupdate.mark_prompted(s["latest"])          # per un'ora la dashboard non ripete l'avviso
                    tray_notify(state["icon"], f"È disponibile QOA {s['latest']}. Per installarla scegli «Installa QOA {s['latest']}…» "
                                               "dal menu di questa icona.", lambda: ask_update(s))       # noqa: B023
            except Exception:  # noqa: BLE001
                pass
            for _ in range(60):          # ricontrolla ogni 10 minuti (GitHub solo ogni update_interval_hours)
                if state["stop"]:
                    return
                time.sleep(10)

    def check_now(icon, item):
        from query_optimizer import selfupdate
        s = selfupdate.status(_cfg(), force=True)
        set_update(s)
        if s["available"]:
            open_update(s)
        else:
            text = update_nothing_new(s)
            tray_notify(icon, text, lambda: message_box(text))

    def install_from_menu(icon, item):
        from query_optimizer import selfupdate
        s = selfupdate.status(_cfg())
        set_update(s)
        if s["available"]:
            open_update(s)

    M, I = pystray.Menu, pystray.MenuItem
    menu = M(
        I("Apri dashboard", lambda *_: webbrowser.open(_url()), default=True),
        I("Installa sul telefono (QR)", lambda *_: webbrowser.open(_url() + "/m/setup")),
        I("Avvia con Windows", toggle_startup, checked=lambda _i: startup_on(), enabled=os.name == "nt"),
        M.SEPARATOR,
        I(lambda _i: f"Installa QOA {state['update']}…", install_from_menu, visible=lambda _i: bool(state["update"])),
        I("Cerca aggiornamenti", check_now),
        I("Cartella dei dati e log", open_path(log)),
        I(f"QOA v{__version__}", None, enabled=False),
        I("Esci", quit_),
    )
    _tray_log(f"QOA {__version__} avviato, cartella temporanea {getattr(sys, '_MEIPASS', '-')}")
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    threading.Thread(target=update_loop, daemon=True).start()
    try:
        state["icon"] = pystray.Icon("QOA", icon_image(), f"QOA v{__version__}", menu)
        state["icon"].run()
        why = "l'icona si è chiusa"
    except Exception:  # noqa: BLE001
        import traceback
        why = "l'icona non funziona: " + traceback.format_exc()
    if state["stop"]:
        _tray_log("chiuso da «Esci»")
        return 0
    # v9.5: senza icona il monitor deve continuare. Se questo processo finisse, Windows cancellerebbe anche la cartella
    # temporanea che il monitor sta usando.
    _tray_log(why + ". Il monitor continua senza icona")
    watcher.join()
    return 0


def cmd_configure(args: list[str]) -> int:
    """Usato dal Setup: applica le scelte della procedura guidata (file JSON temporaneo, cancellato subito dopo la lettura).
    Chiavi: server, port, password, phone (bool), pbi_tenant_id, pbi_client_id."""
    import json
    if not args:
        print("Uso: QOA.exe configure <file.json>")
        return 1
    f = Path(args[0])
    try:
        data = json.loads(f.read_text(encoding="utf-8-sig"))
    finally:
        try:
            f.unlink()
        except OSError:
            pass
    from query_optimizer.firstrun import apply_setup
    log = apply_setup(data)
    d = app_dir() / "data"
    d.mkdir(exist_ok=True)
    (d / "setup.log").write_text("\n".join(log) + "\n", encoding="utf-8")
    print("\n".join(log))
    return 0


def cmd_multi(args: list[str]) -> int:
    """Più server SQL = più istanze (una per server, ognuna con porta e database propri), da servers.json. Sostituisce launch_all.py."""
    import json
    root = app_dir()
    f = root / (args[0] if args else "servers.json")
    if not f.exists():
        print(f"Manca {f.name}: copia servers.example.json in servers.json e indica nome, server e porta di ogni istanza.")
        return 1
    spec = json.loads(f.read_text(encoding="utf-8"))
    base = json.loads((root / "config.json").read_text(encoding="utf-8")) if (root / "config.json").exists() else {}
    ssl = bool(base.get("ssl_certfile") and base.get("ssl_keyfile"))
    host = "https://localhost" if ssl else "http://127.0.0.1"
    servers = spec["servers"]
    out = root / "data" / "instances"
    out.mkdir(parents=True, exist_ok=True)
    from query_optimizer.frozen import die_with_parent
    die_with_parent()
    env = {**os.environ, "QOA_PARENT_PID": str(os.getpid())}
    procs = []
    for s in servers:
        cfg = {**base, **spec.get("common", {}), "server": s["server"], "port": s["port"],
               "db_path": str(root / "data" / s["name"] / "monitor.sqlite"),
               "peers": [{"name": o["name"], "url": f"{host}:{o['port']}", **({"token": base["auth_token"]} if base.get("auth_token") else {})} for o in servers if o is not s]}
        cfg.update({k: v for k, v in s.items() if k not in ("name", "server", "port")})
        cf = out / f"{s['name']}.json"
        cf.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        procs.append(subprocess.Popen(self_cmd("supervisor", "--config", str(cf), "--port", str(s["port"])), cwd=root, env=env))
        print(f"{s['name']}: {host}:{s['port']}  ({s['server']})")
    print("Tutti i server insieme: scheda «Server» di una qualsiasi dashboard. Chiudi questa finestra per fermarli.")
    try:
        for p in procs:
            p.wait()
    except KeyboardInterrupt:
        for p in procs:
            p.terminate()
    return 0


def cmd_run(args: list[str]) -> int:
    from query_optimizer.server import main
    main(args)
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("--demo", "--no-browser"):
        return cmd_tray(argv)
    cmd, rest = argv[0], argv[1:]
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if cmd in ("version", "--version"):
        print(__version__)
        return 0
    if cmd == "run":
        return cmd_run(rest)
    if cmd == "tray":
        return cmd_tray(rest)
    if cmd == "open":
        return cmd_open()
    if cmd == "mcp":
        from query_optimizer.mcp_server import main as mcp_main
        mcp_main()
        return 0
    if cmd == "supervisor":
        sys.argv = ["supervisor", *rest]
        import supervisor  # noqa: F401  (gira in un ciclo)
        return 0
    if cmd == "cert":
        import make_cert
        return make_cert.main(rest) or 0
    if cmd in ("check-connection", "check"):
        if cmd == "check":
            import manage
            return manage.main(["check"])
        sys.argv = ["check_connection", *rest]
        import check_connection  # noqa: F401
        return 0
    if cmd == "update-run":       # v9.2.1: lanciato da QOA.prev.exe, fa tutto l'aggiornamento
        from query_optimizer import selfupdate
        selfupdate.run_update(rest[0], rest[1], rest[2], rest[3] if len(rest) > 3 else "")
        return 0
    if cmd == "update-guard":     # lanciato da QOA.prev.exe durante un aggiornamento automatico
        from query_optimizer import selfupdate
        selfupdate.guard(int(rest[0]), rest[1], rest[2], rest[3] if len(rest) > 3 else "")
        return 0
    if cmd == "configure":
        return cmd_configure(rest)
    if cmd == "multi":
        return cmd_multi(rest)
    if cmd == "startup":
        if os.name != "nt" or not rest or rest[0] not in ("on", "off"):
            print("Uso: QOA.exe startup on|off   (solo Windows)")
            return 1
        _startup(rest[0] == "on")
        print("Avvio automatico della tray:", "attivo" if rest[0] == "on" else "disattivato")
        return 0
    import manage
    if cmd == "settings":
        return manage.main([])
    return manage.main(argv)


SILENT = ("tray", "open", "mcp", "supervisor", "update-run", "update-guard", "configure", "--demo", "--no-browser")


def entry(argv: list[str]) -> int:
    """QOA.exe: prepara input/output e non lascia mai uscire un errore (un programma senza console aprirebbe una finestra
    di errore bloccante, e il riavvio automatico del monitor resterebbe fermo lì)."""
    from query_optimizer.frozen import setup_io
    console = setup_io(interactive=bool(argv) and argv[0] not in SILENT)
    try:
        rc = main(argv)
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
        rc = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
    except KeyboardInterrupt:
        rc = 1
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        _tray_log(f"errore in «{' '.join(argv[:1]) or 'avvio'}»: {traceback.format_exc()}")
        rc = 1
    if console and argv[0] != "settings":
        try:
            input("\nPremi Invio per chiudere questa finestra.")
        except (EOFError, KeyboardInterrupt):
            pass
    return rc or 0


if __name__ == "__main__":
    sys.exit(entry(sys.argv[1:]) if FROZEN else main(sys.argv[1:]))
