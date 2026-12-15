import json
import time

import pytest
from fastapi.testclient import TestClient

from query_optimizer import archive, deps, job_history, whatif, baselines
from query_optimizer.app import create_app
from query_optimizer.config import Config, load_config
from query_optimizer.storage import Storage


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "m.sqlite"), history_file=str(tmp_path / "h.sqlite"), server="SRV",
                  job_deadlines={"Amilon_DW_Load": "06:30"})


@pytest.fixture
def db(cfg):
    d = Storage(cfg.db_path)
    now = time.time()
    d.set_kv("job_defs", job_history.demo_definitions(now))
    d.set_kv("deps", deps.demo_links())
    job_history.ingest(d, job_history.demo_rows(now), now, 30, 30)
    return d


# ---- dependency map
def test_deps_graph_impact(db, cfg):
    g = deps.graph_from_db(db, cfg)
    assert g.to_dict()["kinds"]["cube"] == 1
    r = deps.impact(g, "table:amilon_dw_v4_0.dbo.dimcliente")
    assert set(r["affected_jobs"]) == {"Amilon_DW_Load", "GeneraCheckCliente"} and r["affected_cubes"] == ["Amilon_Vendite"]
    j = deps.impact(g, "job:amilon_dw_load")
    assert any(s["job"] == "GeneraCheckCliente" for s in j["shared_tables_with"])
    assert deps.impact(g, "job:nope") is None
    assert deps.find(g, "voucher", "table")


def test_deps_table_parsing_marks_writes():
    defs = {"J": {"enabled": True, "schedules": [], "starts_jobs": [], "steps": [{"subsystem": "TSQL", "database": "D", "procedures": [], "packages": [],
            "command": "INSERT INTO dbo.Dest SELECT * FROM stg.Src s JOIN #tmp t ON 1=1"}]}}
    g = deps.build(defs, None)
    assert g.out["job:j"]["table:d.dbo.dest"] == "scrive" and g.out["job:j"]["table:d.stg.src"] == "usa"
    assert not any("tmp" in n for n in g.nodes)


# ---- what-if / capacity
def test_whatif_simulate_and_suggest(db, cfg):
    r = whatif.simulate(db, cfg, "GeneraCheckCliente", "02:30")      # lands on top of Amilon_DW_Load (shares DimCliente)
    assert r["before"]["conflicts"] and r["verdict"] in ("peggiora", "invariato")
    r2 = whatif.simulate(db, cfg, "GeneraCheckCliente", "06:00")
    assert r2["verdict"] == "migliora" and not r2["after"]["conflicts"] and r2["schedule"] == "Daily"
    with pytest.raises(ValueError):
        whatif.simulate(db, cfg, "GeneraCheckCliente", "99:99")
    with pytest.raises(KeyError):
        whatif.simulate(db, cfg, "Nope", "03:00")
    s = whatif.suggest(db, cfg, "GeneraCheckCliente")
    assert len(s["candidates"]) == 5 and s["candidates"][0]["score"] <= s["candidates"][-1]["score"]


def test_growth_detects_trend(db):
    g = whatif.growth(db)
    assert g and g[0]["growth_pct"] > 15


def test_subday_expansion():
    assert whatif._starts({"start": "07:00", "end": "19:00", "subday_type": 8, "subday_interval": 1}) == list(range(420, 1141, 60))
    assert whatif._starts({"start": "02:00", "subday_type": 1}) == [120]


# ---- long-term history
def test_archive_file_sync_incremental_and_tail(db, cfg):
    a = archive.Archiver(cfg, db)
    r = a.sync()
    assert r["ok"] and a.status()["counts"]["job_runs"] == db.query("SELECT COUNT(*) c FROM job_runs")[0]["c"]
    aid = db.add_anomaly("x", "warning", "k", "m", {})
    a.sync()
    db.execute("UPDATE anomalies SET analysis='fatto' WHERE id=?", (aid,))
    a.sync()                                                       # mutable table: the update reaches the archive
    assert a._be().query("SELECT analysis FROM anomalies WHERE id=?", (aid,))[0]["analysis"] == "fatto"
    n = a.status()["counts"]["job_runs"]
    a.sync()
    assert a.status()["counts"]["job_runs"] == n                   # idempotent
    assert a.job_history("Amilon_DW_Load")


