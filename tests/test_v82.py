"""v8.2: app per telefono (/m/), notifiche per dispositivo, login dal telefono, HTTPS."""
import json
import ssl
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from query_optimizer import auth as auth_mod
from query_optimizer import config_store, localurl
from query_optimizer.app import create_app
from query_optimizer.config import Config
from query_optimizer.push import PushManager
from query_optimizer.storage import Storage

ROOT = Path(__file__).resolve().parents[1]
DESK = {"endpoint": "https://push.example/desk", "keys": {"p256dh": "BPkey", "auth": "a1"}}
PHONE = {"endpoint": "https://push.example/phone", "keys": {"p256dh": "BPkey2", "auth": "a2"}}


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)

    def endpoints(self):
        return [c["subscription_info"]["endpoint"] for c in self.calls]


class SyncThread:
    def __init__(self, target, args=(), daemon=None):
        self.t, self.a = target, args

    def start(self):
        self.t(*self.a)


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"))


@pytest.fixture
def client(cfg):
    return TestClient(create_app(cfg, start_collector=False))


def _anomaly(sev, kind="blocking"):
    return {"severity": sev, "kind": kind, "message": "test", "key": kind + sev}


# ---------------- app shell
def test_mobile_pages_and_manifest(client):
    r = client.get("/m/")
    assert r.status_code == 200 and "Registro" in r.text and '/m/manifest.webmanifest' in r.text
    assert client.get("/m", follow_redirects=False).status_code == 307
    man = client.get("/m/manifest.webmanifest")
    assert man.headers["content-type"].startswith("application/manifest+json")
    m = man.json()
    assert m["start_url"] == "/m/" and m["scope"] == "/m/" and m["display"] == "standalone"
    sizes = {i["sizes"] for i in m["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for i in m["icons"]:
        assert client.get(i["src"]).status_code == 200
    sw = client.get("/m/sw.js")
    assert sw.status_code == 200 and sw.headers["service-worker-allowed"] == "/m/" and "javascript" in sw.headers["content-type"]
    assert client.get("/m/icon-64.png").status_code == 404
    assert client.get("/m/ca.crt").status_code == 404     # no certificate made yet


def test_mobile_summary(client):
    s = client.get("/api/mobile/summary").json()
    for k in ("server", "metrics", "open_blocks", "jobs", "unread", "requests_top", "kinds", "collector_ok", "https"):
        assert k in s
    assert s["server"] == "DEMO" and s["https"] is False
    assert "blocking" in s["kinds"] and set(s["unread"]) == {"info", "warning", "critical"}


def test_page_uses_only_existing_api(client):
    """Every /api/... path the phone page calls must exist (catches typos between page and server)."""
    import re
    html = (ROOT / "query_optimizer" / "static" / "m.html").read_text(encoding="utf-8")
    paths = {p.split("?")[0].split("${")[0] for p in re.findall(r"['`](/api/[^'`]+)['`]", html)}
    routes = [r.path for r in client.app.routes]
    for p in paths:
        assert any(r == p or r.startswith(p.rstrip("/")) or (("{" in r) and r.split("{")[0] == p) for r in routes), p
    # no native browser dialogs (same rule as the desktop dashboard)
    assert not re.search(r"(?<![.\w])(confirm|prompt|alert)\(", html)


# ---------------- per-device notifications
def test_phone_can_ask_for_warnings_while_desktop_keeps_critical(cfg, monkeypatch):
    monkeypatch.setattr(threading, "Thread", SyncThread)
    pm = PushManager(cfg, Storage(cfg.db_path))
    rec = Recorder()
    pm._webpush = rec
    pm.subscribe(DESK)
    pm.subscribe(PHONE)
    pm.set_prefs(PHONE["endpoint"], "phone", "warning", [])
    pm.notify_anomaly(_anomaly("warning"), 7, None)
    assert rec.endpoints() == [PHONE["endpoint"]]          # desktop: global threshold critical
    data = json.loads(rec.calls[0]["data"])
    assert data["url"] == "/m/#ev=7"                         # phone opens its own app
    rec.calls.clear()
    pm.notify_anomaly(_anomaly("critical"), 8, None)
    assert sorted(rec.endpoints()) == sorted([DESK["endpoint"], PHONE["endpoint"]])
    by = {c["subscription_info"]["endpoint"]: json.loads(c["data"])["url"] for c in rec.calls}
    assert by[DESK["endpoint"]] == "/#notif=8" and by[PHONE["endpoint"]] == "/m/#ev=8"
    rec.calls.clear()
    pm.notify_anomaly(_anomaly("info"), 9, None)
    assert rec.calls == []


def test_phone_can_mute_kinds_and_unsubscribe_cleans_prefs(cfg, monkeypatch):
    monkeypatch.setattr(threading, "Thread", SyncThread)
    pm = PushManager(cfg, Storage(cfg.db_path))
    rec = Recorder()
    pm._webpush = rec
    pm.subscribe(PHONE)
    p = pm.set_prefs(PHONE["endpoint"], "phone", "info", ["pbi_sla", "spike"])
    assert p["subscribed"] and p["min_severity"] == "info" and p["kinds"] == ["pbi_sla", "spike"] and p["own"]
    pm.notify_anomaly(_anomaly("critical", "pbi_sla"), 1, None)
    assert rec.calls == []
    pm.notify_anomaly(_anomaly("info", "job_failed"), 2, None)
    assert len(rec.calls) == 1
    with pytest.raises(ValueError):
        pm.set_prefs(PHONE["endpoint"], "phone", "loud")
    pm.unsubscribe(PHONE["endpoint"])
    assert pm.get_prefs(PHONE["endpoint"]) == {"subscribed": False, "device": "", "min_severity": cfg.push_min_severity, "kinds": [], "own": False}


def test_prefs_and_device_test_api(client, cfg):
    push = client.app.state.push
    rec = Recorder()
    push._webpush = rec
    assert client.post("/api/push/subscribe", json=PHONE).status_code == 200
    assert client.post("/api/push/subscribe", json=DESK).status_code == 200
    r = client.post("/api/push/prefs", json={"endpoint": PHONE["endpoint"], "device": "phone", "min_severity": "warning", "kinds": ["spike"]})
    assert r.status_code == 200 and r.json()["kinds"] == ["spike"]
    assert client.post("/api/push/prefs/get", json={"endpoint": PHONE["endpoint"]}).json()["min_severity"] == "warning"
    assert client.post("/api/push/prefs", json={"endpoint": "", "min_severity": "warning"}).status_code == 400
    r = client.post("/api/push/device-test", json={"endpoint": PHONE["endpoint"]}).json()
    assert r["sent"] == 1 and rec.endpoints() == [PHONE["endpoint"]]   # only this phone, not the desktop


def test_viewer_can_manage_own_phone_notifications():
    from query_optimizer.users import required_role
    for p in ("/api/push/prefs", "/api/push/prefs/get", "/api/push/device-test", "/api/push/subscribe"):
        assert required_role("POST", p) == "viewer", p
    assert required_role("POST", "/api/push/test") == "admin"     # the broadcast test stays admin-only
    assert required_role("GET", "/api/mobile/summary") == "viewer"


# ---------------- login from the phone
@pytest.fixture
def auth_client(tmp_path):
    c = Config(demo=True, db_path=str(tmp_path / "a.sqlite"), auth_password="segreta123", host="0.0.0.0",
               auth_session_hours=12, auth_mobile_session_days=30)
    return TestClient(create_app(c, start_collector=False))


def test_phone_login_comes_back_to_the_app_with_long_session(auth_client):
    c = auth_client
    r = c.get("/m/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/m/"
    assert 'value="/m/"' in c.get("/login?next=/m/").text
    # the app shell needed for installation is public; data is not
    for p in ("/m/manifest.webmanifest", "/m/icon-192.png", "/m/sw.js"):
        assert c.get(p).status_code == 200, p
    assert c.get("/api/mobile/summary").status_code == 401
    r = c.post("/login", data={"password": "segreta123", "next": "/m/"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/m/"
    assert "Max-Age=2592000" in r.headers["set-cookie"]          # 30 days
    exp = int(c.cookies.get("qoa_session").split(".")[0])
    import time
    assert exp - time.time() > 29 * 86400
    assert c.get("/api/mobile/summary").status_code == 200


def test_desktop_login_unchanged_and_no_open_redirect(auth_client):
    c = auth_client
    r = c.post("/login", data={"password": "segreta123"}, follow_redirects=False)
    assert r.headers["location"] == "/" and "Max-Age=43200" in r.headers["set-cookie"]
    for bad in ("https://evil.example/", "//evil.example", "/\\evil.example"):
        r = c.post("/login", data={"password": "segreta123", "next": bad}, follow_redirects=False)
        assert r.headers["location"] == "/", bad
    assert "evil" not in c.get('/login?next="><script>').text.split("<form")[0] + ""
    assert "<script>" not in c.get('/login?next=/x"><script>').text


def test_note_from_phone_goes_on_the_timeline(client):
    r = client.post("/api/annotations", json={"text": "deploy DWH", "source": "phone"})
    assert r.status_code == 200
    rows = client.app.state.db.query("SELECT text, author FROM annotations")
    assert rows[-1]["text"] == "deploy DWH" and rows[-1]["author"].endswith("(telefono)")


# ---------------- HTTPS
def test_make_cert_creates_chain_and_keeps_ca(tmp_path):
    sys.path.insert(0, str(ROOT))
    import make_cert
    from cryptography import x509
    r1 = make_cert.make(tmp_path, ["amlsqlbi.example.local", "10.1.2.3"])
    assert r1["new_ca"]
    pem = r1["cert"].read_bytes()
    certs = x509.load_pem_x509_certificates(pem)
    assert len(certs) == 2                                          # server + CA (full chain)
    san = certs[0].extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "amlsqlbi.example.local" in san.get_values_for_type(x509.DNSName)
    assert "10.1.2.3" in [str(i) for i in san.get_values_for_type(x509.IPAddress)]
    days = (certs[0].not_valid_after_utc - certs[0].not_valid_before_utc).days
    assert days <= 826                                              # iOS limit
    ca_before = r1["ca"].read_bytes()
    r2 = make_cert.make(tmp_path, [])
    assert not r2["new_ca"] and r2["ca"].read_bytes() == ca_before  # phone does not need the CA again
    # the server key matches and Python's TLS stack accepts the pair
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(r2["cert"]), str(r2["key"]))
    # CA verifies the server cert
    vctx = ssl.create_default_context(cafile=str(r2["ca"]))
    assert vctx.get_ca_certs()


def test_ca_download_serves_only_public_cert(tmp_path):
    sys.path.insert(0, str(ROOT))
    import make_cert
    c = Config(demo=True, db_path=str(tmp_path / "t.sqlite"))
    make_cert.make(tmp_path / "certs", [])
    cl = TestClient(create_app(c, start_collector=False))
    r = cl.get("/m/ca.crt")
    assert r.status_code == 200 and b"BEGIN CERTIFICATE" in r.content and b"PRIVATE" not in r.content


def test_ssl_settings_validated_and_local_checks_use_https():
    with pytest.raises(ValueError):
        config_store.validate({**Config().__dict__, "ssl_certfile": "a.crt", "ssl_keyfile": ""})
    config_store.validate({**Config().__dict__, "ssl_certfile": "a.crt", "ssl_keyfile": "a.key"})
    assert localurl.base(Config()) == "http://127.0.0.1:8765"
    assert localurl.base(Config(ssl_certfile="a", ssl_keyfile="b"), 9000) == "https://127.0.0.1:9000"


def test_https_server_really_serves_the_app(tmp_path):
    """End to end: uvicorn with the certificate made by make_cert.py, phone page over TLS verified with the QOA CA."""
    import socket
    import time
    import urllib.request
    import uvicorn
    sys.path.insert(0, str(ROOT))
    import make_cert
    r = make_cert.make(tmp_path / "certs", ["localhost"])
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    c = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), port=port, ssl_certfile=str(r["cert"]), ssl_keyfile=str(r["key"]))
    srv = uvicorn.Server(uvicorn.Config(create_app(c, start_collector=False), host="127.0.0.1", port=port, log_level="error",
                                        ssl_certfile=c.ssl_certfile, ssl_keyfile=c.ssl_keyfile))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    try:
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)
        ctx = ssl.create_default_context(cafile=str(r["ca"]))
        body = urllib.request.urlopen(f"https://localhost:{port}/m/", context=ctx, timeout=5).read().decode()
        assert "Registro" in body
        summ = json.loads(urllib.request.urlopen(f"https://localhost:{port}/api/mobile/summary", context=ctx, timeout=5).read())
        assert summ["https"] is True
        assert localurl.urlopen(f"{localurl.base(c)}/api/health", timeout=5).status == 200   # supervisor check
    finally:
        srv.should_exit = True
        th.join(5)


# ---------------- v8.3: sync phone <-> desktop
def _ev(key, text, ts=None, **kw):
    import time
    return {"key": key, "ts": ts or time.time(), "title": "Nota", "what": text, "kind": "note", "severity": "info", "timeline": True, **kw}


def test_sync_is_idempotent_and_keeps_the_real_time(client):
    import time
    old = time.time() - 6 * 3600       # recorded six hours ago while the PC was off
    body = {"device_id": "dev-1", "device_name": "Android Ale", "events": [_ev("n1", "gateway riavviato", old), _ev("n2", "utenti lenti", old + 60, severity="warning", kind="manual", title="Evento (avviso)")]}
    r = client.post("/api/mobile/sync", json=body).json()
    assert r["accepted"] == ["n1", "n2"] and r["new"] == 2
    again = client.post("/api/mobile/sync", json=body).json()
    assert again["new"] == 0 and again["accepted"] == ["n1", "n2"]           # retrying never duplicates
    ev = client.get("/api/mobile/events").json()
    assert [e["what"] for e in ev] == ["utenti lenti", "gateway riavviato"]
    assert abs(ev[1]["ts"] - old) < 1 and ev[1]["received"] - ev[1]["ts"] > 5 * 3600 and ev[0]["device_name"] == "Android Ale"
    ann = client.get("/api/annotations?minutes=1440").json()
    assert len(ann) == 2 and all(a["author"].endswith("(Android Ale)") for a in ann)


def test_sync_pulls_desktop_notes_and_other_phones(client):
    client.post("/api/annotations", json={"text": "deploy DWH"})                     # written on the desktop
    client.post("/api/mobile/sync", json={"device_id": "A", "device_name": "iPhone", "events": [_ev("x", "da iPhone")]})
    r = client.post("/api/mobile/sync", json={"device_id": "B", "device_name": "Android", "events": []}).json()
    assert [n["text"] for n in r["desktop_notes"]] == ["deploy DWH"]
    assert [o["what"] for o in r["other_devices"]] == ["da iPhone"]
    own = client.post("/api/mobile/sync", json={"device_id": "A", "device_name": "iPhone", "events": []}).json()
    assert own["other_devices"] == [] and not any("iPhone" in (n["author"] or "") for n in own["desktop_notes"])


def test_sync_validation_and_private_events(client):
    assert client.post("/api/mobile/sync", json={"events": []}).status_code == 400
    assert client.post("/api/mobile/sync", json={"device_id": "A", "events": "x"}).status_code == 400
    import time
    far = client.post("/api/mobile/sync", json={"device_id": "A", "events": [_ev("f", "orologio sbagliato", time.time() + 10 * 86400)]})
    assert far.status_code == 200
    assert client.get("/api/mobile/events").json()[0]["ts"] < time.time() + 400        # wrong clock is clamped
    # an event without text/title is ignored, a long text is cut
    r = client.post("/api/mobile/sync", json={"device_id": "A", "events": [{"key": "e"}, _ev("l", "x" * 900)]}).json()
    assert r["accepted"] == ["l"] and len(next(e for e in client.get("/api/mobile/events").json() if e["key"] == "l")["what"]) == 500


def test_viewer_syncs_without_writing_on_the_timeline(tmp_path):
    c = Config(demo=True, db_path=str(tmp_path / "v.sqlite"), auth_token="tok", auth_token_role="viewer", host="0.0.0.0")
    cl = TestClient(create_app(c, start_collector=False))
    h = {"Authorization": "Bearer tok"}
    r = cl.post("/api/mobile/sync", json={"device_id": "A", "events": [_ev("a", "nota viewer")]}, headers=h)
    assert r.status_code == 200 and r.json()["accepted"] == ["a"]
    assert cl.get("/api/annotations?minutes=60", headers=h).json() == []             # not on the shared timeline
    assert len(cl.get("/api/mobile/events", headers=h).json()) == 1


def test_phone_page_keeps_working_alone():
    """Static checks of what makes the app independent: service worker caches the page and writes pushes itself."""
    sw = (ROOT / "query_optimizer" / "static" / "m-sw.js").read_text(encoding="utf-8")
    assert "caches.match" in sw and "'/m/'" in sw and "logPush" in sw and "indexedDB.open('qoa-registro', 2)" in sw
    page = (ROOT / "query_optimizer" / "static" / "m.html").read_text(encoding="utf-8")
    assert "indexedDB.open('qoa-registro', 2)" in page and "/api/mobile/sync" in page


# ---------------- v8.3.1: guided setup page with QR codes
def test_setup_page_checks_and_addresses(client):
    r = client.get("/m/setup")
    assert r.status_code == 200 and "Installa QOA sul telefono" in r.text
    d = client.get("/api/mobile/setup").json()
    ids = {c["id"]: c for c in d["checks"]}
    assert ids["net"]["ok"] is False and "0.0.0.0" in ids["net"]["fix"]          # default: only this PC
    assert ids["https"]["ok"] is False and "make_cert.py" in ids["https"]["fix"]
    assert isinstance(d["addresses"], list) and all(a.startswith(("http://", "https://")) for a in d["addresses"])
    assert not any("127.0.0.1" in a or "localhost" in a for a in d["addresses"])


def test_setup_ok_when_configured(tmp_path):
    import make_cert
    make_cert.make(tmp_path / "certs", ["qoa.example.local"])
    c = Config(demo=True, db_path=str(tmp_path / "s.sqlite"), host="0.0.0.0", auth_password="pw123456", ssl_certfile=str(tmp_path / "certs/qoa.crt"),
               ssl_keyfile=str(tmp_path / "certs/qoa.key"), public_url="https://qoa.example.local:9443")
    cl = TestClient(create_app(c, start_collector=False))
    cl.post("/login", data={"password": "pw123456"})
    d = cl.get("/api/mobile/setup").json()
    ok = {x["id"]: x["ok"] for x in d["checks"]}
    assert ok["net"] and ok["auth"] and ok["https"] and ok["ca"] and d["has_ca"]
    assert "https://qoa.example.local:9443" in d["addresses"]


def test_qr_only_for_app_addresses(client):
    pytest.importorskip("segno")
    ok = client.get("/m/qr.svg", params={"u": "https://pc.local:8765/m/ca.crt"})
    assert ok.status_code == 200 and ok.headers["content-type"].startswith("image/svg+xml") and "<svg" in ok.text
    assert client.get("/m/qr.svg", params={"u": "https://pc.local:8765/m/"}).status_code == 200
    for bad in ("https://evil.example/", "javascript:alert(1)", "https://pc.local:8765/api/settings", "https://pc.local/m/?x=1", "WIFI:S:x;;"):
        assert client.get("/m/qr.svg", params={"u": bad}).status_code == 400, bad


# ---------------- v8.3.2: https everywhere when there is a certificate, CA over plain HTTP
def _gate(tmp_path, **kw):
    import socket
    import urllib.request
    from query_optimizer import httpgate
    import make_cert
    r = make_cert.make(tmp_path / "certs", [])
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    c = Config(demo=True, db_path=str(tmp_path / "g.sqlite"), port=8765, ssl_certfile=str(r["cert"]), ssl_keyfile=str(r["key"]), ssl_http_port=port, **kw)
    return c, httpgate.start(c), port, r, urllib.request


def test_gate_port_rules():
    from query_optimizer import httpgate
    assert httpgate.gate_port(Config()) == 0                                         # no certificate: no side door
    assert httpgate.gate_port(Config(ssl_certfile="a", ssl_keyfile="b")) == 8775      # default port + 10
    assert httpgate.gate_port(Config(ssl_certfile="a", ssl_keyfile="b", ssl_http_port=0)) == 0
    assert httpgate.gate_port(Config(ssl_certfile="a", ssl_keyfile="b", ssl_http_port=9000)) == 9000


def test_http_side_door_serves_ca_and_redirects(tmp_path):
    import http.client
    c, srv, port, r, _ = _gate(tmp_path)
    sys.path.insert(0, str(ROOT))
    try:
        h = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        h.request("GET", "/m/ca.crt")
        resp = h.getresponse(); body = resp.read()
        assert resp.status == 200 and resp.getheader("Content-Type") == "application/x-x509-ca-cert"
        assert b"BEGIN CERTIFICATE" in body and b"PRIVATE" not in body and "qoa-ca.crt" in resp.getheader("Content-Disposition")
        assert body == r["ca"].read_bytes()
        for path, host, want in (("/", "pc.local:8775", "https://pc.local:8765/"), ("/m/setup?x=1", "10.1.2.3:8775", "https://10.1.2.3:8765/m/setup?x=1"),
                                 ("/", "evil.com/x@y", "https://localhost:8765/")):
            h = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            h.request("GET", path, headers={"Host": host})
            resp = h.getresponse(); resp.read()
            assert resp.status == 301 and resp.getheader("Location") == want, (path, host, resp.getheader("Location"))
        h = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        h.request("GET", "/api/settings"); resp = h.getresponse(); resp.read()
        assert resp.status == 301                                                    # never served over plain HTTP
    finally:
        srv.shutdown()


def test_gate_missing_ca_and_busy_port(tmp_path):
    import http.client
    from query_optimizer import httpgate
    c = Config(demo=True, db_path=str(tmp_path / "x.sqlite"), ssl_certfile="a", ssl_keyfile="b", ssl_http_port=0)
    assert httpgate.start(c) is None
    c2, srv, port, r, _ = _gate(tmp_path)
    try:
        assert httpgate.start(Config(**{**c2.__dict__})) is None                     # same port busy: no crash
        r["ca"].unlink()
        h = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        h.request("GET", "/m/ca.crt"); assert h.getresponse().status == 404
    finally:
        srv.shutdown()


def test_browser_url_and_setup_uses_http_for_certificate(tmp_path):
    assert localurl.browser_url(Config()) == "http://127.0.0.1:8765"
    assert localurl.browser_url(Config(ssl_certfile="a", ssl_keyfile="b")) == "https://localhost:8765"
    for f in ("start_dashboard.bat", "start_demo.bat"):
        assert "open_browser.py" in (ROOT / f).read_text() and "http://127.0.0.1" not in (ROOT / f).read_text()
    html = (ROOT / "query_optimizer" / "static" / "m-setup.html").read_text(encoding="utf-8")
    assert "ca_http_port" in html
    c = Config(demo=True, db_path=str(tmp_path / "s.sqlite"), ssl_certfile="a", ssl_keyfile="b")
    d = TestClient(create_app(c, start_collector=False)).get("/api/mobile/setup").json()
    assert d["ca_http_port"] == 8775


# ---------------- v8.4: «stato in breve» items can be hidden, silences also clear what was already raised
def _fail(db, job, n=1, ago=3600):
    import time
    for i in range(n):
        db.execute("INSERT OR IGNORE INTO job_failures VALUES(?,?,?,?)", (job, f"2026-12-14 0{i}:00:00", 60, time.time() - ago + i))


def test_job_failures_listed_per_job_and_can_be_hidden(client):
    db = client.app.state.db
    _fail(db, "JobA", 2)
    _fail(db, "JobB")
    h = client.get("/api/health/summary").json()
    texts = [i["text"] for i in h["items"]]
    assert any("JobA" in t and "2 volta" in t for t in texts) and any("JobB" in t for t in texts) and h["level"] == "warn"
    a = next(i for i in h["items"] if "JobA" in i["text"])
    assert a["key"] == "jobfail:JobA"
    assert client.post("/api/health/snooze", json={"key": a["key"], "marker": a["marker"], "hours": 24}).status_code == 200
    h = client.get("/api/health/summary").json()
    assert not any("JobA" in i["text"] for i in h["items"]) and any("JobA" in i["text"] for i in h["hidden"])
    assert h["headline"].startswith("1 cose")
    # a NEW failure of the same job brings it back
    import time
    db.execute("INSERT INTO job_failures VALUES(?,?,?,?)", ("JobA", "2026-12-14 09:00:00", 5, time.time() + 5))
    assert any("JobA" in i["text"] for i in client.get("/api/health/summary").json()["items"])
    # hide everything, then restore
    for i in client.get("/api/health/summary").json()["items"]:
        client.post("/api/health/snooze", json={"key": i["key"], "marker": i["marker"], "hours": 4})
    h = client.get("/api/health/summary").json()
    assert h["items"] == [] and h["level"] == "ok" and h["headline"] == "Tutto nella norma"
    client.post("/api/health/restore", json={})
    assert len(client.get("/api/health/summary").json()["items"]) == 2
    assert client.post("/api/health/snooze", json={}).status_code == 400


def test_silence_covers_health_item_and_clears_unread(client):
    db = client.app.state.db
    _fail(db, "JobC")
    db.add_anomaly("job_failed", "warning", "k1", "Job JobC failed", {"job": "JobC"}, None)
    db.add_anomaly("job_failed", "warning", "k2", "Job Other failed", {"job": "Other"}, None)
    assert client.get("/api/notifications?min_severity=info").json()["unread"] == 2
    r = client.post("/api/silences", json={"kind": "job_failed", "match": "JobC", "hours": 24}).json()
    assert r["acknowledged"] == 1                                       # the one already raised stops counting
    assert client.get("/api/notifications?min_severity=info").json()["unread"] == 1
    h = client.get("/api/health/summary").json()
    assert not any("JobC" in i["text"] for i in h["items"]) and any(x.get("silenced") for x in h["hidden"])


def test_incident_item_hidden_until_new_events(client):
    import time
    from query_optimizer import incidents
    db = client.app.state.db
    now = time.time()
    aid = db.add_anomaly("blocking", "critical", "b", "blocco su X", {"head_program": "X"}, None)
    iid = incidents.attach(db, aid, {"kind": "blocking", "severity": "critical", "message": "blocco su X", "details": {"head_program": "X"}}, now)
    h = client.get("/api/health/summary").json()
    inc = next(i for i in h["items"] if i["key"] == f"inc:{iid}")
    assert h["level"] == "crit"
    client.post("/api/health/snooze", json={"key": inc["key"], "marker": inc["marker"], "hours": 24})
    assert client.get("/api/health/summary").json()["level"] == "ok"
    aid2 = db.add_anomaly("blocking", "critical", "b2", "ancora blocco su X", {"head_program": "X"}, None)
    incidents.attach(db, aid2, {"kind": "blocking", "severity": "critical", "message": "ancora", "details": {"head_program": "X"}}, now + 120)
    assert client.get("/api/health/summary").json()["level"] == "crit"      # new event: it is back


def test_health_ui_has_the_buttons():
    page = (ROOT / "query_optimizer" / "static" / "index.html").read_text(encoding="utf-8")
    inc = (ROOT / "query_optimizer" / "static" / "incidents.js").read_text(encoding="utf-8")
    assert "healthSnooze(" in page and "healthRestore(" in page and "incHide(" in inc and "silenceDlg(" in inc
