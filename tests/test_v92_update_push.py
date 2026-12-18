"""v9.2: notifica push quando esce una nuova versione (una volta per versione)."""
import pytest

from query_optimizer import selfupdate as su
from query_optimizer.config import Config
from query_optimizer.notifications import TITLES
from query_optimizer.push import PushManager
from query_optimizer.storage import Storage


class FakePush:
    available = True

    def __init__(self, subs=None):
        self.sent, self.subs = [], ([{"endpoint": "a", "kinds": ""}] if subs is None else subs)

    def _muted(self, s, kind):
        return PushManager._muted(self, s, kind)

    def send(self, payload, only=None):
        n = 0
        for s in self.subs:
            if only is None or only(s):
                self.sent.append((s["endpoint"], payload)); n += 1
        return {"sent": n, "removed": 0, "failed": 0}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(su, "ROOT", tmp_path)
    latest = {"v": "99.0.0"}
    monkeypatch.setattr(su, "fetch_latest", lambda cfg: {"version": latest["v"], "notes": "## Novità\n- Tempo reale ridisegnato", "url": "https://x", "asset": None})
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), update_repo="o/r")
    return cfg, Storage(cfg.db_path), latest


def test_push_once_per_version(env):
    cfg, db, latest = env
    p = FakePush()
    r = su.push_new_version(cfg, db, p)
    assert r["sent"] == 1
    pl = p.sent[0][1]
    assert pl["title"] == "QOA 99.0.0 disponibile" and pl["kind"] == "update" and pl["tag"] == "qoa-update"
    assert "Tempo reale ridisegnato" in pl["body"] and pl["url"] == "/sql?aggiorna=1" and pl["murl"] == "/m/"
    assert su.push_new_version(cfg, db, p) is None and len(p.sent) == 1          # stessa versione: niente doppioni
    latest["v"] = "99.1.0"
    su.status(cfg, force=True)
    assert su.push_new_version(cfg, db, p)["sent"] == 1 and len(p.sent) == 2      # versione successiva: nuova notifica
    assert any(a["action"] == "update_push" for a in db.query("SELECT action FROM audit"))


def test_no_push_when_skipped_snoozed_off_or_current(env, monkeypatch):
    cfg, db, latest = env
    p = FakePush()
    su.skip("99.0.0")
    assert su.push_new_version(cfg, db, p) is None
    latest["v"] = "99.1.0"; su.status(cfg, force=True)
    su.snooze(24)
    assert su.push_new_version(cfg, db, p) is None
    su.snooze(0)
    cfg.update_push = False
    assert su.push_new_version(cfg, db, p) is None
    cfg.update_push = True
    monkeypatch.setattr(su, "__version__", "99.1.0")
    assert su.push_new_version(cfg, db, p) is None
    assert p.sent == []


def test_ignores_severity_but_respects_muted_kind(env):
    cfg, db, _ = env
    p = FakePush([{"endpoint": "a", "kinds": "", "min_severity": "critical"}, {"endpoint": "b", "kinds": "blocking,update"}])
    r = su.push_new_version(cfg, db, p)
    assert r["sent"] == 1 and p.sent[0][0] == "a"


def test_not_marked_if_nobody_received(env):
    cfg, db, _ = env
    assert su.push_new_version(cfg, db, FakePush([]))["sent"] == 0
    p = FakePush()
    assert su.push_new_version(cfg, db, p)["sent"] == 1        # chi si iscrive dopo la riceve comunque


def test_phone_can_mute_and_setting_exists():
    from query_optimizer.settings_schema import FIELDS
    assert TITLES["update"]
    assert "update_push" in FIELDS and Config().update_push is True


def test_dashboard_opens_popup_from_push():
    from pathlib import Path
    js = (Path(su.__file__).parent / "static" / "updatepop.js").read_text(encoding="utf-8")
    assert "aggiorna=1" in js and "tick(true)" in js


def test_real_push_manager_path(env):
    """Percorso vero: PushManager con iscrizioni e preferenze nel database (solo l'invio HTTP è finto)."""
    import json
    cfg, db, _ = env
    pm = PushManager(cfg, db)
    calls = []
    pm._webpush = lambda **kw: calls.append(kw)
    pm.subscribe({"endpoint": "https://push.example/pc", "keys": {"p256dh": "k", "auth": "a"}}, "Chrome")
    pm.subscribe({"endpoint": "https://push.example/tel", "keys": {"p256dh": "k", "auth": "a"}}, "Safari")
    pm.set_prefs("https://push.example/tel", "phone", "critical", [])
    r = su.push_new_version(cfg, db, pm)
    assert r["sent"] == 2
    urls = sorted(json.loads(c["data"])["url"] for c in calls)
    assert urls == ["/m/", "/sql?aggiorna=1"]          # il telefono apre la sua app, il PC la dashboard
