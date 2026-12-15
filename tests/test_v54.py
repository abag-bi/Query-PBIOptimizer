import json
import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from query_optimizer import baselines as bl, forecast as fc, incidents as inc
from query_optimizer.app import create_app
from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.guided import ActionGuard
from query_optimizer.actions import KillGuard
from query_optimizer.live import DemoLive
from query_optimizer.storage import Storage


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"), allow_actions=True, allow_kill=True)


@pytest.fixture
def db(cfg):
    return Storage(cfg.db_path)


def _seed_metrics(db, now, days=6):
    """Every day 02:00-04:00 is a heavy ETL (cpu 70), otherwise cpu ~20."""
    rows = []
    t = now - days * 86400
    while t < now:
        h = time.localtime(t).tm_hour
        cpu = 70 + (int(t) % 7) if 2 <= h < 4 else 20 + (int(t) % 5)
        rows.append((t, cpu, 100 - cpu, 50.0, 10, 3000, 0, 5, 1))
        t += 30
    with db._lock:
        db.conn.executemany("INSERT OR REPLACE INTO metrics(ts,cpu_sql,cpu_idle,batch_per_sec,user_connections,ple,blocked_processes,active_requests,running_jobs) VALUES(?,?,?,?,?,?,?,?,?)", rows)
        db.conn.commit()


def test_dynamic_baseline_knows_the_etl_hour(db):
    lt = time.localtime()
    now = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 12, 0, 0, 0, 0, -1))   # mezzogiorno fisso: il test non dipende dall'ora
    _seed_metrics(db, now)
    assert bl.build_metric_baselines(db, now) > 0
    b = bl.load_metric_baselines(db)
    night = now - (time.localtime(now).tm_hour - 3) * 3600     # today 03:xx
    day = now - (time.localtime(now).tm_hour - 15) * 3600      # today 15:xx
    en, ed = bl.expected(b, "cpu_sql", night), bl.expected(b, "cpu_sql", day)
    assert en and ed and en["median"] > 60 and ed["median"] < 30
    tr = bl.DeviationTracker(sustain=3)
    floors = {"cpu_sql": 40}
    # 75% CPU at 03:00 is normal; 75% CPU at 15:00 is not
    assert not any(tr.check(night + i, {"cpu_sql": 75}, b, floors) for i in range(6))
    out = []
    for i in range(6):
        out += tr.check(day + i, {"cpu_sql": 75}, b, floors)
    assert len(out) == 1 and out[0]["kind"] == "baseline_deviation" and out[0]["details"]["metric"] == "cpu_sql"


def test_no_dynamic_alert_without_history(db):
    now = time.time()
    b = bl.load_metric_baselines(db)
    tr = bl.DeviationTracker(sustain=1)
    assert tr.check(now, {"cpu_sql": 99}, b, {}) == []


def test_incident_groups_related_alerts_and_picks_root(db):
    now = time.time()
    a1 = {"kind": "blocking", "severity": "critical", "key": "b", "message": "Session 55 (ETL_X) is blocking 4", "details": {"head_session": 55, "head_job": "ETL_X"}}
    a2 = {"kind": "job_slow", "severity": "warning", "key": "j", "message": "Job Report_Y slow", "details": {"job": "Report_Y"}}
    a3 = {"kind": "spike", "severity": "warning", "key": "s", "message": "cpu spike", "details": {"metric": "cpu_sql"}}
    ids = []
    for k, a in enumerate((a1, a2, a3)):
        aid = db.add_anomaly(a["kind"], a["severity"], a["key"], a["message"], a["details"])
        ids.append(inc.attach(db, aid, a, now + k * 60))
    assert len(set(ids)) == 1
    x = inc.get(db, ids[0])
    assert x["n_events"] == 3 and x["severity"] == "critical"
    assert [c["role"] for c in x["chain"]][0] == "causa" and x["chain"][0]["kind"] == "blocking"
    assert "Probabile causa" in x["root_cause"]
    # an unrelated, late alert opens a new incident
    far = db.add_anomaly("blocking", "warning", "b2", "later", {"head_session": 9})
    assert inc.attach(db, far, {"kind": "blocking", "severity": "warning", "details": {"head_session": 9}}, now + 3 * 3600) != ids[0]


