import json
import time

import pytest
from fastapi.testclient import TestClient

from query_optimizer.app import create_app
from query_optimizer.blocking import build_chains, flatten
from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.live import check_readonly
from query_optimizer.sources import DemoSource
from query_optimizer.storage import Storage


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"), poll_interval_sec=1)


def run_demo(cfg, start_phase, ticks, step=5):
    """Drive the collector with simulated time so a blocking episode (phase 60-150s) is hit."""
    db = Storage(cfg.db_path)
    src = DemoSource(cfg)
    col = Collector(cfg, db, src)
    base = time.time()
    for i in range(ticks):
        t = base + i * step
        src.t0 = t - (start_phase + i * step)  # fetch() uses time.time(); emulate via offset
        real = time.time
        time.time = lambda t=t: t  # noqa
        try:
            col.tick(t)
        finally:
            time.time = real
    return db, col


def test_chain_building():
    reqs = [
        {"session_id": 88, "status": "running", "command": "SELECT INTO", "total_elapsed_time": 5000, "wait_time": 0},
        {"session_id": 191, "blocking_session_id": 88, "wait_time": 40000, "command": "DROP INDEX"},
        {"session_id": 203, "blocking_session_id": 191, "wait_time": 30000, "command": "SELECT"},
        {"session_id": 9, "blocking_session_id": 77, "wait_time": 1000, "command": "SELECT"},
    ]
    idle = [{"session_id": 77, "status": "sleeping", "open_transaction_count": 1, "last_stmt": "UPDATE x"}]
    chains = build_chains(reqs, idle)
    assert len(chains) == 2
    top = chains[0]
    assert top["head"]["session_id"] == 88 and top["blocked_count"] == 2 and top["max_wait_ms"] == 40000
    assert [n["session_id"] for n in flatten(top["head"])] == [88, 191, 203]
    assert chains[1]["head"]["idle_blocker"] is True


def test_collector_records_blocking_and_anomaly(cfg):
    db, col = run_demo(cfg, start_phase=55, ticks=44)  # phases 55..270 -> block starts (60) and ends (240)
    events = db.query("SELECT * FROM blocking_events")
    assert events, "blocking event should be recorded"
    ev = events[0]
    assert ev["head_session"] == 88 and ev["max_blocked"] == 2 and ev["resolved_at"] is not None
    an = db.query("SELECT * FROM anomalies WHERE kind='blocking'")
    assert an and {a["severity"] for a in an} >= {"warning", "critical"}
    assert all(a["blocking_event_id"] == ev["id"] for a in an)
    assert db.query("SELECT COUNT(*) c FROM metrics")[0]["c"] == 44
    live = db.get_kv("live")
    assert "chains" in live and live["metrics"]["cpu_sql"] is not None


def test_cpu_spike_detected(cfg):
    db, col = run_demo(cfg, start_phase=60, ticks=20, step=5)  # spike window 120-135s of the cycle
    assert db.query("SELECT * FROM anomalies WHERE kind='spike' AND key='spike:cpu_sql'")


def test_readonly_guard():
    check_readonly("SELECT * FROM sys.dm_exec_requests")
    check_readonly("WITH a AS (SELECT 1 x) SELECT * FROM a")
    for bad in ["DROP TABLE x", "SELECT 1; DELETE FROM t", "UPDATE t SET a=1", "EXEC xp_cmdshell 'dir'",
                "/* hi */ INSERT INTO t VALUES(1)", "KILL 55", "ALTER INDEX ALL ON t REBUILD"]:
        with pytest.raises(ValueError):
            check_readonly(bad)


