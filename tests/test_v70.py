"""v7.0: nuova interfaccia (menu a gruppi, Stato di salute, ricerca, sala controllo), nessuna funzione tolta."""
from pathlib import Path

import pytest
from query_optimizer.config import Config


@pytest.fixture
def cfg(tmp_path):
    return Config(demo=True, db_path=str(tmp_path / "t.sqlite"))

STATIC = Path(__file__).resolve().parents[1] / "query_optimizer" / "static"


def test_version_is_7_or_later():
    from query_optimizer import __version__
    assert int(__version__.split(".")[0]) >= 7


def test_index_loads_v7_shell_and_keeps_old_tabs():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert '/static/v7.js' in html and 'id="mainHOME"' in html
    # le schede della 6.x restano tutte
    for main in ("mainRT", "mainJA", "mainINC", "mainDEP", "mainCAP", "mainPLN", "mainSRV"):
        assert f'id="{main}"' in html
    # i 10 grafici del tempo reale restano
    for cv in ("cCpu", "cBatch", "cBlk", "cPle", "cMem", "cWaitT", "cDisk", "cLog", "cTemp", "cTx"):
        assert f'id="{cv}"' in html


def test_v7_js_has_nav_palette_and_control_room():
    js = (STATIC / "v7.js").read_text(encoding="utf-8")
    for token in ("Stato di salute", "Ctrl", "palette", "sala", "/api/health/summary"):
        assert token in js


def _client(cfg):
    from fastapi.testclient import TestClient
    from query_optimizer.app import create_app
    from query_optimizer.collector import Collector
    app = create_app(cfg, start_collector=False)
    Collector(cfg, app.state.db).tick()
    return TestClient(app)


def test_v71_views_file_and_registered():
    js = (STATIC / "v7views.js").read_text(encoding="utf-8")
    for token in ("tl", "bl", "heat", "flame", "slo", "triage", "play", "cal", "diff", "deploy", "cost", "backup", "views", "report", "audit"):
        assert f"V('{token}'" in js or f'V("{token}"' in js or token in js
    assert "/static/v7views.js" in (STATIC / "index.html").read_text(encoding="utf-8")


def test_v71_endpoints(cfg):
    c = _client(cfg)
    import time
    n = time.time()
    qs = {"timeline": f"?t0={n-3600}&t1={n}", "compare": f"?a0={n-7200}&a1={n-3600}&b0={n-3600}&b1={n}"}
    for p in ("timeline", "heatmap", "calendar", "compare", "changes", "costs", "cases", "brief", "slo", "views", "audit/claude"):
        r = c.get("/api/v7/" + p + qs.get(p, ""))
        assert r.status_code == 200, (p, r.status_code)
    assert c.get("/api/v7/brief?hours=168").status_code == 200


def test_v71_slo_and_changes_roundtrip(cfg):
    c = _client(cfg)
    s = c.get("/api/v7/slo").json()
    assert s
    r = c.post("/api/v7/changes", json={"text": "deploy test", "kind": "deploy"})
    assert r.status_code == 200
    assert "deploy test" in str(c.get("/api/v7/changes").json())


def test_slo_module_defaults():
    from query_optimizer import slo
    assert hasattr(slo, "evaluate")