def test_incident_memory_suggests_last_action(db):
    now = time.time()

    def make(t):
        a = {"kind": "blocking", "severity": "critical", "key": "b", "message": "blocked", "details": {"head_session": 1, "head_job": "ETL_X"}}
        aid = db.add_anomaly(a["kind"], a["severity"], a["key"], a["message"], a["details"])
        return inc.attach(db, aid, a, t)
    first = make(now - 5 * 86400)
    assert inc.get(db, first)["suggestion"] is None
    inc.resolve(db, first, "risolto", "ETL_X lasciato aperto una transazione", "Terminata la sessione e rilanciato il job")
    second = make(now)
    x = inc.get(db, second)
    assert x["similar"] and x["similar"][0]["id"] == first
    assert "Terminata la sessione" in x["suggestion"]
    with pytest.raises(ValueError):
        inc.resolve(db, second, "boh", "", "")


def test_forecast_estimates_end_and_deadline(cfg, db):
    now = time.time()
    # 60 past daily runs of 1 hour for JobA (about 8 per weekday)
    with db._lock:
        for i in range(60):
            st = now - 1800 - (i + 1) * 86400
            db.conn.execute("INSERT INTO job_runs(instance_id,job,run_start,run_end,dur_s,status) VALUES(?,?,?,?,?,1)", (i + 1, "JobA", st, st + 3600, 3600))
        db.conn.commit()
    bl.build_job_dynamic(db, now)
    start = datetime.fromtimestamp(now - 1800).strftime("%Y-%m-%d %H:%M:%S")
    db.set_kv("live", {"ts": now, "requests": [], "chains": [], "jobs": [{"name": "JobA", "start_time": start}]})
    dl = (datetime.fromtimestamp(now) + timedelta(minutes=10)).strftime("%H:%M")
    cfg.job_deadlines = {"JobA": dl}
    r = fc.forecast(db, cfg, now)["jobs"][0]
    assert r["job"] == "JobA" and r["status"] == "nella norma"
    assert abs(r["eta"] - (now + 1800)) < 5
    assert r["deadline_risk"] == "probabile"
    assert fc.alerts({"jobs": [r]})[0]["kind"] == "job_forecast"


def test_guided_actions_need_confirmation_and_audit(cfg, db):
    live = DemoLive(db)
    g = ActionGuard(cfg, db, live, KillGuard(cfg, db, live))
    r = g.request("update_stats", {"db": "Amilon_Analisi", "table": "dbo.Vendite"}, "test")
    assert r["ok"] and "impatto" in r["preview"] and r["token"]
    n = db.query("SELECT COUNT(*) c FROM audit WHERE action='update_stats_executed'")[0]["c"]
    assert n == 0                                   # nothing executed yet
    done = g.confirm(r["token"])
    assert done["ok"] and done["simulated"]
    assert db.query("SELECT COUNT(*) c FROM audit WHERE action='update_stats_executed'")[0]["c"] == 1
    assert not g.confirm(r["token"])["ok"]          # token is single use
    assert db.query("SELECT COUNT(*) c FROM annotations WHERE kind='action'")[0]["c"] == 1
    # injection / bad names refused
    bad = g.request("update_stats", {"db": "x", "table": "dbo.T; DROP TABLE y"}, "t")
    assert not bad["ok"]
    # disabled by default
    cfg.allow_actions = False
    assert g.request("update_stats", {"db": "a", "table": "t"}, "t")["refused"]
    cfg.allow_actions = True
    cfg.protected_jobs = ["Critical"]
    assert g.request("job_reschedule", {"job": "Critical", "schedule": "s", "to": "03:00"}, "t")["refused"]


def test_reschedule_flow_in_demo(cfg, db):
    live = DemoLive(db)
    g = ActionGuard(cfg, db, live, KillGuard(cfg, db, live))
    r = g.request("job_reschedule", {"job": "JobA", "schedule": "Daily", "to": "05:30"}, "t")
    assert r["ok"] and r["preview"]["a"] == "05:30"
    res = g.confirm(r["token"])
    assert res["ok"] and res["undo"]["to"] == r["preview"]["da"]


