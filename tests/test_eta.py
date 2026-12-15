import time

import pytest
from fastapi.testclient import TestClient

from query_optimizer import eta
from query_optimizer.app import create_app
from query_optimizer.config import Config
from query_optimizer.storage import Storage


@pytest.fixture
def db(tmp_path):
    return Storage(str(tmp_path / "t.sqlite"))


def test_conditional_remaining_uses_only_longer_runs():
    durs = [600] * 10 + [3600] * 10
    c = eta.cond_remaining(durs, 1200)       # already past every 10-minute run: only the 1-hour runs remain
    assert c["n_cond"] == 10 and abs(c["mid"] - 2400) < 1 and not c["overdue"]
    o = eta.cond_remaining(durs, 5000)       # longer than anything seen
    assert o["overdue"] and o["mid"] > 0
    assert eta.cond_remaining([], 10) == {"n_total": 0, "n_cond": 0}


def _seed_job(db, now, step_durs=((600, 60), (1800, 120), (300, 30)), n=30):
    with db._lock:
        iid = 1
        for i in range(n):
            st = now - (i + 1) * 86400 - 1800
            tot = 0
            for k, (d, jitter) in enumerate(step_durs, 1):
                dd = d + (i % 5 - 2) * jitter / 2
                db.conn.execute("INSERT INTO job_steps(instance_id,job,run_id,step_id,step_name,run_start,dur_s,status) VALUES(?,?,?,?,?,?,?,1)",
                                (iid, "JobX", i + 1, k, f"step{k}", st + tot, dd))
                iid += 1
                tot += dd
            db.conn.execute("INSERT INTO job_runs(instance_id,job,run_start,run_end,dur_s,status) VALUES(?,?,?,?,?,1)", (10000 + i, "JobX", st, st + tot, tot))
        db.conn.commit()


def test_job_estimate_by_step_and_reliability(db):
    now = time.time()
    _seed_job(db, now)
    start = now - 900          # 15 min in: step 2 started at ~10 min
    req = {"job_name": "JobX", "program_name": "SQLAgent - TSQL JobStep (Job 0x1 : Step 2)", "total_elapsed_time": 300_000, "session_id": 7}
    e = eta.estimate_job(db, "JobX", start, now, [req])
    assert e["step"]["step_id"] == 2
    # rest of step 2 (about 1500 s) + step 3 (about 300 s) = about 30 min
    assert 1500 < e["remaining_s"] < 2100
    assert e["eta_low"] <= e["eta"] <= e["eta_high"]
    assert e["reliability"] in ("alta", "media")
    blocked = dict(req, wait_type="LCK_M_X", blocking_session_id=9)
    b = eta.estimate_job(db, "JobX", start, now, [blocked])
    assert b["eta_high"] > e["eta_high"] and any("lock" in n for n in b["notes"])
    assert eta.estimate_job(db, "Nope", start, now, [])["reliability"] == "nessuna"


def test_query_with_percent_complete(db):
    now = time.time()
    r = {"session_id": 55, "command": "BACKUP DATABASE", "percent_complete": 25.0, "total_elapsed_time": 300_000, "db": "x"}
    e = eta.estimate_request(db, r, now)
    assert abs(e["remaining_s"] - 900) < 1 and e["reliability"] == "alta" and "percent_complete" in e["method"]
    assert e["eta_low"] < e["eta"] < e["eta_high"]


def test_query_from_history_of_same_procedure_and_reads(db):
    now = time.time()
    rows = []
    for i in range(8):       # 8 past executions of usp_X lasting about 10 min, 1M reads
        t0 = now - (i + 1) * 3600 * 5
        for k in range(0, 121):
            el = k * 5000
            rows.append((t0 + k * 5, 100 + i, "running", "EXEC", 0, el, 1_000_000 * k // 120, 0, 0, None, 0, "DW", "u", "h", "p", None, "usp_X", "x"))
    with db._lock:
        db.conn.executemany("INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        db.conn.commit()
    cur = {"session_id": 7, "obj": "usp_X", "db": "DW", "command": "EXEC", "total_elapsed_time": 300_000, "logical_reads": 500_000, "status": "running"}
    e = eta.estimate_request(db, cur, now)
    assert e["n_history"] == 8
    assert 200 < e["remaining_s"] < 400          # about 5 of 10 minutes left
    assert e["reliability"] in ("alta", "media")
    unknown = eta.estimate_request(db, {"session_id": 8, "obj": "usp_Never", "db": "DW", "total_elapsed_time": 60_000}, now)
    assert unknown["reliability"] == "nessuna" and unknown["eta"] is None


def test_eta_endpoint_lists_jobs_and_long_queries(tmp_path):
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"))
    app = create_app(cfg)
    app.state.collector.tick()
    d = TestClient(app).get("/api/eta").json()
    assert "jobs" in d and "queries" in d
    for j in d["jobs"]:
        assert "reliability" in j
    for q in d["queries"]:
        assert q["kind"] == "query" and "reliability" in q
