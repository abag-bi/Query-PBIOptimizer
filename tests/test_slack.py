import json
import time
import urllib.error

import pytest
from fastapi.testclient import TestClient

from query_optimizer import slack as sl
from query_optimizer.app import create_app
from query_optimizer.config import Config, load_config
from query_optimizer.notifier import Notifier
from query_optimizer.slack import SlackNotifier

HOOK = "https://hooks.slack.com/services/T000/B000/SECRETSECRET"
TOKEN = "xoxb-123-456-abcdefSECRET"


def mk(**kw):
    c = Config(demo=True, slack_enabled=True, slack_mode="webhook", slack_webhook_url=HOOK, slack_min_severity="warning")
    for k, v in kw.items():
        setattr(c, k, v)
    return SlackNotifier(c)


def alert(sev="critical", kind="blocking", msg="Blocco di 120s", **kw):
    return {"kind": kind, "severity": sev, "message": msg, **kw}


def at(h, m=0):
    return time.mktime((2026, 12, 2, h, m, 0, 0, 0, -1))


def test_validate_settings_rules():
    sl.validate_settings({})
    sl.validate_settings({"slack_enabled": True, "slack_mode": "webhook", "slack_webhook_url": HOOK})
    with pytest.raises(ValueError):
        sl.validate_settings({"slack_enabled": True, "slack_mode": "webhook", "slack_webhook_url": "http://evil.example/x"})
    with pytest.raises(ValueError):
        sl.validate_settings({"slack_enabled": True, "slack_mode": "bot", "slack_bot_token": "abc", "slack_channel": "#a"})
    with pytest.raises(ValueError):
        sl.validate_settings({"slack_enabled": True, "slack_mode": "bot", "slack_bot_token": TOKEN, "slack_channel": ""})
    with pytest.raises(ValueError):
        sl.validate_settings({"slack_quiet_from": "22:00", "slack_quiet_to": ""})
    with pytest.raises(ValueError):
        sl.validate_settings({"slack_quiet_from": "25:00", "slack_quiet_to": "07:00"})


def test_wants_severity_and_kinds():
    n = mk(slack_kinds=["blocking"])
    assert n.wants(alert("critical")) and not n.wants(alert("info")) and not n.wants(alert("critical", kind="disk"))
    assert mk().wants(alert("warning", kind="anything"))
    assert not mk(slack_min_severity="critical").wants(alert("warning"))


def test_quiet_hours_cross_midnight():
    n = mk(slack_quiet_from="22:00", slack_quiet_to="07:00")
    assert n.in_quiet(at(23)) and n.in_quiet(at(3)) and not n.in_quiet(at(12))
    n2 = mk(slack_quiet_from="12:00", slack_quiet_to="14:00")
    assert n2.in_quiet(at(13)) and not n2.in_quiet(at(15))
    assert not mk().in_quiet(at(3))


def test_quiet_hold_then_digest(monkeypatch):
    n = mk(slack_quiet_from="22:00", slack_quiet_to="07:00", slack_quiet_min_severity="critical")
    sent = []
    monkeypatch.setattr(n, "_post", lambda t, b, *a, **k: sent.append(t))
    n.notify_anomaly(alert("warning", msg="uno"), now=at(23))
    n.notify_anomaly(alert("warning", msg="due"), now=at(2))
    assert sent == [] and n.status()["held"] == 2
    n.flush_held(at(3))          # still quiet
    assert sent == []
    n.flush_held(at(8))
    assert len(sent) == 1 and "2 avvisi" in sent[0] and n.status()["held"] == 0


def test_critical_passes_quiet_hours(monkeypatch):
    n = mk(slack_quiet_from="22:00", slack_quiet_to="07:00")
    done = []
    monkeypatch.setattr(n, "_deliver", lambda *a: done.append(a))
    n.notify_anomaly(alert("critical"), now=at(23))
    time.sleep(0.2)
    assert len(done) == 1


