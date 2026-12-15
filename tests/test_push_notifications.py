import json
import time

import pytest
from fastapi.testclient import TestClient

from query_optimizer.app import create_app
from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.notifications import describe
from query_optimizer.push import PushManager
from query_optimizer.sources import DemoSource
from query_optimizer.storage import Storage

SUB = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "BPkey", "auth": "authsecret"}}


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"))


class Recorder:
    def __init__(self, fail_with=None):
        self.calls, self.fail_with = [], fail_with

    def __call__(self, **kw):
        if self.fail_with:
            raise self.fail_with
        self.calls.append(kw)


def drive(col, src, base, start_phase, ticks, step=5):
    real = time.time
    try:
        for i in range(ticks):
            t = base + i * step
            src.t0 = t - (start_phase + i * step)
            time.time = lambda t=t: t
            col.tick(t)
    finally:
        time.time = real


def test_vapid_keys_generated_and_stable(cfg):
    p1 = PushManager(cfg, Storage(cfg.db_path))
    assert p1.available and len(p1.public_key()) >= 80
    p2 = PushManager(cfg, Storage(cfg.db_path))
    assert p2.public_key() == p1.public_key()  # key persisted on disk


def test_subscribe_send_and_cleanup(cfg):
    pm = PushManager(cfg, Storage(cfg.db_path))
    with pytest.raises(ValueError):
        pm.subscribe({"endpoint": "x"})
    pm.subscribe(SUB, "Chrome")
    pm.subscribe(SUB, "Chrome")  # same endpoint: no duplicates
    assert pm.count() == 1
    rec = Recorder()
    pm._webpush = rec
    res = pm.send({"title": "t", "body": "b"})
    assert res["sent"] == 1 and json.loads(rec.calls[0]["data"])["title"] == "t"
    assert rec.calls[0]["subscription_info"]["endpoint"] == SUB["endpoint"] and rec.calls[0]["vapid_claims"]["sub"].startswith("mailto:")

    class Gone(Exception):
        response = type("R", (), {"status_code": 410})()
    pm._webpush = Recorder(fail_with=Gone())
    assert pm.send({"title": "t"})["removed"] == 1 and pm.count() == 0  # expired subscription dropped


def test_only_serious_anomalies_are_pushed(cfg):
    pm = PushManager(cfg, Storage(cfg.db_path))
    pm.subscribe(SUB)
    rec = Recorder()
    pm._webpush = rec
    pm.notify_anomaly({"kind": "spike", "severity": "warning", "key": "k", "message": "meh"}, 1, None)
    pm.notify_anomaly({"kind": "blocking", "severity": "critical", "key": "blocking:88:critical", "message": "big block"}, 2, 7)
    time.sleep(0.3)
    assert len(rec.calls) == 1
    payload = json.loads(rec.calls[0]["data"])
    assert payload["anomaly_id"] == 2 and payload["event_id"] == 7 and payload["url"] == "/#notif=2" and payload["tag"] == "blocking:88:critical"


def test_push_disabled_or_missing_lib(cfg):
    cfg.push_enabled = False
    pm = PushManager(cfg, Storage(cfg.db_path))
    assert not pm.available and "disabled" in pm.reason
    assert pm.send({"title": "x"}) == {"sent": 0, "removed": 0, "failed": 0}
    pm.notify_anomaly({"kind": "blocking", "severity": "critical", "key": "k", "message": "m"}, 1, None)  # no-op, no crash


def test_collector_pushes_critical_blocking(cfg):
    db = Storage(cfg.db_path)
    pm = PushManager(cfg, db)
    pm.subscribe(SUB)
    rec = Recorder()
    pm._webpush = rec
    src = DemoSource(cfg)
    col = Collector(cfg, db, src)
    col.push = pm
    drive(col, src, time.time(), 55, 44)
    time.sleep(0.4)
    titles = [json.loads(c["data"])["body"] for c in rec.calls]
    assert any("blocking" in t.lower() or "session 88" in t.lower() for t in titles)
    assert all(json.loads(c["data"])["severity"] == "critical" for c in rec.calls)


def test_describe_is_readable():
    d = describe({"kind": "blocking", "message": "Session 88 (X) is blocking 2 session(s); longest wait 130s",
                  "details": {"blocked_count": 2, "max_wait_s": 130, "seen_before": 3}})
    assert d["title"] == "Blocco in corso" and "già visto 3 volte" in d["what"] and d["hint"]
    assert describe({"kind": "unknown_kind", "message": "m", "details": {}})["title"] == "unknown_kind"


