"""v9: più server dalla dashboard, benvenuto al primo avvio, avviso accesso Power BI scaduto, app telefono a PC spento."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from query_optimizer.config import Config


@pytest.fixture
def cl(tmp_path, monkeypatch):
    import query_optimizer.app as appmod
    monkeypatch.setattr(appmod, "ROOT", tmp_path)
    monkeypatch.setenv("QOA_CONFIG", str(tmp_path / "config.json"))
    from query_optimizer.app import create_app
    c = Config(demo=False, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", port=8765)
    return TestClient(create_app(c, start_collector=False)), tmp_path


def test_servers_editor(cl):
    c, root = cl
    assert c.get("/api/servers").json()["exists"] is False
    bad = c.post("/api/servers", json={"servers": [{"name": "A", "server": "S1", "port": 8765}, {"name": "a", "server": "S2", "port": 8766}]})
    assert bad.status_code == 400                                        # nomi ripetuti
    assert c.post("/api/servers", json={"servers": [{"name": "x y", "server": "S", "port": 1}]}).status_code == 400
    ok = c.post("/api/servers", json={"servers": [{"name": "BI", "server": "AMLSQLBI", "port": 8765}, {"name": "DWH", "server": "S2", "port": 8766}]}).json()
    assert ok["multi"] and json.loads((root / "servers.json").read_text())["servers"][1]["name"] == "DWH"
    assert c.post("/api/servers", json={"servers": [{"name": "BI", "server": "AMLSQLBI", "port": 8765}]}).json()["multi"] is False
    assert not (root / "servers.json").exists()


def test_welcome_first_run(cl):
    c, root = cl
    assert c.get("/api/welcome").json()["show"] is True
    assert c.post("/api/welcome", json={"action": "apply", "password": "corta"}).status_code == 400
    r = c.post("/api/welcome", json={"action": "apply", "server": "SRV9", "password": "password123", "phone": False}).json()
    assert r["ok"] and any("password" in x for x in r["log"])
    cfg = json.loads((root / "config.json").read_text())
    assert cfg["server"] == "SRV9" and cfg["auth_password_hash"]
    assert c.get("/api/welcome").json()["show"] is False                 # una volta sola


def test_pbi_auth_expired_raises_alert(tmp_path):
    from query_optimizer.app import create_app
    c = Config(demo=False, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", pbi_enabled=True, pbi_client_id="cid", pbi_auth_mode="delegated")
    app = create_app(c, start_collector=False)
    eng = app.state.pbi
    eng.store.upsert_dataset({"id": "d1", "name": "Vendite"}, "w1", "WS", monitored=True)
    eng.client = lambda: (None, {"ok": False, "expired": True, "reason": "AADSTS70043", "why": "scaduta"})
    got = []
    eng.raise_fn = lambda a, now: got.append(a)
    eng.poll(); eng.poll()
    kinds = [a.get("kind") for a in got]
    assert kinds.count("pbi_auth") == 1                                 # una volta, non a ogni controllo


def test_phone_app_shows_saved_data_when_pc_is_off(cl):
    c, _ = cl
    html = c.get("/m/").text
    assert "PC di QOA spento o non raggiungibile" in html and "_saved" in html and "Riprova" in html


def test_new_scripts_have_no_native_dialogs(cl):
    c, _ = cl
    for f in ("welcome.js", "updatepop.js", "v6.js"):
        js = c.get("/static/" + f).text
        assert not re.search(r"(?<![.\w])(confirm|prompt|alert)\(", js), f
    assert "welcome.js" in c.get("/sql").text
