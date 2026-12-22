"""v9.8: avanzamento del download e dati per la finestra di aggiornamento."""
import hashlib
import sys
import types

import pytest

from query_optimizer import selfupdate as su
from query_optimizer.config import Config

DATA = b"x" * (600 << 10)


class _Resp:
    headers: dict = {}
    seen: list = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        for i in range(0, len(DATA), n):
            yield DATA[i:i + n]
            self.seen.append((su._dl["done"], su._dl["active"]))


@pytest.fixture
def asset(monkeypatch, tmp_path):
    monkeypatch.setattr(su, "ROOT", tmp_path)
    _Resp.seen = []
    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=lambda *a, **k: _Resp()))
    return {"name": "QOA-Setup-99.0.0.exe", "size": len(DATA), "api_url": "https://x", "digest": "sha256:" + hashlib.sha256(DATA).hexdigest()}


def test_download_progress_grows_and_ends(asset, tmp_path):
    assert su._downloaded(asset) is False
    su.download(Config(), asset, tmp_path / "data" / "updates")
    done = [d for d, _ in _Resp.seen]
    assert len(done) == 3 and done == sorted(done) and done[0] > 0 and all(a for _, a in _Resp.seen)
    assert su._dl["done"] == su._dl["total"] == len(DATA) and su._dl["active"] is False
    assert su._downloaded(asset) is True


def test_download_error_stops_progress(asset, tmp_path, monkeypatch):
    monkeypatch.setattr(_Resp, "raise_for_status", lambda self: (_ for _ in ()).throw(RuntimeError("500")))
    with pytest.raises(RuntimeError):
        su.download(Config(), asset, tmp_path / "data" / "updates")
    assert su._dl["active"] is False


def test_typical_seconds():
    assert su._typical_seconds({}) == 60
    assert su._typical_seconds({"last_result": {"ok": True, "t_stop": 2, "t_setup": 20.5, "t_start": 10}}) == 32
    assert su._typical_seconds({"last_result": {"ok": False, "t_setup": 500}}) == 60


def test_status_has_progress_fields(asset):
    s = su.status(Config(update_check=False))
    assert {"download", "downloaded", "size", "published", "typical_seconds"} <= set(s)
