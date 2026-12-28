"""Aggiornamento dall'icona vicino all'orologio: scelte pure di qoa_exe e apertura della finestra da /sql#aggiorna."""
import sys
import types
from pathlib import Path

import qoa_exe

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "query_optimizer" / "static"


def stato(**kw):
    return {"enabled": True, "available": True, "latest": "9.9.1", "current": "9.9.0", "skipped": False, "show_popup": True,
            "installable": True, "url": "https://example.invalid/release", "error": None, **kw}


def test_voce_di_menu():
    assert qoa_exe.update_menu_version(stato()) == "9.9.1"
    assert qoa_exe.update_menu_version(stato(show_popup=False, snoozed=True)) == "9.9.1"      # rimandata: la voce resta
    assert qoa_exe.update_menu_version(stato(skipped=True)) == ""
    assert qoa_exe.update_menu_version(stato(available=False)) == ""


def test_notifica_automatica_una_volta_e_mai_doppia():
    assert qoa_exe.update_should_notify(stato(), None)
    assert not qoa_exe.update_should_notify(stato(), "9.9.1")
    assert not qoa_exe.update_should_notify(stato(show_popup=False), None)     # già mostrata, rimandata o saltata


def test_cosa_fa_il_clic():
    assert qoa_exe.update_action(stato(), True) == "dashboard"
    assert qoa_exe.update_action(stato(), False) == "box"
    assert qoa_exe.update_action(stato(installable=False), True) == "release"
    assert qoa_exe.update_action(stato(installable=False, url=None), False) == "box"


def test_frasi_quando_non_c_e_niente():
    assert qoa_exe.update_nothing_new(stato(available=False)) == "Sei aggiornato: versione 9.9.0."
    assert "Non riesco a controllare: rete" == qoa_exe.update_nothing_new(stato(available=False, error="rete"))
    assert "spento" in qoa_exe.update_nothing_new(stato(available=False, enabled=False))


def test_notifica_con_riserva():
    sent, fallback = [], []

    class Ok:
        def notify(self, text, title):
            sent.append((title, text))

    class No:
        def notify(self, text, title):
            raise NotImplementedError

    qoa_exe.tray_notify(Ok(), "ciao", lambda: fallback.append(1))
    assert sent == [("QOA", "ciao")] and not fallback
    qoa_exe.tray_notify(No(), "ciao", lambda: fallback.append(1))
    qoa_exe.tray_notify(None, "ciao", lambda: fallback.append(1))              # icona non ancora pronta
    assert fallback == [1, 1]


def test_indirizzo_aggiorna_gestito_e_non_perso():
    js = (STATIC / "updatepop.js").read_text(encoding="utf-8")
    assert "location.hash === '#aggiorna'" in js and "'menu'" in js
    assert '"/sql#aggiorna"' in (ROOT / "qoa_exe.py").read_text(encoding="utf-8")
    from query_optimizer.auth import LOGIN_HTML
    assert "this.action='/login'+location.hash" in LOGIN_HTML                               # il modulo di accesso non perde l'hash
    assert "location.replace('/sql'+h)" in (STATIC / "home.html").read_text(encoding="utf-8")
    sql = (STATIC / "index.html").read_text(encoding="utf-8")
    assert sql.index("/static/updatepop.js") < sql.index("/static/v7.js")        # letto prima che la navigazione lo tolga


def test_icona_con_pystray_finto(tmp_path, monkeypatch):
    """Il menu vero di cmd_tray: controllo automatico, voce «Installa QOA X…», «Cerca aggiornamenti» (senza Windows)."""
    seen = {"notify": [], "open": [], "menu": 0, "targets": {}}

    class Item:
        def __init__(self, text, action=None, **kw):
            self.text, self.action, self.kw = text, action, kw

        def label(self):
            return self.text(self) if callable(self.text) else self.text

        def shown(self):
            v = self.kw.get("visible", True)
            return v(self) if callable(v) else v

    class Menu:
        SEPARATOR = Item("-")

        def __init__(self, *items):
            self.items = items

    class Icon:
        def __init__(self, name, image, title, menu):
            self.menu = menu

        def notify(self, text, title):
            seen["notify"].append(text)

        def update_menu(self):
            seen["menu"] += 1

        def run(self):
            entry = next(i for i in self.menu.items if i.label().startswith("Installa QOA"))
            assert not entry.shown()

            class Stop(Exception):
                pass

            def sleep(seconds):
                if seconds == 10:                       # fine del primo giro del controllo automatico
                    raise Stop

            monkeypatch.setattr(qoa_exe.time, "sleep", sleep)
            try:
                seen["targets"]["update_loop"]()
            except Stop:
                pass
            assert entry.shown() and entry.label() == "Installa QOA 9.9.1…"
            assert "9.9.1" in seen["notify"][-1] and not seen["open"]
            entry.action(self, entry)
            check = next(i for i in self.menu.items if i.label() == "Cerca aggiornamenti")
            check.action(self, check)
            monkeypatch.setattr(selfupdate, "status", lambda cfg, force=False: stato(available=False))
            check.action(self, check)
            assert not entry.shown() and seen["notify"][-1] == "Sei aggiornato: versione 9.9.0."

    class Thread:
        def __init__(self, target, daemon=None):
            seen["targets"][target.__name__] = target

        def start(self):
            pass

        def join(self):
            pass

    pil = types.ModuleType("PIL")
    pil.Image = types.SimpleNamespace(open=lambda p: None, new=lambda *a: None)
    monkeypatch.setitem(sys.modules, "PIL", pil)
    monkeypatch.setitem(sys.modules, "pystray", types.SimpleNamespace(Menu=Menu, MenuItem=Item, Icon=Icon))
    from query_optimizer import selfupdate
    monkeypatch.setattr(selfupdate, "status", lambda cfg, force=False: stato())
    monkeypatch.setattr(selfupdate, "mark_prompted", lambda v: seen.setdefault("prompted", v))
    answers = iter([False])                             # all'avvio non è già in esecuzione, poi risponde
    monkeypatch.setattr(qoa_exe, "_alive", lambda *a: next(answers, True))
    monkeypatch.setattr(qoa_exe, "_url", lambda: "http://127.0.0.1:1")
    monkeypatch.setattr(qoa_exe, "_cfg", lambda: None)
    monkeypatch.setattr(qoa_exe, "_detach_from_console", lambda args: False)
    monkeypatch.setattr(qoa_exe, "_hide_console", lambda: None)
    monkeypatch.setattr(qoa_exe, "_tray_log", lambda msg: None)
    monkeypatch.setattr(qoa_exe, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(qoa_exe.threading, "Thread", Thread)
    monkeypatch.setattr(qoa_exe.webbrowser, "open", lambda url: seen["open"].append(url))
    assert qoa_exe.cmd_tray([]) == 0
    assert seen["open"] == ["http://127.0.0.1:1/sql#aggiorna"] * 2 and seen["prompted"] == "9.9.1"