def test_build_blocks_and_mention():
    n = mk(slack_mention="<!channel>", public_url="https://qoa.local")
    t, b = n.build(alert("critical"), 7, {"id": 3, "title": "Blocco", "root_cause": "sp_x", "suggestion": "controlla"})
    assert "<!channel>" in b[0]["text"]["text"] and b[1]["type"] == "context" and b[-1]["elements"][0]["url"].endswith("#notif=7")
    t2, b2 = n.build(alert("critical"), 7, None, reminder=True)
    assert "<!channel>" not in b2[0]["text"]["text"] and "PROMEMORIA" in b2[0]["text"]["text"]
    _, b3 = n.build(alert("warning"), 7, None)
    assert "<!channel>" not in b3[0]["text"]["text"]


def test_webhook_condenses_per_incident(monkeypatch):
    n = mk(slack_group_window_min=15)
    monkeypatch.setattr(n, "_incident", lambda a: {"id": 5, "title": "t"})
    sent = []
    monkeypatch.setattr(n, "_post", lambda t, b, *a, **k: sent.append(b[0]["text"]["text"]))
    t0 = time.time()
    n._deliver(alert("warning"), 1, False, t0)
    n._deliver(alert("warning"), 2, False, t0 + 60)
    n._deliver(alert("warning"), 3, False, t0 + 120)
    assert len(sent) == 1
    n._deliver(alert("warning"), 4, False, t0 + 16 * 60)
    assert len(sent) == 2 and "+2 eventi correlati" in sent[1]
    n._deliver(alert("critical"), 5, False, t0 + 17 * 60)     # escalation bypasses the window
    assert len(sent) == 3


def test_bot_mode_threads(monkeypatch):
    n = mk(slack_mode="bot", slack_bot_token=TOKEN, slack_channel="#db", slack_webhook_url="")
    monkeypatch.setattr(n, "_incident", lambda a: {"id": 9, "title": "t"})
    calls = []

    def post(t, b, thread_ts=None, broadcast=False):
        calls.append((thread_ts, broadcast))
        return "111.222"
    monkeypatch.setattr(n, "_post", post)
    n._deliver(alert("warning"), 1, False, time.time())
    n._deliver(alert("critical"), 2, False, time.time())
    assert calls == [(None, False), ("111.222", True)]


class _Resp:
    def __init__(self, body): self.body = body
    def read(self): return self.body


def test_test_button_webhook_and_bot(monkeypatch):
    seen = []
    monkeypatch.setattr(sl.urllib.request, "urlopen", lambda req, timeout=0: (seen.append(req), _Resp(b"ok"))[1])
    assert mk().test()["ok"] is True and seen[0].full_url == HOOK

    def bot_open(req, timeout=0):
        seen.append(req)
        return _Resp(json.dumps({"ok": True, "team": "Amilon", "user": "qoa", "ts": "1.2"}).encode())
    monkeypatch.setattr(sl.urllib.request, "urlopen", bot_open)
    r = mk(slack_mode="bot", slack_bot_token=TOKEN, slack_channel="#db", slack_webhook_url="").test()
    assert r["ok"] and "Amilon" in r["detail"]
    assert not mk(slack_enabled=False).test()["ok"]


def test_errors_never_leak_secrets(monkeypatch):
    n = mk()
    def boom(req, timeout=0):
        raise urllib.error.URLError(f"cannot reach {HOOK} {TOKEN}")
    monkeypatch.setattr(sl.urllib.request, "urlopen", boom)
    r = n.test()
    assert not r["ok"] and "SECRET" not in r["detail"]
    def http(req, timeout=0):
        raise urllib.error.HTTPError(HOOK, 404, "nf", {}, None)
    monkeypatch.setattr(sl.urllib.request, "urlopen", http)
    r = n.test()
    assert "SECRET" not in json.dumps(r) and "SECRET" not in json.dumps(n.status())
    nb = mk(slack_mode="bot", slack_bot_token=TOKEN, slack_channel="#db")
    monkeypatch.setattr(sl.urllib.request, "urlopen", lambda req, timeout=0: _Resp(
        b'{"ok": true, "team": "T", "user": "u"}' if req.full_url.endswith("auth.test") else b'{"ok": false, "error": "not_in_channel"}'))
    r = nb.test()
    assert not r["ok"] and "invita" in r["detail"].lower() and "SECRET" not in json.dumps(nb.status())


