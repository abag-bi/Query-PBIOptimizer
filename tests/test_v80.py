"""v8.0: finestra di scelta dello strumento e sezione Power BI (ex PBI Manager)."""
import sqlite3
import time
from pathlib import Path

import pytest
from query_optimizer.config import Config

STATIC = Path(__file__).resolve().parents[1] / "query_optimizer" / "static"


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="off")


def _client(cfg):
    from fastapi.testclient import TestClient
    from query_optimizer.app import create_app
    app = create_app(cfg, start_collector=False)
    return TestClient(app), app


def _wait(c, tid):
    for _ in range(200):
        t = c.get(f"/api/pbi/task/{tid}").json()
        if t["status"] != "running":
            return t
        time.sleep(0.05)
    raise AssertionError("task non terminato")


def test_version_8_or_later():
    from query_optimizer import __version__
    assert int(__version__.split(".")[0]) >= 8


def test_launcher_and_routes(cfg):
    c, _ = _client(cfg)
    home = c.get("/").text
    assert "In quale strumento vuoi entrare?" in home and 'href="/sql"' in home and 'href="/pbi"' in home
    assert "location.replace('/sql'+h)" in home          # /#notif=12 e i link vecchi vanno alla dashboard SQL
    assert 'id="mainRT"' in c.get("/sql").text            # la dashboard SQL Server è intatta, solo spostata su /sql
    assert "/static/pbi.js" in c.get("/pbi").text
    # v8.4: il passaggio a Power BI è il selettore a due schede (toolswitch.js), presente in entrambe le pagine
    assert 'id="toolSwitch"' in (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="toolSwitch"' in (STATIC / "pbi.html").read_text(encoding="utf-8")
    assert "href=\"${href}\"" in (STATIC / "toolswitch.js").read_text(encoding="utf-8") and "'/pbi'" in (STATIC / "toolswitch.js").read_text(encoding="utf-8")


def test_overview_etag_and_counts(cfg):
    c, _ = _client(cfg)
    r = c.get("/api/pbi/overview")
    assert r.status_code == 200
    o = r.json()
    assert o["monitored"] >= 15 and o["counts"]["Failed"] >= 1 and o["counts"]["Unknown"] >= 1
    assert all("usage metrics" not in d["dataset_name"].lower() for d in o["datasets"])
    assert o["timeline"] and o["daily"] and o["rs"]["reports"] and o["ssas"]
    r2 = c.get("/api/pbi/overview", headers={"If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304


def test_tables_jobs_link_and_pipeline(cfg):
    c, app = _client(cfg)
    ds = next(d for d in c.get("/api/pbi/overview").json()["datasets"] if d["dataset_name"] == "Spiiky Users")
    did = ds["dataset_id"]
    tj = _wait(c, c.post(f"/api/pbi/dataset/{did}/tables").json()["task"])
    assert tj["status"] == "done", tj
    rows = tj["result"]["rows"]
    assert rows and rows[0]["status"] == "Failed" and rows[0]["job"] == "Align_Spiiky_Users"   # i job in errore in cima
    assert "Scanner API" in tj["result"]["info"]
    assert c.post(f"/api/pbi/dataset/{did}/link-all").json()["linked"] >= 1
    pr = _wait(c, c.post(f"/api/pbi/dataset/{did}/pipeline?force=1").json()["task"])
    assert pr["status"] == "done", pr
    assert pr["result"]["tables_failed"] == 0 and pr["result"]["refresh_triggered"]
    assert "Align_Spiiky_Users" in app.state.pbi.sql.started            # job in errore rilanciato dalla retry
    ev = {r["event_type"] for r in c.get(f"/api/pbi/logs?dataset_id={did}").json()}
    assert {"JOB_ERROR", "RETRY_SUCCESS", "PBI_TRIGGER"} <= ev


def test_manual_refresh_and_monitor_toggle(cfg):
    c, _ = _client(cfg)
    did = c.get("/api/pbi/overview").json()["datasets"][0]["dataset_id"]
    assert c.post(f"/api/pbi/dataset/{did}/refresh").json()["ok"]
    d = c.get(f"/api/pbi/dataset/{did}").json()
    assert d["history"][0]["status"] == "Unknown" and d["schedule"]["enabled"]
    assert c.post("/api/pbi/datasets/monitor", json={"ids": [did], "on": False}).json()["changed"] == 1
    assert did not in {x["dataset_id"] for x in c.get("/api/pbi/overview").json()["datasets"]}


def test_mappings_crud_and_validation(cfg):
    c, _ = _client(cfg)
    assert c.post("/api/pbi/mappings", json={"database_name": "DW", "schema_name": "dbo", "table_name": "T", "job_type": "AGENT_JOB"}).status_code == 400
    r = c.post("/api/pbi/mappings", json={"database_name": "DW", "schema_name": "dbo", "table_name": "T", "job_type": "AGENT_JOB", "job_name": "J",
                                          "max_retries": 5, "retry_delay_seconds": 10, "backoff_factor": 1.5, "auto_retry": 0})
    mid = r.json()["mapping_id"]
    m = next(x for x in c.get("/api/pbi/mappings?q=T&db=DW").json() if x["mapping_id"] == mid)
    assert m["max_retries"] == 5 and m["auto_retry"] == 0
    assert c.delete(f"/api/pbi/mappings/{mid}").json()["ok"]


def test_discovery_and_import(cfg):
    c, _ = _client(cfg)
    dbs = c.get("/api/pbi/databases").json()
    t = _wait(c, c.post("/api/pbi/discovery", json={"databases": dbs}).json()["task"])
    assert t["status"] == "done", t
    rows = t["result"]["rows"]
    assert any(r["job"] == "Amilon_DW_v4_0" and r["table"] == "FactVoucher" for r in rows)
    assert any(r["kind"] == "VIEW" for r in rows)                      # le viste ereditano procedura e job della tabella base
    n = c.post("/api/pbi/discovery/import", json={"rows": rows}).json()["imported"]
    assert n >= 10 and c.post("/api/pbi/discovery/import", json={"rows": rows}).json()["imported"] == 0


def test_logs_csv(cfg):
    c, _ = _client(cfg)
    r = c.get("/api/pbi/logs.csv")
    assert r.status_code == 200 and "evento" in r.text.splitlines()[0]


def test_import_legacy_reads_only_monitored_from_env(cfg, tmp_path):
    old = tmp_path / "PBI_Manager"
    old.mkdir()
    con = sqlite3.connect(old / "orchestrator.db")
    con.executescript("""
    CREATE TABLE pbi_dataset_meta(dataset_id TEXT PRIMARY KEY, workspace_id TEXT, workspace_name TEXT, dataset_name TEXT, updated_ts TEXT);
    CREATE TABLE dataset_tables(id INTEGER PRIMARY KEY, dataset_id TEXT, schema_name TEXT, table_name TEXT);
    CREATE TABLE table_job_mapping(mapping_id INTEGER PRIMARY KEY, schema_name TEXT, table_name TEXT, job_type TEXT, job_name TEXT, proc_schema TEXT, proc_name TEXT, database_name TEXT, is_active INTEGER, notes TEXT);
    CREATE TABLE retry_policy(policy_id INTEGER PRIMARY KEY, mapping_id INTEGER, max_retries INTEGER, retry_delay_seconds INTEGER, backoff_factor REAL, auto_retry INTEGER, alert_after_attempt INTEGER);
    CREATE TABLE pbi_refresh_history(history_id INTEGER PRIMARY KEY, recorded_ts TEXT, dataset_id TEXT, request_id TEXT, pbi_status TEXT, start_time TEXT, end_time TEXT, error_code TEXT, error_message TEXT, triggered_by TEXT);
    CREATE TABLE orchestration_log(log_id INTEGER PRIMARY KEY, log_ts TEXT, dataset_id TEXT, schema_name TEXT, table_name TEXT, job_name TEXT, event_type TEXT, status TEXT, message TEXT, attempt_number INTEGER, duration_ms INTEGER);
    INSERT INTO pbi_dataset_meta VALUES('ds1','ws1','WS Uno','Vendite','2026-08-01');
    INSERT INTO dataset_tables VALUES(1,'ds1','datasource','Amilon_DW');
    INSERT INTO table_job_mapping VALUES(7,'dbo','FactX','AGENT_JOB','JobX',NULL,NULL,'Amilon_DW',1,NULL);
    INSERT INTO retry_policy VALUES(1,7,4,30,2.0,1,2);
    INSERT INTO pbi_refresh_history VALUES(1,'x','ds1','r1','Completed','2026-08-01T05:00:00Z','2026-08-01T05:20:00Z',NULL,NULL,'AUTOMATIC');
    INSERT INTO pbi_refresh_history VALUES(2,'y','ds1','r1','Completed','2026-08-01T05:00:00Z','2026-08-01T05:20:00Z',NULL,NULL,'AUTOMATIC');
    INSERT INTO orchestration_log VALUES(1,'2026-08-01T06:00:00+00:00','ds1',NULL,NULL,NULL,'CHECK_REFRESH','INFO','ok',0,NULL);
    """)
    con.commit()
    con.close()
    (old / ".env").write_text("PBI_CLIENT_SECRET=supersegreto\nMONITORED_DATASETS=ws1:ds1,ws2:ds2\n", encoding="utf-8")
    c, app = _client(cfg)
    r = c.post("/api/pbi/import-legacy", json={"path": str(old / "orchestrator.db")}).json()
    assert r["datasets"] == 1 and r["mappings"] == 1 and r["policies"] == 1 and r["monitored"] == 2 and r["refreshes"] == 1 and r["logs"] == 1
    st = app.state.pbi.store
    m = st.mappings(["Amilon_DW"])[0]
    assert m["job_name"] == "JobX" and m["max_retries"] == 4
    assert "supersegreto" not in str(app.state.db.query("SELECT * FROM pbi_log")) and app.state.cfg.pbi_client_secret == ""


def test_failed_refresh_raises_alert_once(cfg):
    _, app = _client(cfg)
    eng = app.state.pbi
    got = []
    eng.raise_fn = lambda a, now: got.append(a)
    d = eng.store.monitored()[0]
    now = time.time()
    item = {"requestId": "x1", "status": "Failed", "startTime": now - 300, "endTime": now - 60, "_errorMessage": "gateway offline"}
    for ch in eng.store.save_refreshes(d["dataset_id"], [item]):
        eng._alert_refresh(d, ch)
    assert got and got[0]["kind"] == "pbi_refresh_failed" and "gateway offline" in got[0]["details"]["error"]
    assert eng.store.save_refreshes(d["dataset_id"], [item]) == []      # stesso refresh già visto: niente doppio avviso


def test_poll_demo_and_status(cfg):
    _, app = _client(cfg)
    st = app.state.pbi.poll()
    assert st["service"]["datasets"] >= 15 and not st["errors"]


def test_roles_for_pbi_endpoints():
    from query_optimizer.users import required_role
    assert required_role("GET", "/api/pbi/overview") == "viewer"
    assert required_role("POST", "/api/pbi/dataset/x/refresh") == "operator"
    assert required_role("POST", "/api/pbi/job/start") == "operator"
    assert required_role("POST", "/api/pbi/auth/device") == "admin"
    assert required_role("POST", "/api/pbi/import-legacy") == "admin"


def test_settings_schema_has_pbi_and_secret():
    from query_optimizer import settings_schema
    keys = {f["key"] for g in settings_schema.GROUPS if g["id"] == "pbi" for f in g["fields"]}
    assert {"pbi_auth_mode", "pbi_client_id", "pbi_client_secret", "pbi_auto_orchestrate", "pbi_rs_enabled"} <= keys
    assert "pbi_client_secret" in settings_schema.SECRETS


def test_fuzzy_and_m_parser():
    from query_optimizer.pbi.engine import fuzzy
    from query_optimizer.pbi.client import PowerBIClient
    assert fuzzy("Sconti AON Portugal", "SCONTI_AON") and not fuzzy("abc", "abcdef")
    assert PowerBIClient._parse_source_table('Source{[Schema="dbo",Item="FactSales"]}[Data]') == ("dbo", "FactSales")
    assert PowerBIClient._parse_source_table("SELECT * FROM [mkt].[Campagne] WHERE 1=1") == ("mkt", "Campagne")


def test_pbi_page_assets():
    js = (STATIC / "pbi.js").read_text(encoding="utf-8")
    for token in ("If-None-Match", "document.hidden", "/api/pbi/overview", "/api/v7/ask", "Collega tutti al dataset", "Importa dal PBI Manager", "Discovery"):
        assert token in js


def test_mcp_powerbi_tools(cfg, tmp_path, monkeypatch):
    import importlib
    import json as _json
    _client(cfg)                                          # crea i dati demo Power BI nel file
    f = tmp_path / "c.json"
    f.write_text(_json.dumps({"demo": True, "db_path": cfg.db_path}))
    monkeypatch.setenv("QOA_CONFIG", str(f))
    import query_optimizer.mcp_server as m
    m = importlib.reload(m)
    s = m.get_powerbi_status(only_problems=True)
    assert s["datasets"] and all(d["status"] in ("Failed", "Disabled", "Unknown") for d in s["datasets"])
    d = m.get_powerbi_dataset(s["datasets"][0]["dataset_id"])
    assert d["history"] and d["dataset"]["dataset_name"]


def test_delegated_auth_states(tmp_path):
    from query_optimizer.pbi.auth import make_client
    cfg = Config(db_path=str(tmp_path / "t.sqlite"), pbi_auth_mode="delegated", pbi_client_id="")
    c, st = make_client(cfg, tmp_path, {})
    assert c is None and "Client ID" in st["why"]
    cfg.pbi_client_id = "00000000-0000-0000-0000-000000000000"
    c, st = make_client(cfg, tmp_path, {})
    assert c is None and st["ok"] is False and "Accedi" in st["why"]
    cfg.pbi_auth_mode = "service_principal"
    c, st = make_client(cfg, tmp_path, {})
    assert c is None and "secret" in st["why"]
