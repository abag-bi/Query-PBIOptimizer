"""v9.9: le letture della dashboard non devono fermare chi scrive i campioni."""
import sqlite3
import threading
import time

import pytest

from query_optimizer import analytics, v7api
from query_optimizer.storage import MAX_IDLE_READERS, Storage

METRICS = {"cpu_sql": 1.0}


@pytest.fixture
def db(tmp_path):
    d = Storage(str(tmp_path / "s.sqlite"))
    yield d
    d.close()


def test_long_read_does_not_delay_save_sample(db):
    """La lettura resta ferma a metà (funzione lenta dentro la SELECT): intanto si deve poter scrivere."""
    db.save_sample(1.0, METRICS, [], [])
    started, release = threading.Event(), threading.Event()
    real = db._borrow

    def borrow():
        c = real()
        c.create_function("hold", 1, lambda x: (started.set(), release.wait(10), x)[2])
        return c

    db._borrow = borrow
    out = []
    reader = threading.Thread(target=lambda: out.append(db.query("SELECT hold(ts) AS t FROM metrics")))
    reader.start()
    try:
        assert started.wait(5)
        writer = threading.Thread(target=db.save_sample, args=(2.0, METRICS, [], []))
        writer.start()
        writer.join(5)
        assert not writer.is_alive() and reader.is_alive()      # scritto mentre la lettura è ancora in corso
    finally:
        release.set()
        reader.join(5)
    assert out == [[{"t": 1.0}]]                                 # la lettura vede la fotografia di quando è partita


def test_reads_own_writes_and_writes_through_query(db):
    db.set_kv("a", 1)
    assert db.get_kv("a") == 1
    db.execute("UPDATE kv SET v='2' WHERE k='a'")
    assert db.get_kv("a") == 2
    db.query("  WITH x AS (SELECT 1) UPDATE kv SET v='3' WHERE k='a'")       # va sullo scrittore
    db.execute("SELECT 1")                                                   # chiude la transazione
    assert db.get_kv("a") == 3
    with pytest.raises(sqlite3.OperationalError):
        db.query("SELECT * FROM non_esiste")
    assert db.get_kv("a") == 3


def test_memory_database_uses_one_connection():
    d = Storage(":memory:")
    d.set_kv("a", 5)
    assert d.get_kv("a") == 5 and not d._readers
    d.close()


def test_connections_do_not_grow_with_threads(db):
    opened, real = [], sqlite3.connect

    def counting(*a, **k):
        c = real(*a, **k)
        opened.append(c)
        return c

    sqlite3.connect = counting
    try:
        for _ in range(60):                      # thread che nascono e muoiono uno dopo l'altro
            t = threading.Thread(target=db.query, args=("SELECT COUNT(*) FROM metrics",))
            t.start()
            t.join(5)
        assert len(opened) <= 1
        ts = [threading.Thread(target=db.query, args=("SELECT COUNT(*) FROM metrics",)) for _ in range(30)]
        [t.start() for t in ts]
        [t.join(5) for t in ts]
        assert len(db._readers) <= MAX_IDLE_READERS
    finally:
        sqlite3.connect = real


def test_close_releases_the_file(tmp_path):
    d = Storage(str(tmp_path / "c.sqlite"))
    d.query("SELECT 1 FROM metrics")
    d.close()
    (tmp_path / "c.sqlite").unlink()          # su Windows fallirebbe con una connessione aperta


def test_costs_one_pass_matches_two_reads(db):
    """I costi leggono una volta sola: stessi numeri di by_user sul periodo intero e sulla seconda metà."""
    now = time.time()
    rows = []
    for i in range(400):
        ts = now - 2 * 86400 + 30 + i * 430
        for s in range(40):                   # più di 25 utenti: conta anche la classifica
            rows.append((ts, s, i * (s % 7 + 1) * (10 if i > 200 and s % 3 == 0 else 1), i * s, f"u{s}" if s else None))
    with db._lock:
        db.conn.executemany("INSERT INTO requests(ts,session_id,cpu_time,logical_reads,login_name) VALUES(?,?,?,?,?)", rows)
        db.conn.commit()
    tot = analytics.by_user(db, 2 * 1440)
    half = {r["who"]: r["cpu_ms"] for r in analytics.by_user(db, 1440)}
    top, recent = analytics.usage_with_recent(db, 2 * 1440, 1440)
    assert [(r["who"], r["cpu_ms"], r["reads"]) for r in top] == [(r["who"], r["cpu_ms"], r["reads"]) for r in tot]
    assert recent == half
    got = v7api.costs(db, 2, "user")["rows"]
    assert len(got) == 25 and got[0]["who"] == tot[0]["who"] and any(r["trend"] for r in got)
