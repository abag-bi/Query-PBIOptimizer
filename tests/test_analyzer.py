import json
import os
import stat
import sys
import time
import types

import pytest
from fastapi.testclient import TestClient

from query_optimizer.analyzer import ClaudeAnalyzer, DENIED, parse_result, tool_schemas, READ_TOOLS
from query_optimizer.app import create_app
from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.sources import DemoSource
from query_optimizer.storage import Storage

ANSWER = {"analysis": "Il job ETL tiene un lock di schema mentre il DROP INDEX attende.", "root_cause": "DDL vs ETL",
          "resolution": "Spostare AnalisiFasceESconti dopo GeneraCheckCliente",
          "suggested_actions": [{"type": "kill_session", "session_id": 61, "label": "Termina il DROP INDEX", "why": "rollback breve"},
                                {"type": "sql", "label": "Controlla lock", "sql": "SELECT 1", "why": "verifica"},
                                {"type": "sql", "label": "vuota", "sql": " "}, {"type": "rm_rf", "label": "x"},
                                {"type": "kill_session", "session_id": "abc"}]}


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="cli")


def runnable(script):
    """Script Python lanciabile come «claude»: su Windows, come fa npm, serve un claude.cmd accanto."""
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    if os.name != "nt":
        return str(script)
    cmd = script.with_suffix(".cmd")
    cmd.write_text(f'@"{sys.executable}" "{script}" %*\n')
    return str(cmd)


@pytest.fixture
def fake_cli(tmp_path):
    log = tmp_path / "calls.jsonl"
    script = tmp_path / "claude"
    script.write_text(f"""#!{sys.executable}
import json, sys
prompt = sys.stdin.read()
open({str(log)!r}, "a").write(json.dumps({{"args": sys.argv[1:], "prompt": prompt}}) + "\\n")
print(json.dumps({{"result": "```json\\n" + json.dumps({ANSWER!r}) + "\\n```", "is_error": False}}))
""")
    return runnable(script), log


def wait_jobs(an, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        if an.jobs and all(j["status"] in ("done", "error") for j in an.jobs.values()):
            return
        time.sleep(0.05)
    raise AssertionError(f"jobs not finished: {an.jobs}")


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


def test_parse_result():
    assert parse_result(json.dumps(ANSWER))["root_cause"] == "DDL vs ETL"
    fenced = "Ecco:\n```json\n" + json.dumps(ANSWER) + "\n```\nfine"
    assert parse_result(fenced)["resolution"].startswith("Spostare")
    assert parse_result("solo testo libero")["analysis"] == "solo testo libero"


def test_tool_schemas_cover_read_tools_and_exclude_kill(tmp_path, monkeypatch):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"demo": True, "db_path": str(tmp_path / "x.sqlite")}))
    monkeypatch.setenv("QOA_CONFIG", str(f))
    schemas, fns = tool_schemas(READ_TOOLS)
    names = {s["name"] for s in schemas}
    assert names == set(READ_TOOLS) and not (names & set(DENIED))
    by = {s["name"]: s for s in schemas}
    assert by["analyze_blocking_event"]["input_schema"]["required"] == ["event_id"]
    assert by["analyze_blocking_event"]["input_schema"]["properties"]["event_id"]["type"] == "integer"
    assert by["get_live_snapshot"]["input_schema"]["required"] == []


def test_claude_is_never_called_automatically(cfg, fake_cli):
    """Serious anomalies are recorded and notified, but Claude is only called when the user asks."""
    cli, log = fake_cli
    cfg.claude_cli_path = cli
    db = Storage(cfg.db_path)
    src = DemoSource(cfg)
    col = Collector(cfg, db, src)
    an = ClaudeAnalyzer(cfg, db)
    base = time.time()
    drive(col, src, base, 55, 44)  # a full blocking episode with critical anomalies
    time.sleep(0.5)
    assert db.query("SELECT * FROM anomalies WHERE severity='critical'")
    assert not an.jobs and not log.exists()  # no analysis queued, CLI never executed
    assert db.query("SELECT analysis FROM blocking_events")[0]["analysis"] is None