def test_notifications_api_and_panel_actions(cfg):
    app = create_app(cfg, start_collector=False)
    col = app.state.collector
    drive(col, col.source, time.time(), 55, 44)
    c = TestClient(app)
    n = c.get("/api/notifications").json()
    assert n["unread"] >= 3 and n["items"]
    blk = [i for i in n["items"] if i["kind"] == "blocking"]
    assert blk and blk[0]["ask_kind"] == "blocking" and blk[0]["blocking_event_id"] and blk[0]["hint"] and blk[0]["title"] == "Blocco in corso"
    other = [i for i in n["items"] if i["kind"] != "blocking"]
    assert other and other[0]["ask_kind"] == "anomaly" and other[0]["ask_id"] == other[0]["id"]
    crit = c.get("/api/notifications?min_severity=critical").json()
    assert crit["items"] and all(i["severity"] == "critical" for i in crit["items"])
    c.post(f"/api/anomalies/{blk[0]['id']}/ack")
    assert c.get("/api/notifications?unread_only=true").json()["unread"] == n["unread"] - 1
    c.post("/api/notifications/read_all")
    assert c.get("/api/notifications").json()["unread"] == 0
    assert all(i["read"] for i in c.get("/api/notifications").json()["items"])


def test_push_endpoints_and_service_worker(cfg):
    app = create_app(cfg, start_collector=False)
    c = TestClient(app)
    st = c.get("/api/push/status").json()
    assert st["available"] and st["public_key"] and st["subscriptions"] == 0
    assert c.post("/api/push/subscribe", json={"endpoint": "x"}).status_code == 400
    assert c.post("/api/push/subscribe", json=SUB).json()["subscriptions"] == 1
    app.state.push._webpush = Recorder()
    r = c.post("/api/push/test").json()
    assert r["sent"] == 1 and r["available"]
    assert c.post("/api/push/unsubscribe", json={"endpoint": SUB["endpoint"]}).status_code == 200
    assert c.get("/api/push/status").json()["subscriptions"] == 0
    sw = c.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["service-worker-allowed"] == "/" and "javascript" in sw.headers["content-type"]
    assert "showNotification" in sw.text and "notificationclick" in sw.text


def test_dashboard_kill_endpoints_demo(tmp_path):
    cfg = Config(demo=True, db_path=str(tmp_path / "k.sqlite"), allow_kill=True)
    app = create_app(cfg, start_collector=False)
    col = app.state.collector
    drive(col, col.source, time.time(), 55, 12)
    c = TestClient(app)
    reqs = c.get("/api/live").json()["requests"]
    assert reqs and all("login_name" in r for r in reqs)
    sid = reqs[0]["session_id"]
    assert c.post("/api/kill/request", json={}).status_code == 400
    r = c.post("/api/kill/request", json={"session_id": sid}).json()
    assert r["ok"] and r["token"] and r["target"]["login_name"]
    ok = c.post("/api/kill/confirm", json={"token": r["token"]}).json()
    assert ok["ok"] and ok["killed"] == sid
    assert not c.post("/api/kill/confirm", json={"token": r["token"]}).json()["ok"]  # single use


def test_dashboard_kill_disabled_by_default(tmp_path):
    cfg = Config(demo=True, db_path=str(tmp_path / "k2.sqlite"))
    app = create_app(cfg, start_collector=False)
    col = app.state.collector
    drive(col, col.source, time.time(), 55, 12)
    c = TestClient(app)
    sid = c.get("/api/live").json()["requests"][0]["session_id"]
    r = c.post("/api/kill/request", json={"session_id": sid}).json()
    assert not r["ok"] and "allow_kill" in r["reason"]


def _history(tmp_path, ticks=240, **kw):
    cfg = Config(demo=True, db_path=str(tmp_path / "h.sqlite"), **kw)
    app = create_app(cfg, start_collector=False)
    col = app.state.collector
    drive(col, col.source, time.time() - ticks * 5, 30, ticks)
    return app, TestClient(app)


def test_history_series_and_compare(tmp_path):
    app, c = _history(tmp_path)
    w = c.get("/api/series/waits?minutes=30&top=3").json()
    assert w["ts"] and len(w["series"]) == 3 and all(len(v) == len(w["ts"]) for v in w["series"].values())
    r = c.get("/api/series/resources?minutes=30").json()
    assert r["ts"] and any(x is not None for x in r["log_pct"]) and any(x for x in r["mb_w"] if x is not None)
    assert max(r["tempdb_mb"]) > 0 and "lat_w" in r
    m = c.get("/api/metrics").json()
    assert m[-1]["memory_gb"] and m[-1]["target_gb"]
    cmp_ = c.get("/api/metrics/compare?minutes=30").json()
    assert cmp_["days_available"] == 0 and cmp_["yesterday"] == []


