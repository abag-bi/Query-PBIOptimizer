"""v9.3: finestra Impostazioni rifatta, avvio senza console, niente seconda scheda del browser dopo un aggiornamento."""
import json
import time
from dataclasses import fields as dc_fields
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from query_optimizer import settings_schema as ss
from query_optimizer.app import create_app
from query_optimizer.config import Config, load_config

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "query_optimizer" / "static"


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"server": "SRV1"}))
    cfg = load_config(str(path))
    cfg.demo, cfg.db_path, cfg.claude_backend = True, str(tmp_path / "t.sqlite"), "off"
    return cfg, path, TestClient(create_app(cfg, start_collector=False), follow_redirects=False)


# ---------------------------------------------------------------- schema
def test_every_field_is_a_config_field_and_every_group_is_in_the_menu():
    names = {f.name for f in dc_fields(Config)}
    assert set(ss.FIELDS) <= names
    in_menu = [i for _, ids in ss.MENU for i in ids]
    assert len(in_menu) == len(set(in_menu))
    assert set(in_menu) == {g["id"] for g in ss.GROUPS} | set(ss.PAGES)
    assert all(g.get("desc") and g.get("menu") for g in ss.GROUPS)


def test_conditions_and_options_are_consistent():
    for k, f in ss.FIELDS.items():
        for dep, want in (f.get("when") or {}).items():
            assert dep in ss.FIELDS, f"{k}: condizione su campo sconosciuto {dep}"
            if ss.FIELDS[dep]["type"] == "choice" and want != "*":
                for w in (want if isinstance(want, list) else [want]):
                    assert w in ss.FIELDS[dep]["choices"], f"{k}: valore {w} non tra le scelte di {dep}"
        for val, label in f.get("options") or []:
            assert label
            if f["type"] == "choice":
                assert val in f["choices"]
            if f["type"] == "int":
                assert f.get("min", -10**9) <= val <= f.get("max", 10**9)
        if f["type"] == "choice" and f.get("options"):
            assert {v for v, _ in f["options"]} == set(f["choices"]), f"{k}: ogni scelta deve avere un'etichetta"


def test_every_alert_kind_used_by_incidents_can_be_picked_for_slack():
    from query_optimizer.incidents import LABEL
    picks = {v for v, _ in ss.FIELDS["slack_kinds"]["options"]}
    assert set(LABEL) <= picks


# ---------------------------------------------------------------- API
def test_settings_returns_menu_pages_and_channels(env):
    cfg, path, c = env
    j = c.get("/api/settings").json()
    assert j["menu"][0] == ["", ["home"]] and j["pages"]["access"] == "Password e utenti"
    assert set(j["channels"]) == {"slack", "webhook", "email", "push"}


def test_list_from_tick_boxes_and_int_from_menu_are_saved(env):
    cfg, path, c = env
    r = c.put("/api/settings", json={"slack_kinds": ["blocking", "long_running"], "report_weekly_day": "4", "report_daily_hour": "-1"})
    assert r.status_code == 200
    assert cfg.slack_kinds == ["blocking", "long_running"] and cfg.report_weekly_day == 4 and cfg.report_daily_hour == -1


def test_login_turning_settings_save(env):
    """auth_ldap_server e auth_token accendono il login: la prova nel browser si ferma lì, qui si controlla il salvataggio."""
    cfg, path, c = env
    assert c.put("/api/settings", json={"auth_ldap_server": "ldaps://dc.test.local", "auth_ldap_domain": "TEST"}).status_code == 200
    assert json.loads(path.read_text())["auth_ldap_server"] == "ldaps://dc.test.local"
    assert c.put("/api/settings", json={"auth_ldap_server": "dc.test.local"}).status_code in (400, 401)


def test_notify_test_single_channel(env, monkeypatch):
    cfg, path, c = env
    r = c.post("/api/notify/test?channel=email").json()
    assert r["ok"] is False and "SMTP" in r["detail"]
    cfg.notify_webhook_url = "https://example.invalid/hook/SECRETPART"
    import urllib.error
    from query_optimizer import notifier
    monkeypatch.setattr(notifier.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("rete chiusa")))
    r = c.post("/api/notify/test?channel=webhook").json()
    assert r["ok"] is False and "rete chiusa" in r["detail"] and "SECRETPART" not in r["detail"]
    monkeypatch.setattr(notifier.urllib.request, "urlopen", lambda *a, **k: type("R", (), {"read": lambda self: b"1"})())
    assert c.post("/api/notify/test?channel=webhook").json() == {"ok": True, "detail": "Messaggio di prova inviato a Teams."}


def test_health_reports_an_open_dashboard_tab(env):
    cfg, path, c = env
    assert c.get("/api/health").json()["browser_seen_sec"] is None
    c.get("/api/me", headers={"User-Agent": "Mozilla/5.0 Chrome", "Referer": "http://x/m/"})        # app telefono: non conta
    assert c.get("/api/health").json()["browser_seen_sec"] is None
    c.get("/api/me", headers={"User-Agent": "Mozilla/5.0 Chrome", "Referer": "http://x/sql"})
    assert c.get("/api/health").json()["browser_seen_sec"] < 5