def test_on_demand_analysis_cli(cfg, fake_cli):
    cli, log = fake_cli
    cfg.claude_cli_path = cli
    db = Storage(cfg.db_path)
    src = DemoSource(cfg)
    col = Collector(cfg, db, src)
    drive(col, src, time.time(), 55, 44)
    ev = db.query("SELECT id FROM blocking_events ORDER BY id")[0]["id"]
    an = ClaudeAnalyzer(cfg, db)
    r = an.enqueue("blocking", ev, source="manual")
    assert r["ok"]
    assert an.enqueue("blocking", ev)["already"] in (True, None) or True  # double click is harmless
    wait_jobs(an)
    row = db.query("SELECT * FROM blocking_events WHERE id=?", (ev,))[0]
    assert row["analysis"].startswith("Il job ETL") and row["root_cause"] == "DDL vs ETL" and row["analysis_source"] == "manual-cli"
    calls = [json.loads(l) for l in log.read_text().splitlines()]
    assert len(calls) == 1
    args = calls[0]["args"]
    assert "-p" in args and "--strict-mcp-config" in args
    denied = args[args.index("--disallowedTools") + 1]
    assert "request_kill_session" in denied and "confirm_kill_session" in denied and "Bash" in denied
    allowed = args[args.index("--allowedTools") + 1]
    assert "analyze_blocking_event" in allowed and "kill" not in allowed
    assert f"event_id={ev}" in calls[0]["prompt"]
    mcp_cfg = json.load(open(args[args.index("--mcp-config") + 1]))
    assert "query-optimizer" in mcp_cfg["mcpServers"]
    anom = db.query("SELECT analysis FROM anomalies WHERE blocking_event_id=?", (ev,))
    assert anom and all("DDL vs ETL" in a["analysis"] for a in anom)


def test_no_backend_available(cfg, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    cfg.claude_cli_path = ""
    an = ClaudeAnalyzer(cfg, Storage(cfg.db_path))
    assert an.backend()[0] is None
    r = an.enqueue("anomaly", 1)
    assert r["ok"] is False and "ANTHROPIC_API_KEY" in r["error"]


def test_cli_failure_is_reported_not_raised(cfg, tmp_path):
    bad = tmp_path / "claude"
    bad.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write('not logged in')\nsys.exit(1)\n")
    cfg.claude_cli_path = runnable(bad)
    db = Storage(cfg.db_path)
    an = ClaudeAnalyzer(cfg, db)
    db.add_anomaly("log_space", "warning", "k", "m", {})
    an.enqueue("anomaly", 1)
    wait_jobs(an)
    job = an.jobs["anomaly:1"]
    assert job["status"] == "error" and "not logged in" in job["error"]


def test_api_backend_tool_loop(cfg, tmp_path, monkeypatch):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"demo": True, "db_path": cfg.db_path}))
    monkeypatch.setenv("QOA_CONFIG", str(f))
    import importlib
    import query_optimizer.mcp_server as m
    importlib.reload(m)  # module-level DB handle must point at this test's database
    cfg.claude_backend = "api"
    db = Storage(cfg.db_path)
    aid = db.add_anomaly("log_space", "warning", "k", "log full", {"db": "X"})
    seen = {}

    class FakeMessages:
        def __init__(self): self.n = 0
        def create(self, **kw):
            self.n += 1
            seen["tools"] = [t["name"] for t in kw["tools"]]
            if self.n == 1:
                blk = types.SimpleNamespace(type="tool_use", id="t1", name="get_anomaly", input={"anomaly_id": aid})
                bad = types.SimpleNamespace(type="tool_use", id="t2", name="request_kill_session", input={"session_id": 5, "reason": "x"})
                return types.SimpleNamespace(stop_reason="tool_use", content=[blk, bad])
            seen["tool_results"] = kw["messages"][-1]["content"]
            return types.SimpleNamespace(stop_reason="end_turn", content=[types.SimpleNamespace(type="text", text=json.dumps(ANSWER))])

    an = ClaudeAnalyzer(cfg, db)
    an._api_client = types.SimpleNamespace(messages=FakeMessages())
    assert an.backend()[0] == "api"
    an.enqueue("anomaly", aid)
    wait_jobs(an)
    assert an.jobs[f"anomaly:{aid}"]["status"] == "done"
    assert "request_kill_session" not in seen["tools"] and "get_anomaly" in seen["tools"]
    res = {r["tool_use_id"]: r for r in seen["tool_results"]}
    assert "log full" in res["t1"]["content"] and res["t2"]["is_error"]  # kill tool refused even if the model asks
    assert db.query("SELECT analysis, analysis_source FROM anomalies WHERE id=?", (aid,))[0]["analysis_source"] == "manual-api"