def test_api(cfg):
    app = create_app(cfg, start_collector=False)
    col = app.state.collector
    base = time.time()
    for i in range(3):
        col.source.t0 = base - 70 - i * 5
        col.tick(base + i * 5)
    c = TestClient(app)
    assert c.get("/").status_code == 200
    assert c.get("/static/chart.umd.js").status_code == 200
    assert c.get("/api/status").json()["demo"] is True
    live = c.get("/api/live").json()
    assert live["chains"] and live["chains"][0]["head"]["session_id"] == 88
    assert len(c.get("/api/metrics?minutes=5").json()) == 3
    assert c.get("/api/waits?minutes=5").status_code == 200
    ev = c.get("/api/blocking").json()
    assert ev and c.get(f"/api/blocking/{ev[0]['id']}").json()["worst_chain"]["head"]["session_id"] == 88
    assert c.get("/api/blocking/9999").status_code == 404
    r = c.get("/api/session/88")  # demo mode: built from the live snapshot
    assert r.status_code == 200 and set(r.json()) == {"session", "locks", "input_buffer", "request"}


def test_mcp_tools(cfg, tmp_path, monkeypatch):
    cfgfile = tmp_path / "c.json"
    cfgfile.write_text(json.dumps({"demo": True, "db_path": cfg.db_path}))
    monkeypatch.setenv("QOA_CONFIG", str(cfgfile))
    db, col = run_demo(cfg, start_phase=55, ticks=30)
    import importlib
    import query_optimizer.mcp_server as m
    m = importlib.reload(m)
    snap = m.get_live_snapshot()
    assert "age_seconds" in snap and snap["requests"]
    evs = m.list_blocking_events()
    assert evs
    res = m.analyze_blocking_event(evs[0]["id"])
    assert res["worst_chain_flat"][0]["session_id"] == 88
    assert m.get_anomalies()
    assert m.get_anomaly(m.get_anomalies()[0]["id"])["metrics_around"] is not None
    assert m.get_metrics_history()
    assert m.get_wait_stats()
    assert m.get_request_history(minutes=60)
    with pytest.raises(RuntimeError):
        m.get_session_detail(88)  # demo -> no live access


# ---------------------------------------------------------------- v2 features
def test_slow_cycle_resources_jobs_and_anomalies(cfg):
    db, col = run_demo(cfg, start_phase=0, ticks=60, step=5)  # 300s of simulated time
    assert db.get_kv("resources")["log_pct"]
    kinds = {a["kind"] for a in db.query("SELECT kind FROM anomalies")}
    assert {"log_space", "open_transaction"} <= kinds
    assert db.query("SELECT * FROM job_baselines WHERE job='GeneraCheckCliente'")[0]["n"] >= 25
    assert db.query("SELECT * FROM job_failures WHERE job='Amilon_DW_MKT'")  # stored...
    assert not db.query("SELECT * FROM anomalies WHERE kind='job_failed'")  # ...but not alerted on first load
    assert db.query("SELECT * FROM qstats")
    res = db.get_kv("resources")
    assert "io_rates" in res


def test_io_latency_anomaly_and_window_queries(cfg):
    db, col = run_demo(cfg, start_phase=290, ticks=70, step=5)  # crosses the degraded-latency half of the cycle
    from query_optimizer import analytics
    assert db.query("SELECT * FROM anomalies WHERE kind='io_latency'")
    io = analytics.io_history(db, 60)
    assert io and io[0]["db"] == "tempdb"


def test_job_slow_uses_baseline(cfg):
    from query_optimizer.anomaly import AnomalyDetector
    d = AnomalyDetector(cfg)
    d.baselines = {"NightlyETL": {"n": 20, "median_s": 600, "p90_s": 700, "max_s": 900}}
    req = {"session_id": 9, "job_name": "NightlyETL", "total_elapsed_time": 1_500_000, "start_time": "x", "db": "d"}
    out = d._long_requests(0, [req])
    assert out and out[0]["kind"] == "job_slow" and out[0]["details"]["ratio_vs_median"] > 2
    ok = dict(req, session_id=10, total_elapsed_time=800_000)
    assert d._long_requests(0, [ok]) == []


