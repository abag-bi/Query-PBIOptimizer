import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from query_optimizer import job_analysis as ja, job_history as jh
from query_optimizer.app import create_app
from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.storage import Storage


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"))


@pytest.fixture
def db(cfg):
    d = Storage(cfg.db_path)
    Collector(cfg, d).tick()
    return d


def test_agent_time_helpers():
    assert jh.agent_dur(12345) == 1 * 3600 + 23 * 60 + 45
    assert jh.agent_dur(0) == 0
    assert jh.agent_ts(20261201, 93459) is not None and jh.agent_ts(0, 0) is None
    assert jh.invoked_by("The job succeeded.  The Job was invoked by Schedule 29 (Monthly).  The last step") == "schedule: Monthly"
    assert jh.procedures_in("EXEC dbo.usp_A @x=1\nexec [Amilon].[dbo].[usp_B]\nEXEC msdb.dbo.sp_start_job N'X'") == ["usp_A", "usp_B"]
    assert jh.started_jobs("Job 'Amilon_Analisi_SO_Carrefour' started successfully.") == ["Amilon_Analisi_SO_Carrefour"]


def test_ingest_is_incremental_and_links_steps(cfg):
    d = Storage(cfg.db_path)
    now = time.time()
    rows = jh.demo_rows(now, days=3)
    jh.ingest(d, rows[:100], now, 5, 7)
    first = d.query("SELECT COUNT(*) c FROM job_runs")[0]["c"]
    jh.ingest(d, rows[:100], now, 5, 7)   # same rows again: nothing duplicated
    assert d.query("SELECT COUNT(*) c FROM job_runs")[0]["c"] == first
    jh.ingest(d, rows[100:], now, 5, 7)
    assert jh.last_instance(d) == max(r["instance_id"] for r in rows)
    orphan = d.query("SELECT COUNT(*) c FROM job_steps WHERE run_id IS NULL")[0]["c"]
    assert orphan == 0
    assert d.query("SELECT COUNT(*) c FROM job_steps")[0]["c"] == sum(1 for r in rows if r["step_id"])


def test_ranking_and_findings(db):
    r = ja.ranking(db, 30)
    jobs = {j["job"]: j for j in r["jobs"]}
    assert jobs["Align_Spiiky_Users"]["fail_rate"] > 0.8
    assert jobs["Amilon_DW_Load"]["trend_pct"] > 0.3          # grew in the last week
    assert jobs["Zucchetti_Export_HOURLY"]["runs"] > 100 and jobs["Zucchetti_Export_HOURLY"]["overlap_share"] == 0
    assert r["sync"]["runs_total"] > 500


def test_recommendations_ranked_and_not_confounded(db):
    items = ja.recommendations(db, 30)["items"]
    kinds = {(i["job"], i["kind"]) for i in items}
    assert ("Align_Spiiky_Users", "failures") in kinds
    assert ("Amilon_DW_Load", "regression") in kinds
    # the overlap started with the regression: it must not be reported as the cause (contention) but as a note
    assert ("Amilon_DW_Load", "contention") not in kinds
    reg = next(i for i in items if i["job"] == "Amilon_DW_Load" and i["kind"] == "regression")
    assert "GeneraCheckCliente" in reg["why"] and reg["saving_min_week"] > 0
    savings = [i["saving_min_week"] or 0 for i in items]
    assert savings == sorted(savings, reverse=True)


def test_contention_detected_when_overlap_is_old(cfg):
    """A job that overlaps another all along (not only since the regression) and is slower then -> contention."""
    db = Storage(cfg.db_path)   # empty history: no demo jobs in the way
    now = time.time()
    rows, iid = [], 10_000
    from datetime import datetime
    def add(job, start, dur, name="s"):
        nonlocal iid
        d = datetime.fromtimestamp(start)
        for step in (1, 0):
            rows.append({"instance_id": iid, "job": job, "step_id": step, "step_name": name, "run_status": 1,
                         "run_date": int(d.strftime("%Y%m%d")), "run_time": int(d.strftime("%H%M%S")), "run_duration": jh._enc(dur),
                         "retries": 0, "sql_severity": 0, "message": "The job succeeded.  The Job was invoked by Schedule 1 (x).  The last step to run was step 1 (s)."})
            iid += 1
    base = datetime.fromtimestamp(now - 20 * 86400).replace(hour=1, minute=0, second=0).timestamp()
    for day in range(18):
        t = base + day * 86400
        add("Heavy", t, 3600)                                   # 01:00-02:00
        add("Victim", t + (1800 if day % 2 == 0 else 7200), 1800 if day % 2 else 3600)   # overlaps on even days: twice as slow
    jh.ingest(db, rows, now, 5, 0)
    items = ja.recommendations(db, 30)["items"]
    c = [i for i in items if i["kind"] == "contention" and i["job"] == "Victim"]
    assert c and "Heavy" in c[0]["title"]


