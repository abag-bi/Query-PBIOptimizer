"""v8.1.1: percorso REALE (non demo) con un finto server Power BI e un finto account: era il buco che aveva nascosto
l'errore «'DelegatedAuth' object has no attribute 'get_token_silent'»."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from query_optimizer.config import Config

T0 = time.time()      # fisso: con l'ora di ogni richiesta lo stesso refresh cambiava inizio a cavallo del secondo
HITS = {"refreshes_get": 0, "post": []}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, headers=None):
        b = json.dumps(obj if obj is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer tok":
            return self._send(401, {"error": {"code": "TokenExpired"}})
        p = self.path
        if p.endswith("/groups"):
            return self._send(200, {"value": [{"id": "w1", "name": "Vendite"}]})
        if p.endswith("/groups/w1/datasets"):
            return self._send(200, {"value": [{"id": "d1", "name": "Vendite Giornaliere", "isRefreshable": True, "configuredBy": "a@b", "webUrl": "https://x"}]})
        if "/refreshes" in p:
            HITS["refreshes_get"] += 1
            if HITS["refreshes_get"] == 1:
                return self._send(429, {}, {"Retry-After": "0"})
            now = T0
            iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
            return self._send(200, {"value": [{"requestId": "r2", "status": "Failed", "startTime": iso(now - 600), "endTime": iso(now - 300), "refreshType": "Scheduled",
                                               "serviceExceptionJson": json.dumps({"errorCode": "X", "errorDescription": "credenziali non valide"})},
                                              {"requestId": "r1", "status": "Completed", "startTime": iso(now - 90000), "endTime": iso(now - 89000), "refreshType": "Scheduled"}]})
        if p.endswith("/datasources"):
            return self._send(200, {"value": [{"datasourceType": "Sql", "connectionDetails": {"server": "s", "database": "Amilon_DW"}}]})
        if p.endswith("/refreshSchedule"):
            return self._send(200, {"enabled": True, "days": ["Monday"], "times": ["05:00"]})
        if p.endswith("/gateways"):
            return self._send(403, {"error": {"message": "solo admin"}})
        return self._send(404, {"error": {"message": "no " + p}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        HITS["post"].append(body)
        if body.get("notifyOption") == "MailOnFailure":
            return self._send(400, {"error": {"message": "notify non ammesso"}})
        return self._send(202, {}, {"Location": "http://x/groups/w1/datasets/d1/refreshes/req-77"})


@pytest.fixture
def fake_pbi(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    from query_optimizer.pbi import client
    monkeypatch.setattr(client, "PBI_BASE", f"http://127.0.0.1:{srv.server_port}/v1.0/myorg")
    HITS.update(refreshes_get=0, post=[])
    yield srv
    srv.shutdown()


class FakeAuth:
    def __init__(self, ok=True):
        self.ok, self.flow, self.flow_error = ok, None, None

    def get_token_silent(self):
        return "tok" if self.ok else None

    def account(self):
        return "a@b" if self.ok else None


def _app(tmp_path, ok=True):
    from fastapi.testclient import TestClient
    from query_optimizer.app import create_app
    from query_optimizer.pbi.client import PowerBIClient
    cfg = Config(demo=False, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", pbi_enabled=True, pbi_client_id="cid", pbi_auth_mode="delegated")
    app = create_app(cfg, start_collector=False)
    eng = app.state.pbi
    fa = FakeAuth(ok)
    eng._auth_cache.update(key=("del", cfg.pbi_tenant_id, "cid"), auth=fa, client=PowerBIClient.from_delegated_auth(fa, parallel=2))
    return TestClient(app), eng


def test_delegated_auth_has_client_method(tmp_path):
    """Il client chiama auth.get_token_silent(): DelegatedAuth deve averlo (era il bug di «Prova connessione»)."""
    from query_optimizer.pbi.auth import DelegatedAuth
    assert hasattr(DelegatedAuth, "get_token_silent")
    a = DelegatedAuth("cid", "", tmp_path / "c.json")
    assert a.get_token_silent() is None            # nessun account: niente errore, solo None


def test_auth_test_and_poll_real_path(fake_pbi, tmp_path):
    c, eng = _app(tmp_path)
    r = c.post("/api/pbi/auth/test").json()
    assert r == {"ok": True, "workspaces": 1}
    t = c.post("/api/pbi/browse").json()["task"]
    for _ in range(400):
        s = c.get(f"/api/pbi/task/{t}").json()
        if s["status"] != "running":
            break
        time.sleep(0.05)
    assert s["status"] == "done" and s["result"]["datasets"] == 1, s
    assert c.post("/api/pbi/datasets/monitor", json={"ids": ["d1"], "on": True}).json()["changed"] == 1
    got = []
    eng.raise_fn = lambda a, now: got.append(a)
    st = eng.poll()
    assert st["service"] == {"datasets": 1, "errors": 0}, st
    ov = c.get("/api/pbi/overview").json()
    assert ov["auth"]["ok"] and ov["datasets"][0]["status"] == "Failed" and "credenziali" in ov["datasets"][0]["error"]
    assert [a["kind"] for a in got] == ["pbi_refresh_failed"]
    assert ov["gateways"]["items"] == []                      # 403 sul gateway: nessun errore, lista vuota
    d = c.get("/api/pbi/dataset/d1").json()
    assert d["schedule"]["times"] == ["05:00"]


def test_trigger_refresh_retries_without_mail_and_reads_request_id(fake_pbi, tmp_path):
    c, eng = _app(tmp_path)
    eng.store.upsert_dataset({"id": "d1", "name": "X"}, "w1", "Vendite", monitored=True)
    r = c.post("/api/pbi/dataset/d1/refresh").json()
    assert r["request_id"] == "req-77"
    assert [b.get("notifyOption") for b in HITS["post"]] == ["MailOnFailure", "NoNotification"]


def test_not_logged_in_gives_clear_message(fake_pbi, tmp_path):
    c, eng = _app(tmp_path, ok=False)
    eng._auth_cache.clear()        # make_client ricrea DelegatedAuth vero, senza account
    r = c.post("/api/pbi/auth/test").json()
    assert r["ok"] is False and "Accedi" in r["error"]


def test_http_errors_are_explained(fake_pbi, tmp_path, monkeypatch):
    from query_optimizer.pbi.client import PowerBIClient
    cl = PowerBIClient(lambda: "sbagliato", parallel=1)
    with pytest.raises(Exception) as e:
        cl.list_workspaces()
    assert "401" in str(e.value) and "rifai l'accesso" in str(e.value)


def test_settings_save_makes_login_possible(tmp_path):
    """Il Client ID salvato dalle impostazioni vale subito, senza riavvio."""
    from fastapi.testclient import TestClient
    from query_optimizer.app import create_app
    cfg = Config(demo=False, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", pbi_enabled=True)
    app = create_app(cfg, start_collector=False)
    c = TestClient(app)
    assert c.get("/api/pbi/status").json()["auth"]["ok"] is False
    assert "Client ID" in c.get("/api/pbi/status").json()["auth"]["why"]
    c.put("/api/settings", json={"pbi_client_id": "52434d00-314e-4852-9088-000000000000"})
    assert app.state.pbi.cfg.pbi_client_id.startswith("52434d00")
    assert "Accesso non ancora fatto" in c.get("/api/pbi/status").json()["auth"]["why"]


def test_wait_for_job_ignores_old_result():
    """Subito dopo sp_start_job il job può non risultare ancora «in esecuzione»: l'esito vecchio non deve contare."""
    from query_optimizer.pbi.sqlside import SqlSide
    st = {"n": 0}

    class S(SqlSide):
        def __init__(self):
            pass

        def last_runs(self, jobs):
            return {"J": {"status": "Succeeded" if st["n"] >= 4 else "Failed", "last_run": "2026-12-11 10:00:05" if st["n"] >= 4 else "2026-12-10 10:00:00"}}

        def running_jobs(self):
            st["n"] += 1
            return {"J": "x"} if st["n"] in (2, 3) else {}
    r = S().wait_for_job("J", 60, poll=0)
    assert r["status"] == "Succeeded"