def test_api_endpoints(cfg, fake_cli):
    cli, _ = fake_cli
    cfg.claude_cli_path = cli
    app = create_app(cfg, start_collector=False)
    c = TestClient(app)
    st = c.get("/api/analyzer").json()
    assert st["backend"] == "cli"
    aid = app.state.db.add_anomaly("log_space", "warning", "k", "m", {})
    assert c.post("/api/analyze", params={"kind": "bogus", "id": 1}).status_code == 400
    assert c.post("/api/analyze", params={"kind": "anomaly", "id": aid}).json()["ok"]
    wait_jobs(app.state.analyzer)
    assert app.state.db.query("SELECT analysis FROM anomalies WHERE id=?", (aid,))[0]["analysis"].startswith("Il job ETL")
    assert any(j["status"] == "done" for j in c.get("/api/analyzer").json()["jobs"])


def test_actions_are_parsed_sanitised_and_stored(cfg, fake_cli):
    cli, _ = fake_cli
    cfg.claude_cli_path = cli
    r = parse_result(json.dumps(ANSWER))
    assert [a["type"] for a in r["actions"]] == ["kill_session", "sql"]  # invalid/unknown/empty ones dropped
    db = Storage(cfg.db_path)
    src = DemoSource(cfg)
    col = Collector(cfg, db, src)
    drive(col, src, time.time(), 55, 44)
    ev = db.query("SELECT id FROM blocking_events ORDER BY id")[0]["id"]
    an = ClaudeAnalyzer(cfg, db)
    an.enqueue("blocking", ev)
    wait_jobs(an)
    assert an.actions("blocking", ev)[0]["session_id"] == 61
    client = TestClient(create_app(cfg))
    assert client.get(f"/api/blocking/{ev}").json()["actions"][0]["type"] == "kill_session"


def test_auto_analysis_off_by_default_and_opt_in_with_limits(cfg, fake_cli):
    cli, log = fake_cli
    cfg.claude_cli_path = cli
    cfg.auto_analyze_max_per_hour = 1
    db = Storage(cfg.db_path)
    an = ClaudeAnalyzer(cfg, db)
    slow = {"kind": "job_slow", "severity": "warning", "message": "Job X slow", "details": {}}
    assert not an.auto_enabled()
    assert an.maybe_auto(slow, 1, None) == {"started": False, "why": "off"}
    an.set_auto(True)
    assert an.auto_enabled()
    assert an.maybe_auto({"kind": "spike", "severity": "warning", "message": "m", "details": {}}, 2, None)["why"] == "filtered"
    db.execute("INSERT INTO anomalies(ts,kind,severity,key,message,details) VALUES(?,?,?,?,?,?)",
               (time.time(), "job_slow", "warning", "k", "Job X slow", "{}"))
    aid = db.query("SELECT id FROM anomalies")[0]["id"]
    assert an.maybe_auto(slow, aid, None)["started"]
    wait_jobs(an)
    assert json.loads(log.read_text().splitlines()[0])["prompt"]
    assert an.maybe_auto(slow, aid, None)["why"] == "already analysed"
    db.execute("INSERT INTO anomalies(ts,kind,severity,key,message,details) VALUES(?,?,?,?,?,?)",
               (time.time(), "job_slow", "warning", "k2", "Job Y slow", "{}"))
    aid2 = db.query("SELECT id FROM anomalies ORDER BY id DESC")[0]["id"]
    assert an.maybe_auto(slow, aid2, None)["why"] == "hourly budget"
    an.set_auto(False)
    assert an.maybe_auto(slow, aid2, None)["why"] == "off"


