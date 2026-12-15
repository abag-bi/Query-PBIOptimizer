import json
import time

import pytest
from fastapi.testclient import TestClient

from query_optimizer import analytics, maintenance
from query_optimizer.anomaly import AnomalyDetector, slot_of
from query_optimizer.app import create_app
from query_optimizer.auth import hash_password
from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.notifier import Notifier
from query_optimizer.sources import DemoSource
from query_optimizer.storage import Storage


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", notify_format="teams")


# ---------------------------------------------------------------- authentication
def test_auth_login_cookie_token_and_public_health(cfg):
    cfg.auth_password_hash, cfg.auth_token = hash_password("correct-horse"), "tok123"
    c = TestClient(create_app(cfg, start_collector=False), follow_redirects=False)
    assert c.get("/api/health").status_code == 200                      # watchdog endpoint stays open
    assert c.get("/api/status").status_code == 401
    assert c.get("/").status_code == 303                                 # browser -> login page
    assert c.get("/api/status", headers={"Authorization": "Bearer tok123"}).status_code == 200
    assert c.get("/api/status", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/login", content="password=wrong", headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 401
    r = c.post("/login", content="password=correct-horse", headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 303 and "qoa_session" in r.cookies
    c.cookies.set("qoa_session", r.cookies["qoa_session"])
    assert c.get("/api/status").json()["auth"] is True
    assert c.get("/logout").status_code == 303


def test_auth_forged_cookie_and_lockout(cfg):
    cfg.auth_password = "secret-pass"
    c = TestClient(create_app(cfg, start_collector=False), follow_redirects=False)
    c.cookies.set("qoa_session", "9999999999.deadbeef")
    assert c.get("/api/status").status_code == 401
    for _ in range(5):
        c.post("/login", content="password=x", headers={"content-type": "application/x-www-form-urlencoded"})
    assert c.post("/login", content="password=secret-pass", headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 429


def test_refuses_to_listen_on_network_without_password(cfg):
    cfg.host = "0.0.0.0"
    with pytest.raises(RuntimeError):
        create_app(cfg, start_collector=False)
    cfg.auth_password = "x" * 10
    create_app(cfg, start_collector=False)


# ---------------------------------------------------------------- off-browser alerts
def test_teams_card_and_email(cfg, monkeypatch):
    import smtplib
    import urllib.request
    posted, mails = [], []

    class R:
        def read(self): return b""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=10: posted.append(json.loads(req.data)) or R())

    class FakeSMTP:
        def __init__(self, host, port, timeout=0): self.args = (host, port)
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self): mails.append("tls")
        def login(self, u, p): mails.append(("login", u))
        def send_message(self, m): mails.append((m["To"], m["Subject"]))
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    cfg.notify_webhook_url, cfg.public_url = "http://hook/x", "http://srv:8765"
    cfg.smtp_host, cfg.smtp_user, cfg.smtp_password, cfg.mail_to = "smtp.local", "u", "p", ["a@x.it", "b@x.it"]
    n = Notifier(cfg)
    n.send("T", "body", "critical", 7, blocking=True)
    card = posted[0]["attachments"][0]["content"]
    assert card["type"] == "AdaptiveCard" and card["actions"][0]["url"] == "http://srv:8765/#notif=7"
    assert ("a@x.it, b@x.it", "T") in mails and "tls" in mails
    n.send("low", "x", "warning", blocking=True)     # below min severity on both channels
    assert len(posted) == 1


def test_escalation_once_and_report_file(cfg, monkeypatch):
    cfg.notify_escalate_min = 10
    db = Storage(cfg.db_path)
    col = Collector(cfg, db, DemoSource(cfg))
    sent = []
    col.notifier.anomaly = lambda a, aid=None, reminder=False: sent.append((aid, reminder))
    now = time.time()
    db.execute("INSERT INTO anomalies(ts,kind,severity,key,message,details) VALUES(?,?,?,?,?,?)", (now - 1200, "log_space", "critical", "k", "log full", "{}"))
    col._escalate(now)
    col._escalate(now + 60)
    assert sent == [(1, True)]                          # reminder sent once only
    cfg.report_daily_hour = time.localtime(now).tm_hour
    col._scheduled_reports(now)
    col._scheduled_reports(now + 5)
    from pathlib import Path
    files = list((Path(cfg.db_path).parent / "reports").glob("daily-*.md"))
    assert len(files) == 1 and files[0].stat().st_size > 50
    assert TestClient(create_app(cfg, start_collector=False)).get("/api/reports").json() == [files[0].name]


# ---------------------------------------------------------------- diagnosis
def test_write_latency_verdicts(cfg):
    det = AnomalyDetector(cfg)
    log_slow = [{"db": "d", "file": "d_log", "ftype": "LOG", "drive": "L:\\", "writes": 5000, "avg_write_ms": 300, "avg_write_kb": 8}]
    v, sev, _ = det._write_verdict("d", log_slow, {})
    assert (v, sev) == ("real_log", "warning")
    data_slow = [{"db": "d", "file": "d", "ftype": "ROWS", "drive": "D:\\", "writes": 5000, "avg_write_ms": 400, "avg_write_kb": 256}]
    assert det._write_verdict("d", data_slow, {"PAGEIOLATCH_SH": 500})[:2] == ("burst", "info")
    assert det._write_verdict("d", data_slow, {"PAGEIOLATCH_SH": 40_000})[:2] == ("real_waits", "warning")


def test_file_rates_and_ple_suspects(cfg):
    db = Storage(cfg.db_path)
    col = Collector(cfg, db, DemoSource(cfg))
    f = lambda w, st: [{"db": "d", "file_name": "d_log", "ftype": "LOG", "drive": "L:\\", "reads": 0, "stall_r": 0,
                        "writes": w, "stall_w": st, "bytes_r": 0, "bytes_w": w * 8192}]
    assert col._file_rates(f(1000, 5000), 100.0) == []
    r = col._file_rates(f(2000, 105000), 160.0)[0]
    assert r["avg_write_ms"] == 100 and r["avg_write_kb"] == 8
    now = time.time()
    for i, reads in enumerate((0, 50_000_000)):
        db.execute("INSERT INTO requests(ts,session_id,logical_reads,job_name,db) VALUES(?,?,?,?,?)", (now - 60 + i * 30, 77, reads, "BigJob", "d"))
    sus = analytics.read_suspects(db, now)
    assert sus[0]["session_id"] == 77 and sus[0]["gb_read"] > 300
    a = {"kind": "memory_pressure", "severity": "warning", "key": "ple", "message": "PLE dropped", "details": {}}
    col._raise(a)
    assert "BigJob" in a["message"]


def test_slot_baseline_and_hour_profile(cfg):
    assert slot_of("2026-11-30 09:15:00") == "wd-2" and slot_of("2026-11-29 23:00:00") == "we-5" and slot_of("garbage") is None
    det = AnomalyDetector(cfg)
    det.baselines = {"J": {"n": 20, "median_s": 600, "p90_s": 900}}
    req = {"session_id": 1, "job_name": "J", "total_elapsed_time": 2_400_000, "start_time": "2026-11-30 09:00:00", "db": "d"}
    assert det._long_requests(1.0, [dict(req)])[0]["kind"] == "job_slow"        # 40 min vs 15 min p90
    det._long_seen.clear()
    det.slot_baselines = {("J", "wd-2"): {"n": 8, "median_s": 2100, "p90_s": 2700}}  # normally slow at this hour
    assert det._long_requests(1.0, [dict(req)]) == []
    # a CPU level that is normal for this hour is not a spike
    for v in [20, 22, 21, 19, 20, 22, 21, 20, 19, 21, 20, 22, 21, 20, 19]:
        det.history["cpu_sql"].append(v)
    h = time.localtime(1000).tm_hour
    assert det._spikes(1000, {"cpu_sql": 85})
    det._last_emit.clear()
    det.hour_profile = {h: {"cpu_p95": 90, "batch_p95": None}}
    assert det._spikes(1000, {"cpu_sql": 85}) == []


def test_maintenance_findings_and_collector_integration(cfg):
    m = maintenance.demo()
    f = maintenance.findings(m)
    kinds = {x["key"] for x in f}
    assert {"maint:logbackup", "maint:stats", "maint:missingidx"} <= kinds
    assert "Amilon_MS" in next(x for x in f if x["key"] == "maint:logbackup")["message"]
    db = Storage(cfg.db_path)
    col = Collector(cfg, db, DemoSource(cfg))
    col._started = time.time() - 1000
    col.tick_slow(time.time())
    assert db.get_kv("maintenance")["databases"]
    assert db.query("SELECT 1 FROM anomalies WHERE kind='maintenance'")
    assert TestClient(create_app(cfg, start_collector=False)).get("/api/maintenance").json()["databases"]


# ---------------------------------------------------------------- recurring, annotations, SSAS
def test_recurring_blocking_and_annotations(cfg):
    db = Storage(cfg.db_path)
    chain = {"head": {"session_id": 5, "job_name": "ETL_A", "children": [{"session_id": 6, "job_name": "ETL_B", "children": []}]}}
    now = time.time()
    for i in range(3):
        db.execute("INSERT INTO blocking_events(head_session,head_program,first_seen,last_seen,resolved_at,worst_chain,first_chain,signature) "
                   "VALUES(?,?,?,?,?,?,?,?)", (5, "x", now - i * 86400, now - i * 86400 + 600, now - i * 86400 + 600, json.dumps(chain), json.dumps(chain), "sigA"))
    r = analytics.recurring(db, 7)
    b = r["blocking"][0]
    assert b["count"] == 3 and b["head"] == "ETL_A" and b["victims"] == ["ETL_B"] and "sfalsare" in b["suggestion"]
    c = TestClient(create_app(cfg, start_collector=False))
    assert c.get("/api/recurring").json()["blocking"][0]["count"] == 3
    assert c.post("/api/annotations", json={"text": "deploy X"}).json()["ok"]
    assert c.post("/api/annotations", json={"text": " "}).status_code == 400
    notes = c.get("/api/annotations?minutes=5").json()
    assert notes[0]["text"] == "deploy X"
    c.delete(f"/api/annotations/{notes[0]['id']}")
    assert c.get("/api/annotations?minutes=5").json() == []


def test_ssas_monitor_alerts_long_command(cfg):
    from query_optimizer.ssas import SsasMonitor
    cfg.ssas_servers = [{"name": "S1", "connection": "x"}]
    db = Storage(cfg.db_path)
    raised = []
    mon = SsasMonitor(cfg, db, lambda a, now: raised.append(a))

    def runner_factory(conn, path):
        def run(q):
            if "DISCOVER_COMMANDS" in q:
                return [{"SESSION_SPID": 9, "COMMAND_ELAPSED_TIME_MS": 30 * 60000, "COMMAND_CPU_TIME_MS": 1, "COMMAND_TEXT": "<Refresh/>"}]
            return []
        return run
    mon.runner_factory = runner_factory
    mon._poll(time.time())
    assert raised and raised[0]["kind"] == "ssas_long"
    assert db.get_kv("ssas")["servers"][0]["ok"] is True
    mon.runner_factory = lambda conn, path: (_ for _ in ()).throw(ImportError())
    mon._poll(time.time())
    assert "pyadomd" in db.get_kv("ssas")["servers"][0]["error"]