def test_pipeline_waits_for_the_new_refresh(tmp_path):
    """Dopo l'avvio l'API può mostrare ancora il refresh vecchio come primo: la pipeline non deve fermarsi a quello."""
    from query_optimizer.pbi.pipeline import Pipeline
    from query_optimizer.pbi.store import PbiStore
    from query_optimizer.storage import Storage
    cfg = Config(demo=True, db_path=str(tmp_path / "p.sqlite"), pbi_refresh_timeout_sec=600)
    store = PbiStore(Storage(cfg.db_path))
    store.upsert_dataset({"id": "d1", "name": "X"}, "w1", "W")
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
    old = {"requestId": "old", "status": "Failed", "startTime": iso(time.time() - 86400), "endTime": iso(time.time() - 86000)}
    calls = {"n": 0}

    class P:
        def get_refresh_history(self, ws, ds, top=1, raise_errors=False):
            calls["n"] += 1
            if calls["n"] <= 2:                       # lettura iniziale + prima dopo l'avvio: solo il vecchio
                return [old]
            return [{"requestId": "new", "status": "Completed", "startTime": iso(time.time() - 5), "endTime": iso(time.time())}, old]

        def trigger_refresh(self, ws, ds):
            return "new"
    r = Pipeline(store, None, P(), cfg, sleep=lambda s: None).run("w1", "d1", force_refresh=True)
    assert r.pbi_refresh_status == "Completed" and calls["n"] >= 3


def test_tables_jobs_real_client_without_model_api(fake_pbi, tmp_path):
    """Scanner API e INFO.PARTITIONS non disponibili (404): niente errori, si ricade sul probe e poi su tutti i mapping."""
    c, eng = _app(tmp_path)
    eng.store.upsert_dataset({"id": "d1", "name": "X"}, "w1", "Vendite", monitored=True)
    eng.store.upsert_mapping({"database_name": "Amilon_DW", "schema_name": "dbo", "table_name": "FactSales", "job_type": "AGENT_JOB", "job_name": "J1"})

    class S:
        parallel = 2

        def last_runs(self, jobs):
            return {"J1": {"status": "Failed", "last_run": "2026-12-11 05:00:00", "run_duration_sec": 60, "outcome_msg": "boom"}}

        def running_jobs(self):
            return {}
    eng.sql = S()
    t = c.post("/api/pbi/dataset/d1/tables").json()["task"]
    for _ in range(200):
        s = c.get(f"/api/pbi/task/{t}").json()
        if s["status"] != "running":
            break
        time.sleep(0.05)
    assert s["status"] == "done", s
    rows = s["result"]["rows"]
    assert len(rows) == 1 and rows[0]["status"] == "Failed" and rows[0]["job"] == "J1"
    assert s["result"]["databases"] == ["Amilon_DW"]