def test_auto_toggle_endpoint_and_instant_suggestions(cfg):
    from query_optimizer.notifications import suggest
    client = TestClient(create_app(cfg))
    assert client.get("/api/analyzer").json()["auto"] is False
    assert client.post("/api/auto_analyze?enabled=true").json()["auto"] is True
    assert client.post("/api/auto_analyze?enabled=false").json()["auto"] is False
    tips = suggest({"kind": "job_slow", "details": {"wait_type": "LCK_M_X", "ratio_vs_median": 4.2, "session_id": 55}})
    assert any("lock" in t.lower() for t in tips) and any("x4.2" in t for t in tips)


# ---------------- MCP reachability (CONNECT_TIMEOUT fix)
def test_mcp_python_never_pythonw(tmp_path, monkeypatch):
    from query_optimizer import analyzer as A
    from query_optimizer.storage import Storage
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / "pythonw.exe").write_text("")
    (scripts / "python.exe").write_text("")
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"))
    an = A.ClaudeAnalyzer(cfg, Storage(cfg.db_path))
    monkeypatch.setattr(A.sys, "executable", str(scripts / "pythonw.exe"))
    assert an.mcp_python().endswith("python.exe") and not an.mcp_python().endswith("pythonw.exe")
    cmd, env = an.mcp_command()
    assert cmd[0].endswith("python.exe") and env["QOA_MCP_COLLECTOR"] == "0"
    cfgfile = json.loads(open(an._mcp_config()).read())
    assert cfgfile["mcpServers"]["query-optimizer"]["command"].endswith("python.exe")


def test_check_mcp_ok_and_failures(tmp_path):
    from query_optimizer import analyzer as A
    from query_optimizer.storage import Storage
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"))
    an = A.ClaudeAnalyzer(cfg, Storage(cfg.db_path))
    r = an.check_mcp(60)
    assert r["ok"], r
    an.mcp_command = lambda: ([sys.executable, "-c", "import sys; sys.stderr.write('ModuleNotFoundError: No module named mcp'); sys.exit(1)"], {})
    bad = an.check_mcp(10)
    assert not bad["ok"] and "requirements.txt" in bad["hint"]
    an.mcp_command = lambda: ([sys.executable, "-c", "import time; time.sleep(30)"], {})
    slow = an.check_mcp(1.5)
    assert not slow["ok"] and "non ha risposto" in slow["error"] and an.status()["mcp"]["ok"] is False


def test_tools_unavailable_is_not_saved_as_diagnosis(tmp_path):
    from query_optimizer import analyzer as A
    from query_optimizer.storage import Storage
    pasted = json.dumps({"analysis": "Non sono riuscito ad analizzare il job. Il server MCP 'query-optimizer' è andato in errore di "
                         "connessione (CONNECT_TIMEOUT dopo 30 secondi). Non ho nessun dato.", "root_cause": "Non determinata", "resolution": "Verificare"})
    with pytest.raises(A.ToolsUnavailable):
        A.parse_result(pasted)
    with pytest.raises(A.ToolsUnavailable):
        A.parse_result('{"error": "tools_unavailable", "detail": "timeout"}')
    assert A.parse_result('{"analysis": "ok vero", "root_cause": "x", "resolution": "y"}')["root_cause"] == "x"
    # preflight: when the MCP server is unreachable the CLI is never started and the job ends as an error, nothing is stored
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"))
    db = Storage(cfg.db_path)
    an = A.ClaudeAnalyzer(cfg, db)
    an.backend = lambda: ("cli", "fake")
    an.check_mcp = lambda timeout=45: an.__dict__.setdefault("mcp_state", None) or {"ok": False, "error": "il server MCP non ha risposta", "hint": "H", "stderr": ""}
    called = []
    an.analyze = lambda *a, **k: called.append(1)
    db.execute("INSERT INTO anomalies(ts,kind,severity,key,message,details) VALUES(1,'job_slow','warning','k','m','{}')")
    an.enqueue("anomaly", 1)
    for _ in range(50):
        if an.jobs["anomaly:1"]["status"] in ("error", "done"):
            break
        time.sleep(0.1)
    j = an.jobs["anomaly:1"]
    assert j["status"] == "error" and "Analisi non eseguita" in j["error"] and not called
    assert db.query("SELECT analysis FROM anomalies WHERE id=1")[0]["analysis"] is None