def test_detail_and_profile(db):
    d = ja.detail(db, "Amilon_DW_Load", 30)
    assert [s["step_id"] for s in d["steps"]] == [1, 2, 3]
    assert max(d["steps"], key=lambda s: s["share"])["step_id"] == 2
    assert d["overlaps"][0]["job"] == "GeneraCheckCliente"
    assert d["starts_jobs"] == ["GeneraCheckCliente"] and d["definition"]["procedures"]
    assert d["step_stack"] and d["recommendations"]
    p = ja.load_profile(db)
    assert len(p["free_hours"]) == 6 and len(p["jobs_running"]["weekday"]) == 24


def test_run_stats_from_samples(cfg):
    d = Storage(cfg.db_path)
    now = time.time()
    for i in range(10):   # a job ran for 50 s, sampled every 5 s, blocked in half the samples
        t = now - 100 + i * 5
        d.execute("INSERT INTO requests(ts,session_id,status,command,cpu_time,elapsed_ms,logical_reads,writes,blocking_session_id,wait_type,wait_time,db,job_name,obj,stmt) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (t, 55, "running", "SELECT", i * 1000, i * 5000, i * 100, i * 10, 9 if i >= 5 else 0,
                                                              "LCK_M_S" if i >= 5 else "PAGEIOLATCH_SH", 100, "DB1", "J1", "usp_x", "select"))
    st = jh.run_stats(d, "J1", now - 100, now - 50, 5)
    assert st["cpu_s"] == 9.0 and st["reads"] == 900 and st["blocked_s"] == 25
    assert st["objects"][0]["name"] == "usp_x" and "LCK_M_S" in st["waits"]


def test_api_and_claude_job_flow(cfg):
    app = create_app(cfg, start_collector=False)
    Collector(cfg, app.state.db).tick()
    c = TestClient(app)
    r = c.get("/api/jobanalysis/ranking?days=30").json()
    assert r["jobs"] and r["sync"]["runs_total"] > 0
    d = c.get("/api/jobanalysis/detail?job=Amilon_DW_Load").json()
    assert d["steps"] and d["claude"] is None
    assert c.get("/api/jobanalysis/detail?job=nope").status_code == 404
    assert c.get("/api/jobanalysis/recommendations").json()["items"]
    assert c.get("/api/jobanalysis/profile").json()["free_hours"]
    assert c.get("/api/jobanalysis/plans?job=Amilon_DW_Load").json()["statements"]
    # Claude is only called by the explicit POST; fake backend here
    an = app.state.analyzer
    an.backend = lambda: ("cli", "fake")
    an.analyze = lambda kind, item, reason="": {"analysis": "Il passo 2 domina", "root_cause": "statistiche", "resolution": "aggiorna",
                                                 "actions": [{"type": "note", "label": "sposta", "why": "x"}]}
    assert c.post("/api/jobanalysis/analyze?job=nope").status_code == 404
    assert c.post("/api/jobanalysis/analyze?job=Amilon_DW_Load").json()["ok"]
    for _ in range(50):
        if an.jobs["job:Amilon_DW_Load"]["status"] == "done":
            break
        time.sleep(0.1)
    d = c.get("/api/jobanalysis/detail?job=Amilon_DW_Load").json()
    assert d["claude"]["root_cause"] == "statistiche" and d["claude_actions"][0]["label"] == "sposta"
    assert any(a["action"] == "job_analysis_requested" for a in app.state.db.query("SELECT action FROM audit"))


