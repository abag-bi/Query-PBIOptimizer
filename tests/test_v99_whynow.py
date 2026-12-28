"""v9.9: «perché il server è lento adesso?»: solo regole sui dati raccolti."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from query_optimizer import whynow
from query_optimizer.app import create_app
from query_optimizer.blocking import build_chains
from query_optimizer.config import Config
from query_optimizer.storage import Storage

NOW = 1_800_000_000.0
STATIC = Path(__file__).parent.parent / "query_optimizer" / "static"
CFG = Config(poll_interval_sec=5)


@pytest.fixture
def db(tmp_path):
    return Storage(str(tmp_path / "t.sqlite"))


def req(sid, cpu=0, elapsed=60_000, **kw):
    return {"session_id": sid, "cpu_time": cpu, "total_elapsed_time": elapsed, "logical_reads": 1000, "login_name": f"u{sid}", "program_name": "SSMS",
            "db": "DW", "blocking_session_id": 0, "wait_time": 0, "wait_type": None, "status": "running", "command": "SELECT", "job_name": None,
            "obj": None, "stmt": "SELECT 1", "host_name": "h", **kw}


def feed(db, samples, cpu=30.0, idle=(), ts_last=NOW, **metrics):
    """samples: elenco di liste di richieste, una ogni 5 secondi fino a ts_last; l'ultima è l'istantanea dal vivo."""
    m = {"cpu_sql": cpu, "blocked_processes": 0, "active_requests": len(samples[-1]), "running_jobs": 0, **metrics}
    for i, reqs in enumerate(samples):
        ts = ts_last - 5 * (len(samples) - 1 - i)
        db.save_sample(ts, m, reqs, [])
    db.set_kv("live", {"ts": ts_last, "metrics": m, "requests": samples[-1], "jobs": [], "chains": build_chains(samples[-1], list(idle)), "top_waits": []})


def busy(sid, per_sample_ms, n=13, **kw):
    """Una richiesta lunga che a ogni campione ha consumato altri `per_sample_ms` di CPU."""
    return [req(sid, cpu=1_000_000 + per_sample_ms * i, elapsed=3_600_000 + 5000 * i, **kw) for i in range(n)]


def baseline(db, median=20.0, days=10):
    for h in range(24):
        for d in range(9):
            db.execute("INSERT INTO metric_baselines VALUES('cpu_sql',?,?,100,?,2,?,?)", (d, h, median, median + 5, NOW))
    db.set_kv("baseline_meta", {"ts": NOW, "span_days": days})


def test_calm_is_one_line(db):
    feed(db, [[req(51)]] * 3, cpu=25)
    d = whynow.explain(db, CFG, NOW)
    assert d["state"] == "calmo" and d["headline"] == "Il server è tranquillo." and d["facts"] == d["top"] == [] and d["next"] is None


def test_high_cpu_names_the_culprit_and_compares_with_usual(db):
    baseline(db)
    a, b = busy(70, 20_000, login_name="ETL\\svc", obj="usp_Carica"), busy(71, 1_000)
    feed(db, [list(x) for x in zip(a, b)], cpu=92)
    d = whynow.explain(db, CFG, NOW)
    assert d["state"] == "carico" and "92%" in d["headline"] and "usp_Carica" in d["headline"]
    assert "intorno al 20%" in d["facts"][0]["text"]
    first = d["top"][0]
    assert first["session_id"] == 70 and first["cpu_share"] == 95 and first["login"] == "ETL\\svc" and first["running"]
    assert d["next"].startswith("Apri usp_Carica") and "termina" not in d["next"].lower()


def test_blocked_says_who_stops_whom(db):
    head = req(88, cpu=5000, job_name="Carico notturno", program_name="SQLAgent")
    victim = req(191, blocking_session_id=88, wait_time=180_000, wait_type="LCK_M_S")
    feed(db, [[head, victim]] * 4, cpu=30, blocked_processes=1)
    d = whynow.explain(db, CFG, NOW)
    assert d["state"] == "bloccato" and "Carico notturno" in d["headline"] and "una sessione" in d["headline"]
    assert d["facts"][0]["kind"] == "blocco" and "3 min" in d["facts"][0]["text"]
    assert d["top"][0]["session_id"] == 88 and d["top"][0]["role"] == "blocca"
    assert [c["session_id"] for c in d["top"]] == [88]      # la vittima non è una colpevole
    assert "di il" not in d["next"]


def test_idle_blocker_with_open_transaction(db):
    idle = {"session_id": 60, "login_name": "mario", "program_name": "SSMS", "status": "sleeping", "db": "DW"}
    feed(db, [[req(191, blocking_session_id=60, wait_time=60_000, wait_type="LCK_M_S")]], idle=[idle])
    d = whynow.explain(db, CFG, NOW)
    assert d["state"] == "bloccato" and d["top"][0]["session_id"] == 60 and not d["top"][0]["running"] and "transazione aperta" in d["next"]


def test_a_short_wait_is_not_a_block(db):
    feed(db, [[req(88), req(191, blocking_session_id=88, wait_time=900, wait_type="LCK_M_S")]])
    assert whynow.explain(db, CFG, NOW)["state"] == "calmo"


@pytest.mark.parametrize("ts_last", [NOW - 31, NOW - 3600])
def test_old_data_explains_nothing(db, ts_last):
    feed(db, [[req(51)]], cpu=99, ts_last=ts_last)
    d = whynow.explain(db, CFG, NOW)
    assert d["state"] == "dati_vecchi" and "fermi" in d["headline"] and d["facts"] == d["top"] == [] and d["next"] is None


def test_no_data_at_all(db):
    assert whynow.explain(db, CFG, NOW)["state"] == "dati_vecchi"


def test_without_baseline_no_usual_value(db):
    baseline(db, days=1)                      # troppo poca storia
    feed(db, [list(x) for x in zip(busy(70, 20_000))], cpu=85)
    d = whynow.explain(db, CFG, NOW)
    assert d["state"] == "carico" and d["facts"][0]["text"] == "CPU di SQL Server al 85%."
    feed(db, [list(x) for x in zip(busy(70, 20_000))], cpu=75)
    assert whynow.explain(db, CFG, NOW)["state"] == "calmo"


def test_usual_load_is_not_slow(db):
    baseline(db, median=80)                   # di notte l'ETL porta sempre la CPU all'80%
    feed(db, [list(x) for x in zip(busy(70, 20_000))], cpu=82)
    assert whynow.explain(db, CFG, NOW)["state"] == "calmo"


def test_reused_session_and_new_request():
    def row(i, cpu, elapsed_s, login="a"):
        return {"ts": NOW - 100 + 5 * i, "session_id": 55, "cpu_time": cpu, "elapsed_ms": elapsed_s * 1000, "login_name": login, "program_name": "p"}
    rows = [row(0, 900_000, 1000), row(1, 901_000, 1005),      # richiesta vecchia: conta solo l'aumento (1000)
            row(2, 3000, 4), row(3, 4000, 9),                 # nuova richiesta nella stessa sessione: 3000 + 1000
            row(4, 500_000, 2000, "b"), row(5, 500_200, 2005, "b")]      # sessione riusata da un altro utente: 200
    got = {s["row"]["login_name"]: s["cpu_ms"] for s in whynow.cpu_by_session(rows, NOW - 300)}
    assert got == {"a": 5000, "b": 200}


def test_high_cpu_not_explained_by_the_sessions_seen(db):
    feed(db, [list(x) for x in zip(busy(70, 100))], cpu=95)
    d = whynow.explain(db, CFG, NOW)
    assert "molte query brevi" in d["headline"] and any(f["kind"] == "cpu_non_spiegata" for f in d["facts"])
    assert "Piani e indici" in d["next"]


def test_memory_grants_and_dominant_wait(db):
    feed(db, [[req(70)]] * 3, cpu=20, grants_pending=2)
    db.execute("INSERT INTO waits VALUES(?, 'RESOURCE_SEMAPHORE', 30000, 2)", (NOW - 5,))
    db.execute("INSERT INTO waits VALUES(?, 'LAZYWRITER_SLEEP', 900000, 2)", (NOW - 5,))        # attesa di fondo: si ignora
    d = whynow.explain(db, CFG, NOW)
    assert d["state"] == "carico" and "memoria" in d["headline"]
    w = next(f for f in d["facts"] if f["kind"] == "attesa")
    assert w["wait"] == "RESOURCE_SEMAPHORE" and "aspettano memoria" in w["text"] and len(d["facts"]) <= 4


def test_wait_words_cover_the_same_cases_as_the_dashboard():
    js = (STATIC / "rtpanes.js").read_text(encoding="utf-8")
    block = js[js.index("const WAITS = ["):js.index("const waitText")]
    assert re.findall(r"\[/(\^[^/]+)/,", block) == [p for p, _ in whynow.WAITS]


def test_api_guide_and_pages(tmp_path, monkeypatch):
    monkeypatch.setenv("QOA_CONFIG", str(tmp_path / "config.json"))
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", pbi_enabled=False)
    cfg.config_path = str(tmp_path / "config.json")
    app = create_app(cfg, start_collector=False)
    c = TestClient(app)
    app.state.collector.tick()
    d = c.get("/api/now").json()
    assert d["state"] in ("calmo", "carico", "bloccato") and d["headline"]
    from query_optimizer import guide
    assert any(i["id"] == "why-slow" for i in guide.ITEMS)
    assert "/api/now" in (STATIC / "m.html").read_text(encoding="utf-8")
    assert 'id="hmWhy"' in (STATIC / "index.html").read_text(encoding="utf-8")