# ---------------------------------------------------------------- avvio
def test_tray_does_not_open_a_second_tab(monkeypatch):
    import qoa_exe
    opened = []
    monkeypatch.setattr(qoa_exe, "_alive", lambda timeout=2: True)
    monkeypatch.setattr(qoa_exe.webbrowser, "open", lambda u: opened.append(u))
    monkeypatch.setattr(qoa_exe, "_browser_seen", lambda max_age=12: True)
    assert qoa_exe.open_when_ready(wait_tab=3) is False and not opened
    monkeypatch.setattr(qoa_exe, "_browser_seen", lambda max_age=12: False)
    monkeypatch.setattr(qoa_exe.time, "sleep", lambda s: None)
    assert qoa_exe.open_when_ready(wait_tab=0.01) is True and len(opened) == 1


def test_console_hidden_and_update_restart_without_browser():
    assert '"--hide-console", "hide-early"' in (ROOT / "build_exe.py").read_text(encoding="utf-8")
    iss = (ROOT / "installer" / "QOA.iss").read_text(encoding="utf-8")
    assert 'Parameters: "--no-browser"; Flags: nowait skipifnotsilent' in iss
    su = (ROOT / "query_optimizer" / "selfupdate.py").read_text(encoding="utf-8")
    assert '"QOA.exe"), "--no-browser"]' in su
    src = (ROOT / "qoa_exe.py").read_text(encoding="utf-8")
    assert 'argv[0] in ("--demo", "--no-browser")' in src and "_detach_from_console(args)" in src and "_show_console()" in src


def test_weekly_report_runs_without_the_daily_one(tmp_path):
    from query_optimizer.collector import Collector
    from query_optimizer.sources import DemoSource
    from query_optimizer.storage import Storage
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="off")
    col = Collector(cfg, Storage(cfg.db_path), DemoSource(cfg))
    t = time.mktime((2026, 12, 17, 8, 5, 0, 0, 0, -1))          # giovedì alle 08:05
    cfg.report_daily_hour, cfg.report_weekly_day = -1, time.localtime(t).tm_wday
    col._scheduled_reports(t)
    files = [f.name for f in (tmp_path / "reports").glob("*.md")]
    assert any(f.startswith("weekly") for f in files) and not any(f.startswith("daily") for f in files)


# ---------------------------------------------------------------- pagina
def test_settings_page_has_no_leftovers():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "settings.js").read_text(encoding="utf-8")
    v6 = (STATIC / "v6.js").read_text(encoding="utf-8")
    assert '<script src="/static/settings.js"></script>' in html and "let SET=null" not in html
    assert "python manage.py" not in html + js and "Scegli lo zip" not in v6 and 'id="updBox"' not in html + js
    for gid in {g["id"] for g in ss.GROUPS}:
        assert gid in json.dumps(ss.MENU)
    assert "onclick=" not in js        # gestori con addEventListener: niente testo dell'utente dentro gli attributi


def test_power_bi_alerts_have_italian_titles_and_group_by_dataset():
    from query_optimizer.incidents import LABEL, entities
    for k in ("pbi_refresh_failed", "pbi_refresh_long", "pbi_sla", "ssis_failures", "ssas_long"):
        assert k in LABEL and "_" not in LABEL[k]
    assert "pbi:abc" in entities("pbi_refresh_long", {"dataset_id": "abc", "dataset": "Vendite"})


def test_ui_shows_severity_in_italian_and_no_english_alert_text():
    src = (ROOT / "query_optimizer" / "anomaly.py").read_text(encoding="utf-8")
    for en in ("is blocking", "running for", "holds a transaction", "waiting for a memory", "Write latency", "failed (started"):
        assert en not in src
    js = (ROOT / "query_optimizer" / "static" / "incidents.js").read_text(encoding="utf-8")
    assert "sevL" in js and "esc(x.severity)" not in js


def test_old_incident_titles_get_relabelled(tmp_path):
    from query_optimizer.storage import Storage
    from query_optimizer import incidents
    db = Storage(str(tmp_path / "x.db"))
    db.execute("INSERT INTO incidents(first_ts,last_ts,status,severity,title,chain,kinds,entities,n_events) VALUES(1,1,'open','warning','pbi_refresh_long (+2 eventi)','[]','[]','[]',3)")
    assert incidents.relabel(db) == 1
    assert db.query("SELECT title FROM incidents")[0]["title"] == "Refresh Power BI lungo (+2 eventi)"


def test_collector_start_relabels_old_incidents(tmp_path):
    from query_optimizer.config import Config
    from query_optimizer.storage import Storage
    from query_optimizer.collector import Collector
    cfg = Config(demo=True, db_path=str(tmp_path / "m.db"))
    db = Storage(cfg.db_path)
    db.execute("INSERT INTO incidents(first_ts,last_ts,status,severity,title,chain,kinds,entities,n_events) VALUES(1,1,'open','warning','pbi_sla','[]','[]','[]',1)")
    Collector(cfg, db)
    assert db.query("SELECT title FROM incidents")[0]["title"] == "Power BI in ritardo"