def test_prompt_and_mcp_registered():
    from query_optimizer.analyzer import build_prompt, READ_TOOLS
    assert "get_job_analysis" in build_prompt("job", "Amilon_DW_Load")
    from query_optimizer import mcp_server
    for t in ("get_job_ranking", "get_job_analysis", "get_job_recommendations", "get_job_plans"):
        assert t in READ_TOOLS and hasattr(mcp_server, t)


def test_purge_keeps_job_history_longer(db):
    n = db.query("SELECT COUNT(*) c FROM job_runs")[0]["c"]
    db.purge(7, job_days=365)
    assert db.query("SELECT COUNT(*) c FROM job_runs")[0]["c"] == n
    db.purge(7, job_days=7)
    assert db.query("SELECT COUNT(*) c FROM job_runs")[0]["c"] < n


# ---------------- v5.3: alerts, report, auto-analysis, simulation, Query Store, SSIS
def _runs_rows(job, durs, start0, step=86400, base_iid=50_000):
    from datetime import datetime
    rows = []
    for i, dur in enumerate(durs):
        d = datetime.fromtimestamp(start0 + i * step)
        rows.append({"instance_id": base_iid + i, "job": job, "step_id": 0, "step_name": "(Job outcome)", "run_status": 1,
                     "run_date": int(d.strftime("%Y%m%d")), "run_time": int(d.strftime("%H%M%S")), "run_duration": jh._enc(dur), "retries": 0,
                     "message": "The job succeeded.  The Job was invoked by Schedule 1 (x).  The last step to run was step 1 (s)."})
    return rows


def test_job_regression_alert_and_cooldown(cfg):
    d = Storage(cfg.db_path)
    col = Collector(cfg, d)
    now = time.time()
    base = _runs_rows("Slowing", [600] * 20 + [1200] * 3, now - 30 * 86400)
    assert ja.recent_vs_history(d, "Slowing") is None
    jh.ingest(d, base, now, 5, 0)
    r = ja.recent_vs_history(d, "Slowing")
    assert round(r["pct"], 2) == 1.0 and r["delta_s"] == 600
    col._job_alerts(now, {"Slowing"})
    col._job_alerts(now + 60, {"Slowing"})       # within 24 h: no second alert
    a = d.query("SELECT * FROM anomalies WHERE kind='job_regression'")
    assert len(a) == 1 and json.loads(a[0]["details"])["job"] == "Slowing"
    assert ja.recent_vs_history(d, "Zero") is None


def test_report_has_job_section(db):
    from query_optimizer import reports
    md = reports.period_md(db, 168, "X")
    assert "## Job (ultimi 7 giorni)" in md and "Amilon_DW_Load" in md and "Cosa si può migliorare" in md


def test_auto_analysis_for_jobs_is_opt_in(cfg):
    from query_optimizer.analyzer import ClaudeAnalyzer
    d = Storage(cfg.db_path)
    an = ClaudeAnalyzer(cfg, d)
    an.backend = lambda: ("cli", "fake")
    a = {"kind": "job_regression", "severity": "warning", "message": "m", "details": {"job": "J1"}}
    an.set_auto(True)
    assert not an.maybe_auto(a, 1, None)["started"]      # global switch on, jobs switch off: job kinds are not analysed
    cfg.auto_analyze_jobs = True
    an._q.put = lambda *_: None
    an.start = lambda: None
    r = an.maybe_auto(a, 1, None)
    assert r["started"] and "job:J1" in an.jobs
    d.set_kv("jobanalysis:J2", {"ts": time.time(), "analysis": "x"})
    a2 = {**a, "details": {"job": "J2"}}
    assert an.maybe_auto(a2, 2, None)["why"] == "already analysed today"
    an.set_auto(False)
    assert an.maybe_auto({**a, "details": {"job": "J3"}}, 3, None)["why"] == "off"


def test_simulation_counts_overlaps(db):
    r = ja.simulate(db, "GeneraCheckCliente", "03:30", 30)
    assert r["median_s"] > 0 and r["current_overlap_days"] > 0
    far = ja.simulate(db, "GeneraCheckCliente", "21:00", 30)   # evening: nobody else runs
    assert far["proposed_overlap_days"] == 0 and far["verdict"] == "meno sovrapposizioni"
    with pytest.raises(ValueError):
        ja.simulate(db, "GeneraCheckCliente", "25:99")
    with pytest.raises(ValueError):
        ja.simulate(db, "NoSuchJob", "03:00")