def test_recurrence_and_saved_analysis(cfg, tmp_path, monkeypatch):
    cfgfile = tmp_path / "c.json"
    cfgfile.write_text(json.dumps({"demo": True, "db_path": cfg.db_path}))
    monkeypatch.setenv("QOA_CONFIG", str(cfgfile))
    db = Storage(cfg.db_path)
    src = DemoSource(cfg)
    col = Collector(cfg, db, src)
    base = time.time()
    real = time.time
    try:
        for cycle in range(2):  # two blocking episodes, 300s apart in demo time
            for i in range(30):
                t = base + cycle * 300 + i * 5 + 100
                src.t0 = t - (cycle * 300 + 70 + i * 5)
                time.time = lambda t=t: t
                col.tick(t)
            # let it resolve
            for i in range(30, 50):
                t = base + cycle * 300 + i * 5 + 100
                src.t0 = t - (cycle * 300 + 70 + i * 5)
                time.time = lambda t=t: t
                col.tick(t)
    finally:
        time.time = real
    evs = db.query("SELECT id, signature FROM blocking_events ORDER BY id")
    assert len(evs) >= 2 and evs[0]["signature"] == evs[1]["signature"]
    assert any("già visto" in a["message"] for a in db.query("SELECT message FROM anomalies WHERE kind='blocking'"))

    import importlib
    import query_optimizer.mcp_server as m
    m = importlib.reload(m)
    first = evs[0]["id"]
    assert m.save_analysis("blocking", first, "DDL waits behind ETL", "DROP INDEX vs ETL", "move job")["ok"]
    res = m.analyze_blocking_event(evs[1]["id"])
    assert res["similar_past_events"][0]["root_cause"] == "DROP INDEX vs ETL"
    assert m.find_similar_incidents(evs[1]["id"])["similar"]
    und = m.list_undiagnosed()
    assert all(e["id"] != first for e in und["blocking_events"])
    assert m.get_job_baselines()["baselines"]
    assert m.get_resource_snapshot()["log_pct"]
    assert m.get_io_history(60) is not None
    assert m.get_audit_log()[0]["action"] == "save_analysis"


class FakeLive:
    """Stands in for LiveSql in kill-guard tests."""
    def __init__(self, preview):
        self.preview, self.executed = preview, []

        class Src:
            _job_names = {"0XABC": "CriticalETL"}
            def _refresh_job_names(self): pass
        self._src = Src()

    def run(self, sql, database=None, max_rows=500):
        if "@@SPID" in sql:
            return [[{"spid": 999}]]
        if sql.startswith("KILL"):
            self.executed.append(sql)
            return []
        return [[dict(self.preview)]] if self.preview else [[]]


def _preview(**kw):
    p = {"session_id": 77, "login_name": "x", "program_name": "app", "is_user_process": True, "login_time": "T1",
         "log_mb": 10, "blocking_count": 2, "status": "running", "command": "UPDATE"}
    p.update(kw)
    return p


def test_kill_guard(cfg):
    from query_optimizer.actions import KillGuard
    db = Storage(cfg.db_path)
    live = FakeLive(_preview())
    g = KillGuard(cfg, db, live)
    assert g.request(77, "blocking everyone")["refused"]  # disabled by default
    cfg.allow_kill = True
    assert g.request(77, "")["refused"]  # reason required
    assert g.request(30, "x")["refused"]  # system session
    live.preview = _preview(program_name="SQLAgent - TSQL JobStep (Job 0xABC : Step 1)")
    cfg.protected_jobs = ["CriticalETL"]
    r = g.request(77, "x")
    assert r["refused"] and "Sessione protetta (CriticalETL)" in r["reason"]
    cfg.protected_jobs = []
    live.preview = _preview(log_mb=20_000)
    r = g.request(77, "x")
    assert r["refused"] and "rollback" in r["reason"]
    assert g.request(77, "x", force=True)["ok"]
    live.preview = _preview()
    req = g.request(77, "blocking 2 sessions")
    assert req["ok"] and req["target"]["blocking_count"] == 2
    live.preview = _preview(login_time="T2")  # session id reused by another connection
    assert g.confirm(req["token"])["refused"] and not live.executed
    live.preview = _preview()
    req = g.request(77, "again")
    res = g.confirm(req["token"])
    assert res["ok"] and live.executed == ["KILL 77"]
    assert g.confirm(req["token"])["refused"]  # single use
    actions = [a["action"] for a in db.query("SELECT action FROM audit")]
    assert "kill_executed" in actions and "kill_refused" in actions and "kill_requested" in actions


