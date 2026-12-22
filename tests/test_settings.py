import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from query_optimizer import config_store as cs
from query_optimizer.app import create_app
from query_optimizer.config import Config, load_config
from query_optimizer.secretbox import unprotect

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"server": "SRV1"}))
    cfg = load_config(str(path))
    cfg.demo, cfg.db_path, cfg.claude_backend = True, str(tmp_path / "t.sqlite"), "off"
    return cfg, path, TestClient(create_app(cfg, start_collector=False), follow_redirects=False)


def test_get_masks_secrets_and_lists_schema(env):
    cfg, path, c = env
    cfg.smtp_password = "topsecret"
    j = c.get("/api/settings").json()
    assert j["values"]["smtp_password"] == {"set": True} and "topsecret" not in json.dumps(j)
    assert j["values"]["server"] == "SRV1" and any(g["id"] == "claude" for g in j["groups"]) and j["version"]


def test_put_persists_applies_live_and_flags_restart(env):
    cfg, path, c = env
    r = c.put("/api/settings", json={"blocking_warn_sec": "45", "allow_kill": True, "port": 9000, "mail_to": "a@x.it\nb@x.it"}).json()
    assert set(r["changed"]) == {"blocking_warn_sec", "allow_kill", "port", "mail_to"} and r["restart_required"] == ["port"]
    saved = json.loads(path.read_text())
    assert saved["blocking_warn_sec"] == 45 and saved["server"] == "SRV1" and saved["mail_to"] == ["a@x.it", "b@x.it"]
    assert cfg.blocking_warn_sec == 45 and cfg.allow_kill is True            # live, no restart
    assert path.with_suffix(".json.bak").exists()
    assert c.get("/api/status").json()["allow_kill"] is True


def test_put_validation_errors_leave_file_untouched(env):
    cfg, path, c = env
    before = path.read_text()
    assert c.put("/api/settings", json={"blocking_warn_sec": "abc"}).status_code == 400
    assert c.put("/api/settings", json={"log_warn_pct": 99, "log_crit_pct": 90}).status_code == 400
    assert c.put("/api/settings", json={"nonsense": 1}).status_code == 400
    assert c.put("/api/settings", json={"host": "0.0.0.0"}).status_code == 400   # network without a password
    assert c.put("/api/settings", json={"ssas_servers": "not json"}).status_code == 400
    assert path.read_text() == before


def test_password_flow_login_and_lockout_protection(env):
    cfg, path, c = env
    assert c.post("/api/settings/password", json={"new": "short"}).status_code == 400
    r = c.post("/api/settings/password", json={"new": "long-enough-1"})
    assert r.status_code == 200 and "qoa_session" in r.cookies          # the user is not locked out by their own change
    stored = json.loads(path.read_text())
    assert unprotect(stored["auth_password_hash"]).startswith("pbkdf2$") and "long-enough-1" not in path.read_text()
    c.cookies.set("qoa_session", r.cookies["qoa_session"])
    assert c.post("/api/settings/password", json={"new": "another-pass-2", "current": "wrong"}).status_code == 403
    assert c.post("/api/settings/password", json={"new": "another-pass-2", "current": "long-enough-1"}).status_code == 200
    # now the network is allowed because a password exists; removing it afterwards is refused
    assert c.put("/api/settings", json={"host": "0.0.0.0"}).status_code == 200
    assert c.post("/api/settings/password", json={"remove": True, "current": "another-pass-2"}).status_code == 400
    # secrets: write, never echoed, clear
    assert c.put("/api/settings", json={"smtp_password": "pw"}).json()["changed"] == ["smtp_password"]
    assert c.put("/api/settings", json={"smtp_password": {"clear": True}}).status_code == 200 and cfg.smtp_password == ""


def test_restart_requires_supervisor(env, monkeypatch):
    _, _, c = env
    monkeypatch.delenv("QOA_SUPERVISED", raising=False)
    assert c.post("/api/settings/restart").json()["manual"] is True
    assert c.post("/api/settings/test-sql").json()["ok"] is True      # demo mode


def test_health_exposes_version_and_instance(env):
    _, _, c = env
    h = c.get("/api/health").json()
    assert h["version"] and len(h["instance"]) == 8


def run_manage(tmp_path, *args, input_=None):
    cfgf = tmp_path / "m.json"
    env = {"QOA_CONFIG": str(cfgf), "PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONUTF8": "1"}
    if os.name == "nt":      # senza SYSTEMROOT Windows non carica i socket
        env.update({k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA")})
    r = subprocess.run([sys.executable, str(ROOT / "manage.py"), *args], capture_output=True, text=True, encoding="utf-8", env=env, input=input_, timeout=60)
    return r, cfgf


def test_manage_set_show_and_errors(tmp_path):
    r, f = run_manage(tmp_path, "set", "blocking_warn_sec=50", "allow_kill=si")
    assert r.returncode == 0 and json.loads(f.read_text())["allow_kill"] is True
    r, _ = run_manage(tmp_path, "set", "blocking_warn_sec=xx")
    assert r.returncode == 1 and "numero non valido" in r.stdout
    r, _ = run_manage(tmp_path, "set", "host=0.0.0.0")
    assert r.returncode == 1 and "password" in r.stdout
    r, _ = run_manage(tmp_path, "show")
    assert "blocking_warn_sec" in r.stdout and "50" in r.stdout


def test_manage_wizard_and_doctor(tmp_path):
    # server, port, network=no, password=no, claude=off, kill=no, teams=no, check connection=no
    r, f = run_manage(tmp_path, "wizard", input_="SRVX\n9123\nn\nn\noff\nn\nn\nn\n")
    saved = json.loads(f.read_text()) if f.exists() else {}
    assert saved.get("server") == "SRVX" and saved.get("port") == 9123 and saved.get("claude_backend") == "off"
    r, _ = run_manage(tmp_path, "doctor")
    assert "Questa cartella" in r.stdout and "Porta 9123" in r.stdout