def test_replay_period_user_timeline(tmp_path):
    app, c = _history(tmp_path)
    mets = c.get("/api/metrics").json()
    blocked = [x for x in mets if x["blocked_processes"] > 0]
    assert blocked, "demo should contain a blocking episode"
    t = blocked[len(blocked) // 2]["ts"]
    rp = c.get(f"/api/replay?ts={t}").json()
    assert rp["requests"] and rp["chains"] and rp["chains"][0]["blocked_count"] >= 1
    assert c.get("/api/replay?ts=1").status_code == 404
    per = c.get(f"/api/requests/period?t0={mets[0]['ts']}&t1={mets[-1]['ts']}").json()
    assert per["requests"] and per["metrics"]["cpu_max"] is not None and per["blocking"]
    users = c.get("/api/by-user?minutes=30").json()
    assert users and users[0]["who"] and users[0]["cpu_ms"] is not None
    assert c.get("/api/by-user?minutes=30&by=program").json()
    tl = c.get("/api/jobs/timeline?minutes=30").json()
    assert tl and {"job", "start", "end", "running"} <= set(tl[0])


def test_silence_and_exports(tmp_path):
    app, c = _history(tmp_path)
    before = c.get("/api/anomalies?minutes=60").json()
    kinds = {a["kind"] for a in before}
    assert "blocking" in kinds
    sid = c.post("/api/silences", json={"kind": "log_space", "hours": 1}).json()["id"]
    assert [s["kind"] for s in c.get("/api/silences").json()] == ["log_space"]
    assert c.post("/api/silences", json={}).status_code == 400
    col = app.state.collector
    col._raise({"kind": "log_space", "severity": "critical", "key": "x", "message": "log full", "details": {"db": "X"}})
    last = c.get("/api/anomalies?minutes=60").json()[0]
    assert last["kind"] == "log_space" and last["acknowledged"] == 1  # recorded but silenced
    c.delete(f"/api/silences/{sid}")
    assert c.get("/api/silences").json() == []
    ev = c.get("/api/blocking?minutes=60").json()[0]["id"]
    md = c.get(f"/api/export/incident/{ev}")
    assert md.status_code == 200 and "Incidente di blocco" in md.text and "attachment" in md.headers["content-disposition"]
    assert c.get("/api/export/incident/99999").status_code == 404
    rep = c.get("/api/export/report?hours=1").text
    assert "Report ultime 1 ore" in rep and "Blocchi" in rep
    csv_ = c.get("/api/export/requests.csv?minutes=60").text
    assert csv_.lstrip("﻿").startswith("time;session_id;login")


def test_collector_down_alert(tmp_path):
    cfg = Config(demo=True, db_path=str(tmp_path / "d.sqlite"), poll_interval_sec=1)
    col = Collector(cfg, Storage(cfg.db_path), DemoSource(cfg))
    col.source.fetch = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    col.cfg.poll_interval_sec = 0
    import threading
    th = threading.Thread(target=col._loop, daemon=True)
    th.start()
    for _ in range(60):
        if col.db.query("SELECT 1 FROM anomalies WHERE kind='collector_down'"):
            break
        time.sleep(0.1)
    col._stop.set()
    a = col.db.query("SELECT severity FROM anomalies WHERE kind='collector_down'")
    assert a and a[0]["severity"] == "critical"


def test_by_user_uses_increments_not_totals(tmp_path):
    from query_optimizer import analytics
    db = Storage(str(tmp_path / "u.sqlite"))
    now = time.time()
    rows = [(now - 50, 1000, 100), (now - 40, 3000, 400), (now - 30, 6000, 900), (now - 20, 500, 50), (now - 10, 900, 80)]
    for ts, cpu, reads in rows:
        db.conn.execute("INSERT INTO metrics(ts,cpu_sql) VALUES(?,1)", (ts,))
        db.conn.execute("INSERT INTO requests(ts,session_id,login_name,cpu_time,logical_reads,elapsed_ms,blocking_session_id) VALUES(?,?,?,?,?,?,?)",
                        (ts, 55, "DOM\\anna", cpu, reads, 1000, 0))
        db.conn.execute("INSERT INTO requests(ts,session_id,login_name,cpu_time,logical_reads,elapsed_ms,blocking_session_id) VALUES(?,?,?,?,?,?,?)",
                        (ts, 56, "DOM\\bob", 10, 1, 1000, 55 if ts < now - 25 else 0))
    db.conn.commit()
    u = {x["who"]: x for x in analytics.by_user(db, 5)}
    # anna: 0 (first sample) + 2000 + 3000 + 500 (counter reset -> current value) + 400 = 5900
    assert u["DOM\\anna"]["cpu_ms"] == 5900 and u["DOM\\anna"]["reads"] == 100 * 0 + 300 + 500 + 50 + 30
    assert u["DOM\\anna"]["ticks"] == 5 and u["DOM\\anna"]["sessions"] == 1 and 40 <= u["DOM\\anna"]["active_s"] <= 60
    assert u["DOM\\bob"]["blocked_pct"] == 60 and u["DOM\\bob"]["cpu_ms"] == 0


def test_zoom_window_and_bucketing(tmp_path):
    app, c = _history(tmp_path, ticks=1200)  # 100 minutes of 5 s samples
    wide = c.get("/api/metrics?minutes=100").json()
    assert len(wide) <= 420 and "cpu_max" in wide[0]  # aggregated for readability
    assert max(r["cpu_max"] for r in wide) >= max(r["cpu_sql"] for r in wide)
    ts = [r["ts"] for r in c.get("/api/metrics?minutes=100").json()]
    a, b = ts[len(ts) // 2], ts[len(ts) // 2] + 120
    z = c.get(f"/api/metrics?t0={a}&t1={b}").json()
    assert 15 <= len(z) <= 45 and "cpu_max" not in z[0]  # ~2 min -> raw 5 s samples
    assert all(a <= r["ts"] <= b for r in z)
    zw = c.get(f"/api/series/waits?t0={a}&t1={b}&top=2").json()
    assert zw["ts"] and all(a - 60 <= t <= b + 60 for t in zw["ts"])
    zr = c.get(f"/api/series/resources?t0={a - 600}&t1={b + 600}").json()
    assert zr["ts"] and all(a - 600 <= t <= b + 600 for t in zr["ts"])
    assert c.get(f"/api/jobs/timeline?t0={a}&t1={b}").status_code == 200
    assert c.get(f"/api/waits?t0={a}&t1={b}").json()


def test_real_server_noise_fixes(tmp_path):
    from query_optimizer.anomaly import AnomalyDetector
    cfg = Config(demo=True, db_path=str(tmp_path / "n.sqlite"))
    det = AnomalyDetector(cfg)
    # quiet server: batch/s 2.5 -> 50 is a huge z-score but irrelevant in absolute terms
    for i in range(30):
        det.evaluate(1000 + i * 5, {"batch_per_sec": 2.5 + (i % 3) * 0.7, "cpu_sql": 5, "ple": 3000, "blocked_processes": 0}, [], [])
    out = det.evaluate(1200, {"batch_per_sec": 50, "cpu_sql": 5, "ple": 3000, "blocked_processes": 0}, [], [])
    assert not [a for a in out if a["kind"] == "spike"]
    out = det.evaluate(1300, {"batch_per_sec": 400, "cpu_sql": 5, "ple": 3000, "blocked_processes": 0}, [], [])
    assert [a for a in out if a["kind"] == "spike"]
    # log at the same level is alerted once, then again only if it gets worse
    res = {"log_pct": [{"db": "H", "pct_log_used": 93}], "log_reuse": []}
    n = [len([a for a in det.evaluate_slow(t, res, [], [], {}) or [] if a["kind"] == "log_space"]) for t in (5000, 9000, 13000)]
    assert n == [1, 0, 0]
    res["log_pct"][0]["pct_log_used"] = 97
    assert [a for a in det.evaluate_slow(20000, res, [], [], {}) if a["kind"] == "log_space"]


def test_stale_open_blocking_events_closed_on_start(tmp_path):
    cfg = Config(demo=True, db_path=str(tmp_path / "s.sqlite"))
    db = Storage(cfg.db_path)
    db.execute("INSERT INTO blocking_events(first_seen,last_seen,head_session,max_wait_ms,max_blocked) VALUES(100,160,5,1,1)")
    Collector(cfg, db, DemoSource(cfg))
    row = db.query("SELECT resolved_at FROM blocking_events")[0]
    assert row["resolved_at"] == 160
