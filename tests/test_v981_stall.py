"""v9.8.1: una query che non torna non deve fermare la raccolta."""
import threading
import time

from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.sources import DemoSource, SqlServerSource
from query_optimizer.storage import Storage


class HangingSource(DemoSource):
    def __init__(self, cfg, release, hang):
        super().__init__(cfg)
        self.release, self.hang = release, hang

    def fetch(self):
        if self.hang:
            self.release.wait(10)
        return super().fetch()

    def fresh(self):
        return HangingSource(self.cfg, self.release, False)


def _wait(cond, sec=5):
    end = time.time() + sec
    while time.time() < end and not cond():
        time.sleep(0.05)
    return cond()


def test_stuck_sampling_is_replaced(tmp_path, caplog):
    cfg = Config(demo=True, db_path=str(tmp_path / "m.sqlite"), poll_interval_sec=1)
    release = threading.Event()
    c = Collector(cfg, Storage(cfg.db_path), source=HangingSource(cfg, release, True))
    c._start_loop()
    try:
        assert _wait(lambda: c.tick_started is not None)
        stuck, old = c._thread, c.source
        assert not c.check_stall(time.time())              # still within the limit
        assert c.check_stall(time.time() + 300)
        assert c.source is not old
        assert _wait(lambda: c.last_ok is not None)        # the new thread samples again
        assert "sampling stuck" in caplog.text and "release.wait" in caplog.text   # the log says where it hung
        release.set()
        stuck.join(5)
        assert not stuck.is_alive() and c.source is not old
    finally:
        release.set()
        c.stop()


def test_query_timeouts():
    cfg = Config()
    fast = SqlServerSource(cfg)
    assert fast.query_timeout == 30
    assert fast.clone().query_timeout == 600
    assert fast.fresh().query_timeout == 30


def test_lost_connection_in_slow_cycle_is_reopened():
    src = SqlServerSource(Config())
    resets = []

    def boom(sql):
        raise RuntimeError("HYT00", "Query timeout expired")

    src.run_one, src.reset = boom, lambda: resets.append(1)
    out = src.fetch_slow({"procstats"})
    assert resets and "procstats" in out["errors"]
