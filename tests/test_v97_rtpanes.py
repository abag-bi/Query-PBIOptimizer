"""v9.7: le tre schede sotto i grafici del Tempo reale."""
import re
import time
from pathlib import Path

from fastapi.testclient import TestClient

from query_optimizer.app import create_app
from query_optimizer.config import Config

STATIC = Path(__file__).resolve().parents[1] / "query_optimizer" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
JS = (STATIC / "rtpanes.js").read_text(encoding="utf-8")


def test_functions_live_only_in_rtpanes_and_load_first():
    # lo script di index.html chiama subito queste funzioni: devono già esistere, e una copia rimasta lì le sostituirebbe
    assert HTML.index("/static/rtpanes.js") < HTML.index("const reloadAll=")
    for fn in ("renderReqs", "renderChains", "nodeHtml", "loadSlow", "loadAnom", "loadRecurring", "loadMaint", "loadSsas", "loadByUser", "loadGantt", "sortReq", "copyPrompt", "ack"):
        assert f"window.{fn} = " in JS, fn
        assert not re.search(rf"function {fn}\(", HTML), fn


def test_every_container_exists_once():
    ids = set(re.findall(r"(?:put|show|quiet)\('(\w+)'", JS)) | set(re.findall(r"\$\('(\w+)'\)", JS))
    for i in ids:
        assert len(re.findall(rf'id="{i}"', HTML)) == 1, i


def test_no_function_lost():
    for token in ("/api/export/requests.csv", "Filtra per utente"):
        assert token in HTML, token
    for token in ("killBtn(", "sessionDetail(", "openJobAnalysis(", "eventDetail(", "analyze(", "silenceDlg(", "copyPrompt(", "rtAck(", "missing_indexes", "stale_stats", "io_files", "mem_grants",
                  "version_store_mb", "open_tx", "tempdb_mb", "log_pct", "p90_s", "eta_low", "query_store", "root_cause"):
        assert token in JS, token


def test_anomalies_have_a_readable_title(tmp_path):
    app = create_app(Config(demo=True, db_path=str(tmp_path / "t.sqlite")), start_collector=False)
    app.state.db.execute("INSERT INTO anomalies(ts,kind,severity,key,message,details) VALUES(?,?,?,?,?,?)", (time.time(), "log_space", "warning", "log:X", "Log al 91%", "{}"))
    r = TestClient(app).get("/api/anomalies").json()
    assert r[0]["title"] == "Log transazioni quasi pieno"