def test_plan_summary_and_deadlock_parsing():
    from query_optimizer.collector import _deadlock_summary
    from query_optimizer.plan_analysis import summarize_plan
    plan = ('<ShowPlanXML xmlns="http://schemas.microsoft.com/sqlserver/2004/07/showplan"><BatchSequence><Batch><Statements>'
            '<StmtSimple StatementText="SELECT 1" StatementSubTreeCost="9"><QueryPlan DegreeOfParallelism="4">'
            '<Warnings><PlanAffectingConvert ConvertIssue="Seek Plan" Expression="CONVERT_IMPLICIT(int,[a],0)"/><SpillToTempDb SpillLevel="2"/></Warnings>'
            '<MissingIndexes><MissingIndexGroup Impact="90"><MissingIndex Database="[d]" Schema="[dbo]" Table="[t]">'
            '<ColumnGroup Usage="EQUALITY"><Column Name="[a]"/></ColumnGroup></MissingIndex></MissingIndexGroup></MissingIndexes>'
            '<RelOp NodeId="0" PhysicalOp="Clustered Index Scan" EstimateRows="5" TableCardinality="5000000" EstimatedTotalSubtreeCost="9">'
            '<IndexScan><Object Table="[t]" Index="[PK]"/></IndexScan></RelOp></QueryPlan></StmtSimple></Statements></Batch></BatchSequence></ShowPlanXML>')
    s = summarize_plan(plan)["statements"][0]
    assert s["dop"] == "4" and len(s["warnings"]) == 2 and s["missing_indexes"][0]["impact_pct"] == 90
    assert s["scans"][0]["object"] == "[t].[PK]"
    dl = ('<event name="xml_deadlock_report"><data><value><deadlock><victim-list><victimProcess id="p1"/></victim-list>'
          '<process-list><process id="p1" spid="55" loginname="a" currentdbname="d"><inputbuf>UPDATE t SET x=1</inputbuf></process>'
          '<process id="p2" spid="60" loginname="b" currentdbname="d"><inputbuf>UPDATE u SET y=1</inputbuf></process></process-list>'
          '<resource-list><keylock objectname="d.dbo.t"/></resource-list></deadlock></value></data></event>')
    summ = _deadlock_summary(dl)
    assert "victim=p1" in summ and "spid 55" in summ and "spid 60" in summ


def test_webhook_notification(cfg, monkeypatch):
    import urllib.request
    calls = []

    class R:
        def read(self): return b""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=10: calls.append(json.loads(req.data)) or R())
    cfg.notify_webhook_url, cfg.notify_format = "http://hook.local/x", "text"
    db = Storage(cfg.db_path)
    col = Collector(cfg, db, DemoSource(cfg))
    col._raise({"kind": "log_space", "severity": "critical", "key": "k", "message": "log full", "details": {}})
    col._raise({"kind": "x", "severity": "warning", "key": "k2", "message": "meh", "details": {}})
    time.sleep(0.3)
    assert len(calls) == 1 and "log full" in calls[0]["text"]


def test_new_api_endpoints(cfg):
    app = create_app(cfg, start_collector=False)
    col = app.state.collector
    base = time.time()
    real = time.time
    try:
        for i in range(8):
            t = base + i * 5
            col.source.t0 = t - (70 + i * 5) - 300
            time.time = lambda t=t: t
            col.tick(t)
    finally:
        time.time = real
    c = TestClient(app)
    assert c.get("/api/jobs").json()["baselines"]
    assert c.get("/api/resources").json()["log_pct"]
    assert c.get("/api/io?minutes=5").status_code == 200
    assert c.get("/api/deadlocks").status_code == 200
    assert c.get("/api/top-queries/window?minutes=15").status_code == 200
    assert c.get("/api/audit").status_code == 200
    ev = c.get("/api/blocking").json()
    assert "seen_before" in ev[0] and "has_analysis" in ev[0]
    assert c.get(f"/api/blocking/{ev[0]['id']}/similar").status_code == 200
    assert c.get("/api/status").json()["allow_kill"] is False