def test_archive_metrics_buckets_only_closed(db, cfg):
    now = time.time()
    with db._lock:
        db.conn.executemany("INSERT INTO metrics(ts,cpu_sql,batch_per_sec,blocked_processes,active_requests,running_jobs,ple) VALUES(?,?,?,?,?,?,?)",
                            [(now - 3600 + i * 30, 10 + i % 5, 100, 0, 3, 1, 3000) for i in range(100)])
        db.conn.commit()
    a = archive.Archiver(cfg, db)
    a.sync(now)
    rows = a._be().query("SELECT * FROM metrics_5m")
    assert rows and all(r["ts"] < now // 300 * 300 for r in rows)


def test_migrate_between_backends_and_switch(db, cfg, tmp_path):
    a = archive.Archiver(cfg, db)
    a.sync()
    dst = archive.FileBackend(str(tmp_path / "other.sqlite"))
    res = archive.migrate(a._be(), dst)
    assert res["ok"] and res["tables"]["job_runs"]["target"] == res["tables"]["job_runs"]["source"] > 0


class FakeConn:
    def __init__(self, log): self.log = log
    def cursor(self): return self
    def execute(self, sql, params=()): self.log.append((sql, tuple(params))); return self
    def fetchone(self): return (0,)
    def close(self): pass


def test_sqlserver_backend_statements(cfg):
    cfg.history_sql_database = "qoa_history"
    log = []
    be = archive.SqlServerBackend(cfg, connect=lambda db: FakeConn(log))
    sqls = " ".join(s for s, _ in log)
    assert "CREATE DATABASE [qoa_history]" in sqls and "dbo.job_runs" in sqls and "PRIMARY KEY([server], [instance_id])" in sqls
    log.clear()
    cols = archive._cols("job_runs")
    be.upsert("job_runs", "SRV", [tuple(range(len(cols)))])
    sql, params = log[0]
    assert sql.startswith("UPDATE dbo.job_runs") and "IF @@ROWCOUNT = 0 INSERT INTO dbo.job_runs" in sql and sql.count("?") == len(params)
    with pytest.raises(ValueError):
        archive.SqlServerBackend(Config(history_sql_database="x; DROP"), connect=lambda d: FakeConn([]))


def test_sqlserver_password_never_in_conn_errors(cfg):
    cfg.history_sql_auth, cfg.history_sql_user, cfg.history_sql_password = "sql", "u", "PWSECRET"
    cfg.history_backend = "sqlserver"
    a = archive.Archiver(cfg, Storage(cfg.db_path))
    def boom(self, database): raise RuntimeError("login failed PWSECRET")
    import query_optimizer.archive as m
    old = m.SqlServerBackend._pyodbc_connect
    m.SqlServerBackend._pyodbc_connect = boom
    try:
        r = a.sync()
    finally:
        m.SqlServerBackend._pyodbc_connect = old
    assert not r["ok"] and "PWSECRET" not in json.dumps(a.status()) and "PWSECRET" not in r["error"]


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"server": "SRV1"}))
    cfg = load_config(str(path))
    cfg.demo, cfg.db_path, cfg.claude_backend = True, str(tmp_path / "t.sqlite"), "off"
    cfg.history_file = str(tmp_path / "h.sqlite")
    return cfg, path, TestClient(create_app(cfg, start_collector=False), follow_redirects=False)


def test_endpoints(env):
    cfg, path, c = env
    now = time.time()
    st = c.app.state if hasattr(c.app, "state") else None
    from query_optimizer import job_history as jh
    import query_optimizer.app as appmod
    # seed through the app's own storage
    db = Storage(cfg.db_path)
    db.set_kv("job_defs", jh.demo_definitions(now)); db.set_kv("deps", deps.demo_links())
    jh.ingest(db, jh.demo_rows(now), now, 30, 30)
    assert c.get("/api/deps?kind=job").json()["summary"]["nodes"] > 0
    assert c.get("/api/deps/impact?node=job:amilon_dw_load").status_code == 200
    assert c.get("/api/deps/impact?node=job:zzz").status_code == 404
    w = c.post("/api/whatif", json={"job": "GeneraCheckCliente", "to": "06:00"})
    assert w.status_code == 200 and w.json()["verdict"] == "migliora"
    assert c.post("/api/whatif", json={"job": "GeneraCheckCliente", "to": "xx"}).status_code == 400
    assert c.get("/api/whatif/suggest?job=GeneraCheckCliente").json()["candidates"]
    assert "jobs" in c.get("/api/capacity/growth").json()
    assert c.post("/api/archive/sync").json()["ok"]
    s = c.get("/api/archive/status").json()
    assert s["backend"] == "file" and s["counts"]["job_runs"] > 0
    assert c.get("/api/archive/job-history?job=Amilon_DW_Load").json()
    assert c.post("/api/archive/migrate", json={"to": "file"}).status_code == 400    # same as current


def test_history_settings_validation_and_secret(env):
    cfg, path, c = env
    assert c.put("/api/settings", json={"history_backend": "sqlserver", "history_sql_auth": "sql"}).status_code == 400
    assert c.put("/api/settings", json={"history_backend": "sqlserver", "history_sql_database": "a b"}).status_code == 400
    ok = c.put("/api/settings", json={"history_sql_password": "PWSECRET", "history_retention_days": 400})
    assert ok.status_code == 200
    j = c.get("/api/settings").json()
    assert j["values"]["history_sql_password"] == {"set": True} and "PWSECRET" not in json.dumps(j)
    assert any(g["id"] == "history" for g in j["groups"])


def test_incident_diagnose_endpoint(env, monkeypatch):
    cfg, path, c = env
    db = Storage(cfg.db_path)
    from query_optimizer import incidents
    aid = db.add_anomaly("blocking", "critical", "k", "blocco", {"head_session": 55})
    iid = incidents.attach(db, aid, {"kind": "blocking", "severity": "critical", "message": "blocco", "details": {"head_session": 55}, "key": "k"})
    assert iid
    r = c.post(f"/api/incidents/{iid}/diagnose")
    assert r.status_code == 503                       # claude backend is off in this test: nothing is run
    assert c.post("/api/incidents/9999/diagnose").status_code == 404
    got = c.get(f"/api/incidents/{iid}").json()
    assert got["diagnosis"] is None and "diagnosis_actions" in got
    db.set_kv(f"incident_diag:{iid}", {"ts": time.time(), "source": "manual-cli", "analysis": "x", "root_cause": "y", "resolution": "z"})
    assert c.get(f"/api/incidents/{iid}").json()["diagnosis"]["root_cause"] == "y"


def test_analyzer_incident_prompt_and_store(db, cfg):
    from query_optimizer import analyzer
    p = analyzer.build_prompt("incident", 7, "ctx")
    assert "get_incidents(incident_id=7)" in p and "get_dependency_impact" in p
    an = analyzer.ClaudeAnalyzer(cfg, db)
    an._store("incident", 7, {"analysis": "a", "root_cause": "r", "resolution": "s", "actions": []}, "manual-cli")
    assert db.get_kv("incident_diag:7")["root_cause"] == "r"
