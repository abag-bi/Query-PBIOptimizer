"""v9.6: sezione Power BI rifatta e QOA.exe senza console."""
from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

import qoa_exe
from query_optimizer import frozen
from query_optimizer.config import Config
from query_optimizer.pbi.engine import PbiEngine
from query_optimizer.storage import Storage

JS = Path("query_optimizer/static/pbi.js").read_text(encoding="utf-8")


@pytest.fixture
def eng(tmp_path):
    cfg = Config()
    cfg.db_path = str(tmp_path / "q.sqlite")
    e = PbiEngine(cfg, Storage(cfg.db_path))
    e.store.upsert_dataset({"id": "d1", "name": "Vendite"}, "w1", "Finance")
    e.store.set_monitored(["d1"], True)
    return e


def add(eng, *rows):
    for i, (st, en, status, err) in enumerate(rows):
        eng.db.execute("INSERT INTO pbi_refreshes(dataset_id, request_id, start_ts, end_ts, status, error_message) VALUES(?,?,?,?,?,?)",
                       ("d1", f"r{i}", st, en, status, err))


def test_overview_cause_last_ok_outcomes(eng):
    now = time.time()
    add(eng, (now - 9000, None, "Unknown", None), (now - 7000, now - 6400, "Completed", None),
        (now - 3000, now - 2900, "Failed", "impossibile connettersi al gateway: timeout"))
    r = eng.overview(24)[1]["datasets"][0]
    assert r["last_ok"] == pytest.approx(now - 6400)
    assert r["outcomes"] == ["", "Completed", "Failed"]          # un «in corso» superato non è più in corso
    assert r["cause"]["title"] and r["cause"]["todo"]


def test_menu_covers_every_view():
    views = set(re.findall(r"^  R\.(\w+) = ", JS, re.M))
    menu = JS[JS.index("const VIEWS"):JS.index("const ICO")]
    assert views == {v for v in views if f"['{v}'," in menu} and {"home", "ds", "tl", "err", "plan", "rs", "ssas", "map", "disc", "log", "set"} <= views


def test_entry_never_raises(monkeypatch, capsys):
    monkeypatch.setattr(frozen, "setup_io", lambda interactive=False: False)
    monkeypatch.setattr(qoa_exe, "_tray_log", lambda *a: None)

    def boom(argv):
        raise RuntimeError("rotto")
    monkeypatch.setattr(qoa_exe, "main", boom)
    assert qoa_exe.entry(["doctor"]) == 1 and "rotto" in capsys.readouterr().err

    def stop(argv):
        raise SystemExit("numero non valido")
    monkeypatch.setattr(qoa_exe, "main", stop)
    assert qoa_exe.entry(["set", "x=y"]) == 1 and "numero non valido" in capsys.readouterr().err


def test_no_detached_process():
    for f in ("qoa_exe.py", "query_optimizer/selfupdate.py"):
        assert "0x00000008" not in Path(f).read_text(encoding="utf-8"), f"{f}: DETACHED_PROCESS riapre una console"


def test_report_server_dataset_opens(tmp_path):
    """Gli id di Report Server contengono «/»: la scheda rispondeva «Not Found»."""
    from urllib.parse import quote

    from fastapi.testclient import TestClient

    from query_optimizer.app import create_app
    cfg = Config()
    cfg.db_path, cfg.demo = str(tmp_path / "a.sqlite"), True
    with TestClient(create_app(cfg)) as c:
        rows = c.get("/api/pbi/overview").json()["datasets"]
        did = next(d["dataset_id"] for d in rows if d["source"] == "rs")
        base = "/api/pbi/dataset/" + quote(did, safe="")
        assert c.get(base).json()["dataset"]["dataset_id"] == did
        assert "dataset" not in c.get(base + "/context").json()
        assert c.post(base + "/meta", json={"deadline": "08:00", "days": "all"}).status_code == 200
        assert c.get(base).json()["meta"]["deadline"] == "08:00"


STATIC = Path("query_optimizer/static")


def test_windows_share_one_model():
    """Le finestre della dashboard SQL passano tutte da modal(): niente più contenuto scritto a mano dentro #dlg."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "v96.css" in html and html.index("/static/v96.js") < html.index("/static/jobs.js")
    for f in STATIC.glob("*.js"):
        if f.name in ("v96.js", "pbi.js", "chart.umd.js"):
            continue
        assert "$('dlgBody').innerHTML" not in f.read_text(encoding="utf-8"), f.name
    assert "$('dlgBody').innerHTML" not in html and "✕ Chiudi" not in html
    js = (STATIC / "v96.js").read_text(encoding="utf-8")
    for fn in ("sessionDetail", "killStart", "killConfirm", "eventDetail", "periodDlg", "noteDlg", "silenceDlg", "healthDlg"):
        assert f"window.{fn} = " in js, fn


def test_demo_session_shape():
    from query_optimizer.live import demo_session
    snap = {"requests": [{"session_id": 191, "db": "X", "obj": "P", "blocking_session_id": 88, "wait_type": "LCK_M_SCH_M"}]}
    d = demo_session(snap, 191)
    assert d["locks"][0]["request_status"] == "WAIT" and d["locks"][0]["request_mode"] == "Sch-M"
    assert d["input_buffer"][0]["event_info"] == "EXEC dbo.P" and set(d) == {"session", "locks", "input_buffer", "request"}
    assert demo_session(snap, 1) == {"session": [], "locks": [], "input_buffer": [], "request": []}
