"""v8.1: Power BI - scadenze, previsione di fine, errori raggruppati, mappa oraria, silenzi, azioni multiple, contesto SQL."""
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
    for _ in range(400):
        t = c.get(f"/api/pbi/task/{tid}").json()
        if t["status"] != "running":
            return t
        time.sleep(0.05)
    raise AssertionError("task non terminato")


def _ds(c, name):
    return next(d for d in c.get("/api/pbi/overview").json()["datasets"] if d["dataset_name"] == name)


def test_version_81():
    from query_optimizer import __version__
    assert tuple(int(x) for x in __version__.split(".")[:2]) >= (8, 1)


def test_sla_states():
    from query_optimizer.pbi.insights import deadline_ts, sla_state
    now = time.time()
    t = time.localtime(now)
    if t.tm_hour < 2 or t.tm_hour > 21:
        pytest.skip("orario troppo vicino alla mezzanotte per il test")
    m = {"deadline": time.strftime("%H:%M", time.localtime(now + 3600)), "days": "all"}
    dl = deadline_ts(m["deadline"], now)
    assert abs(dl - (now + 3600)) < 61
    assert sla_state(None, [], None, now) is None
    assert sla_state(m, [{"start_ts": now - 1800, "end_ts": now - 600, "status": "Completed"}], 10, now)["state"] == "ok"
    assert sla_state(m, [], 10, now)["state"] == "wait"
    assert sla_state(m, [], 120, now)["state"] == "risk"
    assert sla_state(m, [{"start_ts": now - 60, "end_ts": None, "status": "Unknown"}], 120, now)["state"] == "risk"
    past = {"deadline": time.strftime("%H:%M", time.localtime(now - 3600)), "days": "all"}
    assert sla_state(past, [], 10, now)["state"] == "miss"
    assert sla_state(past, [{"start_ts": now - 1200, "end_ts": now - 300, "status": "Completed"}], 10, now)["state"] == "late"


def test_meta_and_overview_sla(cfg):
    c, _ = _client(cfg)
    ov = c.get("/api/pbi/overview").json()
    assert "sla" in ov and sum(ov["sla"].values()) >= 3        # la demo ha 4 scadenze
    d = _ds(c, "Clienti B2B")
    r = c.post(f"/api/pbi/dataset/{d['dataset_id']}/meta", json={"deadline": "7:05", "days": "weekdays", "note": "per il CdA", "contact": "Mario"})
    assert r.status_code == 200 and r.json()["deadline"] == "07:05"
    assert c.post(f"/api/pbi/dataset/{d['dataset_id']}/meta", json={"deadline": "25:00"}).status_code == 400
    d = _ds(c, "Clienti B2B")
    assert d["contact"] == "Mario" and d["note"] == "per il CdA" and d["sla"]["deadline"] == "07:05"
    run = [x for x in c.get("/api/pbi/overview").json()["datasets"] if x["status"] == "Unknown"]
    assert run and all("eta_ts" in x for x in run if x["median_min"])


def test_error_groups_and_hints(cfg):
    from query_optimizer.pbi.insights import hint, signature
    assert signature("Timeout after 120 s on 'dbo.X' id 1b4e28ba-2fa1-11d2-883f-0016d3cca427", None) == signature("Timeout after 300 s on 'dbo.Y' id 00000000-2fa1-11d2-883f-0016d3cca427", None)
    assert hint("The credentials provided for the SQL source are invalid")["title"].startswith("Credenziali")
    assert hint("Il refresh è stato annullato perché ha superato il limite di 2 ore della capacità condivisa")["title"].startswith("Superato il limite")
    assert hint("Impossibile connettersi all'origine dati 'X'")["title"].startswith("Origine dati")
    assert hint("qualcosa di mai visto") is None
    c, _ = _client(cfg)
    g = c.get("/api/pbi/errors?days=30").json()
    assert g and g[0]["n"] >= g[-1]["n"] and g[0]["datasets"]