def test_integrations_degrade_cleanly_and_demo_matches(db):
    # before the slow cycle has read anything: clear messages, no crash
    i = ja.job_integrations(db, "Zucchetti_Export_HOURLY")
    assert i["ssis"]["packages"] and i["ssis"]["available"]       # demo source supplies SSISDB
    d = ja.detail(db, "Amilon_DW_Load", 30)
    assert d["integrations"]["querystore"]["regressions"]           # demo Query Store regression on usp_CaricaFactVoucher
    kinds = {r["kind"] for r in ja.recommendations(db, 30)["items"]}
    assert "plan_regression" in kinds
    assert ja.integrations(db)["ssis"]["available"]


def test_ssis_and_querystore_helpers():
    from query_optimizer import querystore, ssis
    assert ssis.packages_in('/ISSERVER "\\"\\SSISDB\\DW\\P\\Carica Voucher.dtsx\\"" /SERVER x') == ["Carica Voucher.dtsx"]
    class NoDb:
        def run_one(self, sql):
            return [{"id": None}]
    out = ssis.collect(NoDb())
    assert out["available"] is False and "SSISDB" in out["reason"]
    class Denied:
        def run_one(self, sql):
            if "DB_ID" in sql:
                return [{"id": 7}]
            raise RuntimeError("The SELECT permission was denied")
    assert "permessi" in ssis.collect(Denied())["reason"]
    assert querystore.findings({"regressions": []}) == []
    f = querystore.findings(querystore.demo())
    assert f[0]["kind"] == "plan_regression"
    s = ssis.summarize([{"package_name": "p.dtsx", "folder_name": "f", "project_name": "pr", "status": 4, "start_time": "2026-01-01 00:00:00", "dur_s": 5},
                        {"package_name": "p.dtsx", "folder_name": "f", "project_name": "pr", "status": 7, "start_time": "2025-12-31 00:00:00", "dur_s": 400}],
                       [], [{"package_name": "p.dtsx", "source": "src", "message": "boom", "t": "x", "execution_id": 1}])
    assert s["p.dtsx"]["failed"] == 1 and s["p.dtsx"]["last_errors"][0]["message"] == "boom"


def test_api_simulate_and_notification_targets_job(cfg):
    app = create_app(cfg, start_collector=False)
    col = Collector(cfg, app.state.db)
    col.tick()
    c = TestClient(app)
    assert c.get("/api/jobanalysis/simulate?job=GeneraCheckCliente&start=04:00").json()["start"] == "04:00"
    assert c.get("/api/jobanalysis/simulate?job=GeneraCheckCliente&start=zz").status_code == 400
    assert c.get("/api/jobanalysis/integrations").json()["querystore"]["regressions"] >= 1
    app.state.db.add_anomaly("job_regression", "warning", "k", "Il job J è più lento", {"job": "GeneraCheckCliente", "recent_s": 3000, "base_s": 1500})
    items = c.get("/api/notifications?min_severity=warning").json()["items"]
    it = next(i for i in items if i["kind"] == "job_regression")
    assert it["ask_kind"] == "job" and it["ask_id"] == "GeneraCheckCliente" and it["suggestions"]


def test_slow_cycle_does_not_block_tick(tmp_path):
    import threading, time
    from query_optimizer.config import Config
    from query_optimizer.storage import Storage
    from query_optimizer.collector import Collector
    cfg = Config(demo=True, db_path=str(tmp_path / "t.db"))
    c = Collector(cfg, Storage(cfg.db_path))
    c.async_slow = True
    gate = threading.Event()
    c.tick_slow = lambda now: gate.wait(5)
    t0 = time.time()
    c._slow_dispatch(t0)
    assert c.slow_running_since is not None
    c._slow_dispatch(t0 + 1)          # second call must not start another run nor block
    assert time.time() - t0 < 1
    gate.set()
    c._slow_thread.join(3)
    assert c.slow_running_since is None


