"""v9.2: Tempo reale ridisegnato, menu a 12 voci con pagine accorpate, job in arrivo."""
import re
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "query_optimizer" / "static"


def test_realtime_keeps_all_ten_charts_and_sections():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    rt = html[html.index('<main id="mainRT">'):html.index('<main id="mainINC"')]
    for cv in ("cCpu", "cBatch", "cBlk", "cPle", "cMem", "cWaitT", "cDisk", "cLog", "cTemp", "cTx", "cWaits"):
        assert f'id="{cv}"' in rt, cv
    # tutte le sezioni della 9.1 sono ancora nel Tempo reale (ora divise in tre schede)
    for sec in ("chains", "etaBox", "anoms", "reqs", "gantt", "byuser", "jobs", "fails", "res", "topq", "io", "dl", "recur", "maint", "ssas", "hist"):
        assert f'id="{sec}"' in rt, sec
    assert 'id="range"' in rt and 'id="rtCharts"' in rt and 'id="rtTabs"' in rt
    assert "/static/v92.js" in html and "/static/v92.css" in html
    # il periodo non è più nell'intestazione
    header = html[html.index("<header>"):html.index("</header>")]
    assert 'id="range"' not in header and "Intervallo" not in header


def test_v92_js_has_the_chart_options():
    js = (STATIC / "v92.js").read_text(encoding="utf-8")
    for token in ("rtOpt", "rtMenu", "Esporta CSV", "Fissa in alto", "Nascondi", "Salva come vista", "draggable", "rtApplyPacked", "CMPMODE"):
        assert token in js, token


def test_menu_has_twelve_entries_and_loses_no_page():
    js = (STATIC / "v7.js").read_text(encoding="utf-8")
    groups = js[js.index("const GROUPS = ["):js.index("const HUBS")]
    entries = re.findall(r"\['(\w+)', '([^']+)', '\w+'\]", groups)
    assert len(entries) == 12
    hubs = js[js.index("const HUBS"):js.index("const EXTRA")]
    reachable = {e[0] for e in entries} | set(re.findall(r"\['(\w+)', '[^']+'\]", hubs))
    extra = js[js.index("const EXTRA"):js.index("const HUB_OF")]
    reachable |= set(re.findall(r"\['(\w+)', '[^']+'\]", extra))
    for page in ("home", "brief", "slo", "rt", "tl", "ja", "cal", "heat", "diff", "deploy", "cost", "pln", "cap", "dep",
                 "bl", "inc", "triage", "play", "backup", "srv", "views", "report", "audit"):
        assert page in reachable, page


def test_upcoming_estimates_from_schedule():
    from query_optimizer import upcoming
    sch = {"freq_type": 4, "start": "07:00", "end": "19:00", "subday_type": 8, "subday_interval": 1}
    t0 = datetime(2026, 12, 18, 10, 20).timestamp()
    occ = upcoming._occurrences(sch, t0, t0 + 3 * 3600)
    assert [datetime.fromtimestamp(t).strftime("%H:%M") for t in occ] == ["11:00", "12:00", "13:00"]
    daily = {"freq_type": 4, "start": "02:00", "subday_type": 1}
    assert [datetime.fromtimestamp(t).strftime("%d %H:%M") for t in upcoming._occurrences(daily, t0, t0 + 20 * 3600)] == ["19 02:00"]
    assert upcoming._occurrences({"freq_type": 64, "start": "02:00"}, t0, t0 + 86400) == []


def test_upcoming_api(tmp_path):
    from fastapi.testclient import TestClient
    from query_optimizer.app import create_app
    from query_optimizer.collector import Collector
    from query_optimizer.config import Config
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"))
    app = create_app(cfg, start_collector=False)
    Collector(cfg, app.state.db).tick()
    from query_optimizer import job_history
    now = time.time()
    app.state.db.set_kv("job_defs", {"ts": now, "jobs": {
        "JobA": {"schedules": [{"enabled": True, "next_run": now + 1800, "text": "ogni giorno"}]},
        "JobB": {"schedules": [{"enabled": True, "next_run": None, "freq_type": 4, "start": "00:00", "end": "23:59", "subday_type": 4, "subday_interval": 10, "text": "ogni 10 min"}]},
        "JobC": {"schedules": [{"enabled": False, "next_run": now + 600}]},
        "JobD": {"schedules": [{"enabled": True, "next_run": now + 30 * 3600}]}}})
    assert job_history.definitions(app.state.db)
    r = TestClient(app).get("/api/upcoming?hours=6").json()
    names = [x["job"] for x in r]
    assert names[0] == "JobB" and "JobA" in names and "JobC" not in names and "JobD" not in names
    assert r[0]["estimated"] is True and [x for x in r if x["job"] == "JobA"][0]["estimated"] is False
