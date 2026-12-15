"""v8.6: aggiornamento da GitHub Releases."""
import json

import pytest

from query_optimizer import selfupdate as su
from query_optimizer.config import Config


class Resp:
    def __init__(self, status=200, data=None, content=b""):
        self.status_code, self._d, self._c = status, data, content

    def json(self): return self._d
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)
    def iter_content(self, n): yield self._c
    def __enter__(self): return self
    def __exit__(self, *a): return False


def rel(ver="99.0.0"):
    return {"tag_name": "v" + ver, "body": "Novità", "html_url": "https://github.com/x/y/releases/tag/v" + ver, "assets": [
        {"name": "QOA.exe", "url": "https://api/x/1", "size": 3},
        {"name": f"QOA-Setup-{ver}.exe", "url": "https://api/x/2", "size": 3, "digest": None}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(su, "ROOT", tmp_path)
    import requests
    calls = []
    def fake_get(url, headers=None, **kw):
        calls.append((url, headers))
        return Resp(200, rel(), b"abc") if "releases/latest" in url else Resp(200, None, b"abc")
    monkeypatch.setattr(requests, "get", fake_get)
    return calls


def cfg(**kw):
    return Config(**{"update_repo": "o/r", "update_token": "tok", **kw})


def test_parse_and_asset():
    assert su.parse_tag("v8.5.7") == "8.5.7" and su.parse_tag("") == ""
    assert su.pick_asset(rel()["assets"])["name"] == "QOA-Setup-99.0.0.exe"
    assert su.pick_asset([{"name": "QOA.exe"}]) is None


def test_status_available_and_token_sent(env):
    s = su.status(cfg(), force=True)
    assert s["available"] and s["latest"] == "99.0.0" and s["show_popup"] and not s["installable"]   # non frozen
    assert env[0][1]["Authorization"] == "Bearer tok"
    s2 = su.status(cfg())                      # entro l'intervallo: nessuna nuova chiamata
    assert len(env) == 1 and s2["available"]


def test_same_version_not_available(env, monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda url, **k: Resp(200, rel("0.0.1")))
    assert not su.status(cfg(), force=True)["available"]


def test_skip_and_snooze(env):
    su.status(cfg(), force=True)
    su.skip("99.0.0")
    s = su.status(cfg())
    assert s["available"] and s["skipped"] and not s["show_popup"]
    su.skip("")                                 # una versione ancora più nuova ricompare
    su.snooze(24)
    assert su.status(cfg())["snoozed"] and not su.status(cfg())["show_popup"]


def test_disabled_and_errors(env, monkeypatch):
    assert not su.status(Config(update_check=False), force=True)["enabled"]
    import requests
    monkeypatch.setattr(requests, "get", lambda url, **k: Resp(404))
    s = su.status(cfg(update_token=""), force=True)
    assert not s["available"] and "token" in s["error"]


def test_download_checks_size_and_digest(env, tmp_path):
    import hashlib
    a = {"name": "QOA-Setup-1.exe", "api_url": "https://api/x/2", "size": 3, "digest": "sha256:" + hashlib.sha256(b"abc").hexdigest()}
    assert su.download(cfg(), a, tmp_path / "d").read_bytes() == b"abc"
    with pytest.raises(RuntimeError):
        su.download(cfg(), {**a, "size": 9}, tmp_path / "d")
    with pytest.raises(RuntimeError):
        su.download(cfg(), {**a, "digest": "sha256:00"}, tmp_path / "d")


def test_endpoints_and_page(env, tmp_path):
    from fastapi.testclient import TestClient
    from query_optimizer.app import create_app
    c = Config(demo=False, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", update_repo="o/r")
    cl = TestClient(create_app(c, start_collector=False))
    assert cl.post("/api/update/gh/check").json()["available"]
    assert cl.get("/api/update/gh").json()["show_popup"]
    cl.post("/api/update/gh/later", json={"hours": 24})
    assert not cl.get("/api/update/gh").json()["show_popup"]
    assert cl.post("/api/update/gh/install").json()["ok"] is False      # non frozen: spiega perché
    for page in ("/sql", "/pbi"):
        assert "updatepop.js" in cl.get(page).text
    js = cl.get("/static/updatepop.js").text
    assert "Installa ora e riavvia" in js and "Salta questa versione" in js and "Più tardi" in js
    assert not __import__("re").search(r"(?<![.\w])(confirm|prompt|alert)\(", js)


def test_settings_have_update_group():
    from query_optimizer.settings_schema import FIELDS, SECRETS
    assert {"update_check", "update_repo", "update_token", "update_interval_hours"} <= set(FIELDS) and "update_token" in SECRETS