def test_run_history_has_per_run_stats_steps_and_baseline(cfg):
    app = create_app(cfg)
    c = TestClient(app)
    col = app.state.collector
    col.tick()
    d = col.db
    jobs = [r["job"] for r in d.query("SELECT job, COUNT(*) n FROM job_runs GROUP BY job ORDER BY n DESC")]
    assert jobs
    job = jobs[0]
    r = c.get("/api/jobanalysis/runs", params={"job": job, "days": 30}).json()
    assert r["count"] > 0 and r["runs"][0]["start"] >= r["runs"][-1]["start"]
    x = r["runs"][0]
    for k in ("dur_s", "status_text", "verdict", "steps", "failed_steps", "overlaps", "incidents"):
        assert k in x
    assert any(run["steps"] for run in r["runs"])
    failing = [run for run in r["runs"] if run["status"] == 0]
    for run in failing:
        assert run["message"] or run["failed_steps"]
    # an incident on that job during a run is linked to it
    run = r["runs"][0]
    a = {"kind": "job_slow", "severity": "warning", "key": "k", "message": "m", "details": {"job": job}}
    aid = d.add_anomaly("job_slow", "warning", "k", "m", a["details"])
    d.execute("UPDATE anomalies SET ts=? WHERE id=?", (run["start"] + 10, aid))
    from query_optimizer import incidents as inc
    inc.attach(d, aid, a, run["start"] + 10)
    again = c.get("/api/jobanalysis/runs", params={"job": job, "days": 30}).json()["runs"][0]
    assert again["incidents"]


class _FakeSrc:
    def __init__(self, rows):
        self.rows = rows
        self.jobhist_last = 0

    def jobhist_check(self, days):
        ids = [r["instance_id"] for r in self.rows]
        return {"n": len(ids), "a": min(ids), "b": max(ids)}


def test_history_is_reconciled_with_the_server_not_with_what_the_dashboard_saw(cfg):
    d = Storage(cfg.db_path)
    col = Collector(cfg, d)
    now = time.time()
    rows = jh.demo_rows(now, days=20)
    server_n = len(rows)
    # the monitor only ever saw the last part of the history (installed later / copy interrupted)
    jh.ingest(d, rows[len(rows) // 2:], now, 5, 7)
    src = _FakeSrc(rows)
    col._job_history_check(src, now, None)
    chk = d.get_kv("jobhist_check")
    assert chk["server_rows"] == server_n and chk["missing"] > 0 and not chk["ok"]
    assert src.jobhist_full and src.jobhist_last == min(r["instance_id"] for r in rows) - 1
    # the re-read adds the missing rows without duplicating the others and without raising 'new run' alerts twice
    before = d.query("SELECT COUNT(*) c FROM job_runs")[0]["c"]
    res = jh.ingest(d, rows, now, 5, 7)
    after = d.query("SELECT COUNT(*) c FROM job_runs")[0]["c"]
    assert after > before and len(res["runs"]) == after - before
    col._job_history_check(_FakeSrc(rows), now + 86400, None)
    assert d.get_kv("jobhist_check")["missing"] == 0 and d.get_kv("jobhist_check")["ok"]
    # an unfixable mismatch with the same server count is not re-read every day...
    d.execute("DELETE FROM job_runs WHERE instance_id=(SELECT MAX(instance_id) FROM job_runs)")
    s2 = _FakeSrc(rows)
    col._job_history_check(s2, now + 2 * 86400, None)
    assert not getattr(s2, "jobhist_full", False)
    # ...but as soon as the server count changes (new history appears) it is checked again
    extra = dict(rows[-1], instance_id=rows[-1]["instance_id"] + 5000)
    s3 = _FakeSrc(rows + [extra])
    col._job_history_check(s3, now + 3 * 86400, None)
    assert s3.jobhist_full


def test_resync_endpoint_and_timeline_uses_server_history(cfg):
    app = create_app(cfg)
    c = TestClient(app)
    app.state.collector.tick()
    assert c.post("/api/jobanalysis/resync", json={"days": 30}).json()["ok"]
    assert app.state.db.get_kv("jobhist_resync")["days"] == 30
    assert c.get("/api/jobanalysis/ranking").json()["sync"]["resync_pending"] is True
    d = app.state.db
    now = time.time()
    d.execute("INSERT INTO job_runs(instance_id,job,run_start,run_end,dur_s,status) VALUES(999999,'OldJob',?,?,600,1)", (now - 7200, now - 6600))
    tl = c.get("/api/jobs/timeline?minutes=300").json()
    assert any(t["job"] == "OldJob" and t.get("from_server") for t in tl)