def test_heatmap(cfg):
    c, _ = _client(cfg)
    h = c.get("/api/pbi/heatmap?days=28").json()
    assert len(h["starts"]) == 7 and len(h["starts"][0]) == 24 and h["n"] > 0
    assert len(h["quiet_hours"]) == 4 and len(h["peak_hours"]) == 3


def test_mute_and_alert_dedup(cfg):
    c, app = _client(cfg)
    eng = app.state.pbi
    d = _ds(c, "Spiiky Users")
    assert c.post("/api/pbi/mute", json={"ids": [d["dataset_id"]], "hours": 4}).json()["muted"] == 1
    assert _ds(c, "Spiiky Users")["muted_until"] > time.time()
    assert app.state.db.is_silenced("pbi_refresh_failed", "x", {"dataset_id": d["dataset_id"]})
    c.post("/api/pbi/mute", json={"ids": [d["dataset_id"]], "hours": 0})
    assert "muted_until" not in _ds(c, "Spiiky Users")
    assert eng._once("k1") and not eng._once("k1")


def test_long_refresh_alert_once(cfg):
    c, app = _client(cfg)
    eng = app.state.pbi
    got = []
    eng.raise_fn = lambda a, now: got.append(a)
    eng._check_long(time.time())
    n = len([a for a in got if a["kind"] == "pbi_refresh_long"])
    eng._check_long(time.time())
    assert len([a for a in got if a["kind"] == "pbi_refresh_long"]) == n      # nessun avviso ripetuto


def test_bulk_refresh_and_csv(cfg):
    c, _ = _client(cfg)
    ids = [d["dataset_id"] for d in c.get("/api/pbi/overview").json()["datasets"][:3]]
    t = _wait(c, c.post("/api/pbi/bulk", json={"action": "refresh", "ids": ids}).json()["task"])
    assert t["status"] == "done" and t["result"]["ok"] == 3
    assert c.post("/api/pbi/bulk", json={"action": "boh", "ids": ids}).status_code == 400
    csv = c.get("/api/pbi/datasets.csv").text
    assert csv.startswith("﻿workspace;dataset;stato") and "Vendite Giornaliere" in csv


def test_context_and_impact(cfg):
    c, _ = _client(cfg)
    d = _ds(c, "Spiiky Users")
    _wait(c, c.post(f"/api/pbi/dataset/{d['dataset_id']}/tables").json()["task"])
    imp = c.get("/api/pbi/impact?job=Align_Spiiky_Users").json()
    assert any(x["dataset_id"] == d["dataset_id"] for x in imp)
    ctx = c.get(f"/api/pbi/dataset/{d['dataset_id']}/context").json()
    assert {"blocks", "jobs_failed", "incidents", "refresh", "tables_bad"} <= set(ctx)
    assert c.get("/api/pbi/dataset/nope/context").status_code == 404


def test_brief_has_powerbi(cfg):
    c, _ = _client(cfg)
    b = c.get("/api/v7/brief?hours=48").json()
    assert b["pbi"] and b["pbi"]["line"].startswith("Power BI")
    assert any(x.startswith("Power BI") for x in b["bullets"])


def test_viewer_cannot_bulk(cfg):
    from query_optimizer.users import required_role
    assert required_role("POST", "/api/pbi/bulk") == "operator"
    assert required_role("POST", "/api/pbi/mute") == "operator"


def test_mcp_errors_tool():
    from query_optimizer import mcp_server
    assert hasattr(mcp_server, "get_powerbi_errors")


def test_page_has_no_native_dialogs():
    js = (STATIC / "pbi.js").read_text(encoding="utf-8")
    for bad in ("confirm(", "prompt(", "alert("):
        assert bad not in js.replace("PBI.confirm(", "").replace("ask.confirm(", ""), bad
    for v in ("R.err", "R.plan", "lineage", "bulkBar", "Ctrl+K"):
        assert v in js, v