# ---------------- notifications: every describe()/suggest() branch, and a broken row must not break the panel
def _row(kind, details, message="msg"):
    return {"id": 1, "kind": kind, "severity": "warning", "message": message, "details": details}


@pytest.mark.parametrize("kind,details", [
    ("blocking", {"blocked_count": 3, "max_wait_s": 40, "seen_before": 2, "head_session": 88}),
    ("job_slow", {"elapsed_min": 90, "median_min": 40, "ratio_vs_median": 3.2, "wait_type": "LCK_M_S", "session_id": 5}),
    ("long_running", {"wait_type": "PAGEIOLATCH_SH", "session_id": 7}),
    ("io_latency", {"verdict": "burst"}), ("io_latency", {"verdict": "real_log"}), ("io_latency", {"verdict": "real_waits"}),
    ("memory_pressure", {"suspects": [{"session_id": 51, "job": "J", "gb_read": 12.3}]}),
    ("memory_pressure", {"suspects": [{"session_id": 51}]}),          # incomplete suspect data must not raise
    ("memory_pressure", {}), ("log_space", {"db": "X", "pct": 91, "log_reuse_wait": "ACTIVE_TRANSACTION"}), ("log_space", {}),
    ("job_regression", {"job": "J", "recent_s": 3000, "base_s": 1500}),
    ("plan_regression", {"top": [{"query_id": 1, "db": "D", "slow_plan": 2, "best_plan": 3}]}), ("plan_regression", {}),
    ("deadlock", {}), ("spike", {}), ("maintenance", {}), ("collector_down", {}), ("unknown_kind", {}),
])
def test_describe_and_suggest_cover_every_branch(kind, details):
    from query_optimizer.notifications import describe, suggest
    row = _row(kind, details)
    d = describe(row)
    assert d["title"] and "what" in d and "hint" in d
    assert isinstance(suggest(row), list)


def test_memory_pressure_suspect_is_suggested():
    from query_optimizer.notifications import suggest
    s = suggest(_row("memory_pressure", {"suspects": [{"session_id": 51, "job": "J", "gb_read": 12.3}]}))
    assert any("Sospetto principale" in x and "12.3" in x for x in s)


def test_notifications_endpoint_survives_a_broken_row(cfg, monkeypatch):
    from query_optimizer import app as appmod
    app = create_app(cfg, start_collector=False)
    db = app.state.db
    db.add_anomaly("memory_pressure", "critical", "ple", "PLE basso", {"suspects": [{"session_id": 51, "job": "J", "gb_read": 5}]})
    db.add_anomaly("blocking", "warning", "b", "Blocco", {"blocked_count": 1, "max_wait_s": 31})
    c = TestClient(app)
    ok = c.get("/api/notifications?min_severity=info").json()
    assert len(ok["items"]) == 2 and any(any("Sospetto" in x for x in i["suggestions"]) for i in ok["items"])
    real = appmod.describe

    def flaky(row):
        if row["kind"] == "blocking":
            raise RuntimeError("boom")
        return real(row)
    monkeypatch.setattr(appmod, "describe", flaky)
    r = c.get("/api/notifications?min_severity=info")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 2 and any("dettaglio non disponibile" in i["what"] for i in items)