def test_notifier_channels_and_report(monkeypatch):
    cfg = Config(demo=True, slack_enabled=True, slack_webhook_url=HOOK)
    nt = Notifier(cfg)
    assert nt.channels()["slack"] is True
    got = []
    monkeypatch.setattr(nt.slack, "send_text", lambda *a, **k: got.append(a))
    nt.send("Report", "testo", slack=True)
    assert got


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"server": "SRV1"}))
    cfg = load_config(str(path))
    cfg.demo, cfg.db_path, cfg.claude_backend = True, str(tmp_path / "t.sqlite"), "off"
    return cfg, path, TestClient(create_app(cfg, start_collector=False), follow_redirects=False)


def test_settings_roundtrip_hides_secret_and_validates(env):
    cfg, path, c = env
    assert c.put("/api/settings", json={"slack_enabled": True, "slack_webhook_url": "http://bad"}).status_code == 400
    assert c.put("/api/settings", json={"slack_enabled": True, "slack_mode": "webhook", "slack_webhook_url": HOOK}).status_code == 200
    j = c.get("/api/settings").json()
    assert j["values"]["slack_webhook_url"] == {"set": True} and "SECRETSECRET" not in json.dumps(j)
    assert any(g["id"] == "slack" for g in j["groups"])
    assert cfg.slack_webhook_url == HOOK


def test_slack_endpoints(env, monkeypatch):
    cfg, path, c = env
    cfg.slack_enabled, cfg.slack_webhook_url = True, HOOK
    from query_optimizer import slack as s
    monkeypatch.setattr(s.urllib.request, "urlopen", lambda req, timeout=0: _Resp(b"ok"))
    app_c = c.app
    r = c.post("/api/notify/slack/test")
    assert r.status_code == 200
    assert "SECRET" not in r.text
    st = c.get("/api/notify/slack/status")
    assert st.status_code == 200 and "SECRET" not in st.text


def test_workflow_builder_webhook_flat_payload(monkeypatch):
    wf = "https://hooks.slack.com/triggers/T000/123/SECRETWF"
    sl.validate_settings({"slack_enabled": True, "slack_mode": "webhook", "slack_webhook_url": wf})
    seen = []
    monkeypatch.setattr(sl.urllib.request, "urlopen", lambda req, timeout=0: (seen.append(req), _Resp(b'{"ok":true}'))[1])
    n = mk(slack_webhook_url=wf)
    n.cfg.public_url = "https://qoa.local:8443"
    assert n.test()["ok"] is True
    body = json.loads(seen[0].data)
    assert set(body) == {"text", "link"} and "blocks" not in body and "prova" in body["text"]
    seen.clear()
    n._post(*n.build(alert(), 7, None))
    assert json.loads(seen[0].data)["link"].endswith("#notif=7")
    monkeypatch.setattr(sl.urllib.request, "urlopen", lambda req, timeout=0: _Resp(b'{"ok":false}'))
    with pytest.raises(RuntimeError):
        n._post("x", [])


def test_settings_service_page_does_not_reuse_update_popup_id():
    """Regression: #updBox is the fixed full-screen update popup (updatepop.js); the settings page must use another id."""
    import pathlib
    st = pathlib.Path(__file__).resolve().parent.parent / "query_optimizer" / "static"
    assert 'id="updBox"' not in (st / "index.html").read_text(encoding="utf-8")
    assert "$('updBox')" not in (st / "v6.js").read_text(encoding="utf-8")
