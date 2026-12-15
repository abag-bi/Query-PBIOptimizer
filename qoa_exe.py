"""Punto d'ingresso unico: QOA.exe (o `python qoa_exe.py`).

  QOA.exe                  icona nell'area di notifica: avvia il monitor e apre la dashboard
  QOA.exe run [--demo]     monitor in questa finestra (log a console)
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


def _startup(on: bool | None) -> bool:
    """HKCU\\...\\Run: legge (on=None) o imposta l'avvio automatico della tray. Solo Windows."""
    if os.name != "nt":
        return False
    import winreg
    cmd = f'"{sys.executable}"' if FROZEN else f'"{sys.executable}" "{HERE / "qoa_exe.py"}"'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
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


def cmd_tray(args: list[str]) -> int:
    demo = "--demo" in args
    if _alive():                       # già in esecuzione: apri solo il browser
        webbrowser.open(_url())
        return 0
    try:
        import pystray
        from PIL import Image
    except ImportError:
        print("pystray/Pillow non disponibili: avvio senza icona (usa Ctrl+C per fermare).")
        threading.Thread(target=cmd_open, daemon=True).start()
        return cmd_run(args)
    _hide_console()
    log = app_dir() / "data"
    log.mkdir(exist_ok=True)
    state = {"proc": None, "stop": False, "restarts": 0}
    flags = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW

    def spawn():
        from query_optimizer.frozen import rotate_log
        rotate_log(log / "monitor.out.log")
        out = open(log / "monitor.out.log", "ab")
        state["proc"] = subprocess.Popen(self_cmd("run", *(["--demo"] if demo else [])), cwd=app_dir(), stdout=out, stderr=out,
                                         creationflags=flags, env={**os.environ, "QOA_SUPERVISED": "1", "QOA_PARENT_PID": str(os.getpid())})

    def watch():
        spawn()
        threading.Thread(target=cmd_open, daemon=True).start()
        while not state["stop"]:
            time.sleep(5)
            p = state["proc"]
            if p.poll() is not None and not state["stop"]:
                state["restarts"] += 1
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
            p.terminate()
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
        icon.stop()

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

    def update_loop():
        from query_optimizer import selfupdate
        time.sleep(30)
        while not state["stop"]:
            try:
                s = selfupdate.status(_cfg())
                if s["show_popup"] and state.get("asked") != s["latest"]:
                    state["asked"] = s["latest"]
                    selfupdate.mark_prompted(s["latest"])
                    ask_update(s)
            except Exception:  # noqa: BLE001
                pass
            for _ in range(60):          # ricontrolla ogni 10 minuti (GitHub solo ogni update_interval_hours)
                if state["stop"]:
                    return
                time.sleep(10)

    def check_now(icon, item):
        from query_optimizer import selfupdate
        s = selfupdate.status(_cfg(), force=True)
        if s["available"]:
            ask_update(s, manual=True)
        elif os.name == "nt":
            import ctypes
            msg = f"Sei aggiornato: versione {s['current']}." if not s.get("error") else f"Non riesco a controllare: {s['error']}"
            ctypes.windll.user32.MessageBoxW(0, msg, "QOA", 0x40 | 0x40000)

    M, I = pystray.Menu, pystray.MenuItem
    menu = M(
        I("Apri dashboard", lambda *_: webbrowser.open(_url()), default=True),
        I("Installa sul telefono (QR)", lambda *_: webbrowser.open(_url() + "/m/setup")),
        I("Avvia con Windows", toggle_startup, checked=lambda _i: _startup(None), enabled=os.name == "nt"),
        M.SEPARATOR,
        I("Cerca aggiornamenti", check_now),
        I("Cartella dei dati e log", open_path(log)),
        I(f"QOA v{__version__}", None, enabled=False),
        I("Esci", quit_),
    )
    icon = pystray.Icon("QOA", icon_image(), f"QOA v{__version__}", menu)
    threading.Thread(target=watch, daemon=True).start()
    threading.Thread(target=update_loop, daemon=True).start()
    icon.run()
    return 0


def cmd_configure(args: list[str]) -> int:
    """Usato dal Setup: applica le scelte della procedura guidata (file JSON temporaneo, cancellato subito dopo la lettura).
    Chiavi: server, port, password, phone (bool), pbi_tenant_id, pbi_client_id."""
    import json
    from query_optimizer import config_store as cs
    from query_optimizer.auth import hash_password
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
    log = []
    upd = {}
    if str(data.get("server", "")).strip():
        upd["server"] = str(data["server"]).strip()
    if str(data.get("port", "")).strip().isdigit():
        upd["port"] = int(data["port"])
    for k in ("pbi_tenant_id", "pbi_client_id"):
        if str(data.get(k, "")).strip():
            upd[k] = str(data[k]).strip()
    if upd.get("pbi_client_id"):
        upd["pbi_enabled"] = True
    pw = str(data.get("password") or "")
    if len(pw) >= 8:
        upd.update(auth_password_hash=hash_password(pw), auth_password="")
        log.append("password impostata")
    if data.get("phone"):
        if len(pw) >= 8 or cs.read_raw(cs.config_path()).get("auth_password_hash"):
            upd["host"] = "0.0.0.0"
            log.append("accesso da rete attivo (0.0.0.0)")
        else:
            log.append("accesso da rete NON attivato: serve una password di almeno 8 caratteri")
    try:
        cs.save(upd)
        log.append("impostazioni salvate: " + ", ".join(k for k in upd if "password" not in k))
    except Exception as e:  # noqa: BLE001
        log.append(f"ERRORE salvataggio: {e}")
    if data.get("phone"):
        try:
            import make_cert
            make_cert.main([])
            log.append("certificato HTTPS creato")
        except Exception as e:  # noqa: BLE001
            log.append(f"certificato non creato: {e}")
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
    procs = []
    for s in servers:
        cfg = {**base, **spec.get("common", {}), "server": s["server"], "port": s["port"],
               "db_path": str(root / "data" / s["name"] / "monitor.sqlite"),
               "peers": [{"name": o["name"], "url": f"{host}:{o['port']}", **({"token": base["auth_token"]} if base.get("auth_token") else {})} for o in servers if o is not s]}
        cfg.update({k: v for k, v in s.items() if k not in ("name", "server", "port")})
        cf = out / f"{s['name']}.json"
        cf.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        procs.append(subprocess.Popen(self_cmd("supervisor", "--config", str(cf), "--port", str(s["port"])), cwd=root))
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
    if not argv or (argv[0] == "--demo"):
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


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