def test_api_endpoints(cfg):
    app = create_app(cfg)
    c = TestClient(app)
    col = app.state.collector
    col.tick()
    for _ in range(3):
        col.tick(time.time() + 5)
    assert c.get("/api/incidents").status_code == 200
    assert c.get("/api/forecast").json()["jobs"] is not None
    assert c.get("/api/baselines/summary").status_code == 200
    assert c.get("/api/baselines/band?metric=cpu_sql&t0=%f&t1=%f" % (time.time() - 3600, time.time())).status_code == 200
    assert c.get("/api/baselines/band?metric=drop&t0=1&t1=2").status_code == 400
    # an incident created through the collector, then resolved over the API
    col._raise({"kind": "blocking", "severity": "critical", "key": "k1", "message": "m", "details": {"head_session": 77}})
    lst = c.get("/api/incidents").json()
    assert lst
    # il collector demo può aprire altri incidenti nel frattempo: prendo quello del blocco appena creato
    iid = next(x["id"] for x in lst if "blocking" in (x.get("kinds") or "") or "blocking" in str(x.get("title", "")).lower())
    d = c.get(f"/api/incidents/{iid}").json()
    assert d["chain"] and any(a["kind"] == "kill" for a in d["actions"])
    r = c.post(f"/api/incidents/{iid}/resolve", json={"outcome": "risolto", "cause": "c", "action": "a"})
    assert r.json()["outcome"] == "risolto"
    assert c.post("/api/incidents/999999/resolve", json={"outcome": "risolto"}).status_code == 404
    rq = c.post("/api/actions/request", json={"kind": "nope", "params": {}}).json()
    assert rq["refused"]
    assert c.get("/api/actions/log").status_code == 200


def test_v55_endpoints_health_patterns_summary_range(cfg):
    app = create_app(cfg)
    c = TestClient(app)
    col = app.state.collector
    col.tick()
    h = c.get("/api/health/summary").json()
    assert h["level"] in ("ok", "info", "warn", "crit") and "headline" in h
    now = time.time()
    app.state.db.execute("UPDATE incidents SET status='closed'")   # what the demo tick opened is not part of this scenario
    ids = []
    for k in (3, 2, 1, 0):   # the same incident 4 times, oldest first -> a recurring pattern
        a = {"kind": "blocking", "severity": "critical", "key": f"b{k}", "message": "blocked", "details": {"head_session": 1, "head_job": "ETL_X"}}
        aid = app.state.db.add_anomaly(a["kind"], a["severity"], a["key"], a["message"], a["details"])
        app.state.db.execute("UPDATE anomalies SET ts=? WHERE id=?", (now - (k + 1) * 86400, aid))
        ids.append(inc.attach(app.state.db, aid, a, now - (k + 1) * 86400))
    pats = c.get("/api/incidents-patterns").json()
    assert pats and pats[0]["count"] == 4 and "ETL_X" in pats[0]["title"]
    s = c.get(f"/api/incidents/{ids[0]}/summary").json()["text"]
    assert "Catena" in s and "ETL_X" in s
    rng = c.get("/api/incidents-range?t0=%f&t1=%f" % (now - 5 * 86400, now)).json()
    assert len(rng) >= 4
    open_h = c.get("/api/health/summary").json()
    cmpd = c.get("/api/metrics/compare?minutes=30").json()
    assert "lastweek" in cmpd
    rep = c.get("/api/export/report?hours=24")
    assert rep.status_code == 200


def test_health_flags_open_incident(cfg, db):
    from query_optimizer import health
    a = {"kind": "blocking", "severity": "critical", "key": "b", "message": "m", "details": {"head_session": 5}}
    aid = db.add_anomaly("blocking", "critical", "b", "m", a["details"])
    inc.attach(db, aid, a)
    h = health.summary(db, cfg)
    assert h["level"] == "crit" and any(i["target"] == "inc" for i in h["items"])
