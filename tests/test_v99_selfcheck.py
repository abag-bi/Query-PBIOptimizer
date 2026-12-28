"""v9.9: registro della raccolta, motivo delle interruzioni, pagina «Salute di QOA» e diagnostica senza segreti."""
import io
import json
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from query_optimizer import guide, selfcheck, selfupdate
from query_optimizer.app import create_app
from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.sources import DemoSource
from query_optimizer.storage import Storage

STATIC = Path(__file__).parent.parent / "query_optimizer" / "static"
NOW = 1_800_000_000.0          # orologio fisso: i buchi non dipendono da quando girano i test


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("QOA_CONFIG", str(tmp_path / "config.json"))
    c = Config(demo=True, db_path=str(tmp_path / "m.sqlite"), claude_backend="off", pbi_enabled=False, update_check=False,
               poll_interval_sec=5)
    c.config_path = str(tmp_path / "config.json")
    return c


@pytest.fixture
def db(cfg):
    return Storage(cfg.db_path)


@pytest.fixture
def client(cfg):
    app = create_app(cfg, start_collector=False)
    c = TestClient(app)
    c.cfg, c.db, c.collector = cfg, app.state.db, app.state.collector
    return c


def samples(db, *spans):
    """Un campione ogni 10 s in ogni intervallo (secondi rispetto a NOW)."""
    for a, b in spans:
        for t in range(a, b + 1, 10):
            db.execute("INSERT OR REPLACE INTO metrics(ts,cpu_sql) VALUES(?,1)", (NOW + t,))


def event(db, at, kind, detail=""):
    db.execute("INSERT INTO collector_events(ts,kind,detail) VALUES(?,?,?)", (NOW + at, kind, detail))


def events(db, kind=None):
    return [e for e in db.query("SELECT kind, detail, ts FROM collector_events ORDER BY id") if kind in (None, e["kind"])]


def gap_reasons(db, live=False, err=None):
    return [g["reason"] for g in selfcheck.gaps(db, NOW - 86400, NOW, 5, live=live, last_error=err)]


# ---- interruzioni
def test_gap_threshold_and_ongoing(db):
    samples(db, (-1000, -900), (-850, -600), (-500, -100))       # 50 s: nessun buco; 100 s: buco; ultimi 100 s: in corso
    g = selfcheck.gaps(db, NOW - 86400, NOW, 5)
    assert [(round(x["t0"] - NOW), round(x["dur_s"]), x["ongoing"]) for x in g] == [(-600, 100, False), (-100, 100, True)]
    assert selfcheck.gaps(db, NOW - 86400, NOW, 60) == []        # con letture ogni 60 s la soglia è 4 minuti
    assert selfcheck.gaps(Storage(":memory:"), NOW - 86400, NOW, 5) == []


def test_gap_reasons(db):
    event(db, -20001, "start")
    samples(db, (-20000, -18000))
    event(db, -17999, "stop", "chiusura")                        # chiuso e riaperto
    event(db, -17001, "start")
    samples(db, (-17000, -15000))
    event(db, -14001, "start")                                   # ripartito senza chiusura: PC spento
    samples(db, (-14000, -12000))                                # poi PC sospeso: nessun evento
    samples(db, (-11000, -9000))
    event(db, -8990, "error", "OperationalError: server non trovato password=abc123")
    event(db, -8000, "recovered", "dopo 9 tentativi falliti")
    samples(db, (-8000, -6000))
    event(db, -5990, "stall", "ferma da 130 s in fetch (sources.py)")
    samples(db, (-5800, -4000))
    event(db, -100, "error", "TimeoutError: dopo il risveglio")  # silenzio lungo, poi l'errore: era sospeso
    samples(db, (-50, 0))
    got = gap_reasons(db)
    assert got == [selfcheck.CLOSED, selfcheck.OFF, selfcheck.OFF, "Il server non rispondeva: OperationalError: server non trovato password=•••",
                   selfcheck.STALLED, selfcheck.OFF]


def test_gap_reasons_before_the_log_and_right_after_the_update(db):
    samples(db, (-9000, -8000), (-7000, -6000))                  # buco di prima della 9.9
    event(db, -4001, "start")                                    # primo avvio della 9.9: la vecchia non annotava nulla
    samples(db, (-4000, 0))
    assert gap_reasons(db) == [selfcheck.NO_REASON, selfcheck.NO_REASON]


def test_ongoing_gap(db):
    event(db, -2001, "start")
    samples(db, (-2000, -1000))
    assert gap_reasons(db) == [selfcheck.OFF]                                   # visto da fuori (MCP): QOA non gira
    assert gap_reasons(db, live=True) == [selfcheck.UNKNOWN_NOW]
    assert gap_reasons(db, live=True, err="X: no") == ["Il server non rispondeva: X: no"]
    event(db, -990, "stop", "Esci")
    assert gap_reasons(db) == [selfcheck.CLOSED]
    event(db, -500, "start")
    event(db, -495, "error", "Y: rete")                          # riaperto ma il server non risponde
    assert gap_reasons(db, live=True) == ["Il server non rispondeva: Y: rete"]


def test_coverage(cfg, db):
    samples(db, (-7200, -5400), (-3600, 0))
    col = selfcheck.report(db, cfg, now=NOW)["collection"]
    assert col["coverage_24h"]["pct"] == 75.0 and col["coverage_24h"]["partial"]
    assert col["gaps"][0]["dur_s"] == 1800


# ---- registro scritto dal collector
class Flaky(DemoSource):
    fail = 0

    def fetch(self):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("server non raggiungibile")
        return super().fetch()


def _wait(cond, sec=10):
    end = time.time() + sec
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_collector_writes_start_error_recovered_stop(cfg, db):
    cfg.poll_interval_sec = 0.01
    src = Flaky(cfg)
    src.fail = 2
    c = Collector(cfg, db, source=src)
    c.start()
    try:
        assert _wait(lambda: events(db, "recovered"))
    finally:
        c.stop()
        c._thread.join(5)
    c.stop()
    kinds = [e["kind"] for e in events(db) if e["kind"] in ("start", "error", "recovered", "stop")]
    assert kinds == ["start", "error", "recovered", "stop"]          # un solo errore per la serie, un solo stop
    assert "2 tentativi" in events(db, "recovered")[0]["detail"] and c.fetch_times


def test_event_never_breaks_the_collection(cfg, db):
    c = Collector(cfg, db)
    real = db.execute

    def full_disk(sql, params=()):
        if "collector_events" in sql:
            raise sqlite3.OperationalError("database or disk is full")
        return real(sql, params)

    db.execute = full_disk
    c.event("start")
    c.tick()
    assert db.query("SELECT COUNT(*) c FROM metrics")[0]["c"] == 1


class Hanging(DemoSource):
    def __init__(self, cfg, release, hang):
        super().__init__(cfg)
        self.release, self.hang = release, hang

    def fetch(self):
        if self.hang:
            self.release.wait(10)
        return super().fetch()

    def fresh(self):
        return Hanging(self.cfg, self.release, False)


@pytest.mark.parametrize("how", ["stall", "reconnect"])
def test_stall_and_reconnect(cfg, db, how):
    release = threading.Event()
    c = Collector(cfg, db, source=Hanging(cfg, release, True))
    c._start_loop()
    try:
        assert _wait(lambda: c.tick_started is not None)
        old, gen = c.source, c._gen
        if how == "stall":
            began = c.tick_started
            assert c.check_stall(time.time() + 300)
            assert events(db, "stall")[0]["ts"] == began      # l'ora in cui si è fermata, non quella in cui ce ne siamo accorti
            assert "in tick (collector.py)" in events(db, "stall")[0]["detail"]     # la funzione di QOA più interna
        else:
            c.reconnect()
            assert events(db, "reconnect")
        assert c.source is not old and c._gen == gen + 1
        assert _wait(lambda: c.last_ok is not None)
    finally:
        release.set()
        c.stop()


def test_slow_errors_are_logged_only_when_they_change(cfg, db):
    class Src(DemoSource):
        msg = "permesso negato"

        def fetch_slow(self, parts):
            out = super().fetch_slow(parts)
            if self.msg:
                out["errors"] = {"tempdb": self.msg, "ssis": "no SSISDB"}
            return out

    c = Collector(cfg, db, source=Src(cfg))
    for i in range(3):
        c._slow_due.clear()
        c._started = NOW - 10_000
        c.tick_slow(NOW + i)
    assert [e["detail"] for e in events(db, "slow_error")].count("resources: permesso negato") == 1
    assert c.slow_parts["resources"]["error"] == "permesso negato" and c.slow_parts["resources"]["ok_ts"] is None
    assert c.slow_parts["jobs"]["ok_ts"] == NOW + 2
    c.source.msg = ""
    c._slow_due.clear()
    c.tick_slow(NOW + 9)
    assert c.slow_parts["resources"] == {"ts": NOW + 9, "ok_ts": NOW + 9, "error": None}
    parts = {p["id"]: p for p in selfcheck.report(db, cfg, c, now=NOW + 10)["parts"]}
    assert parts["resources"]["name"].startswith("Risorse") and parts["resources"]["next"] > NOW


def test_stop_marker_from_the_tray(cfg, db, tmp_path):
    db.execute("INSERT INTO collector_events(ts,kind,detail) VALUES(?,?,'')", (time.time() - 100, "start"))
    selfcheck.write_stop_marker(tmp_path, "Esci")
    c = Collector(cfg, db)
    c.start()
    c.stop()
    c._thread.join(5)
    assert [e["detail"] for e in events(db, "stop")] == ["Esci", "chiusura"]
    assert selfcheck.take_stop_marker(db, time.time()) is None          # già usato


def test_purge_removes_old_events(db):
    db.execute("INSERT INTO collector_events(ts,kind,detail) VALUES(?,'start','')", (time.time() - 30 * 86400,))
    db.execute("INSERT INTO collector_events(ts,kind,detail) VALUES(?,'start','')", (time.time(),))
    db.purge(7)
    assert len(events(db)) == 1


# ---- pagina e API
def test_report_levels(cfg, db):
    r = selfcheck.report(db, cfg, now=NOW)
    assert r["level"] == "warn" and r["parts"] is None and r["collection"]["coverage_24h"] is None
    samples(db, (-600, -10))
    r = selfcheck.report(db, cfg, now=NOW)
    assert (r["level"], r["headline"]) == ("ok", "QOA raccoglie dati regolarmente")
    r = selfcheck.report(db, cfg, now=NOW + 720)
    assert r["level"] == "crit" and r["headline"].startswith("La raccolta è ferma da 12 minuti")
    assert r["space"]["db_bytes"] > 0 and r["space"]["per_day_bytes"] is None     # meno di un giorno: non si stima
    assert [c["configured"] for c in r["alerts"]["channels"]] == [False, False, False]


def test_a_broken_section_does_not_break_the_page(cfg, db, monkeypatch):
    monkeypatch.setattr(selfcheck, "_space", lambda *a: 1 / 0)
    r = selfcheck.report(db, cfg, now=NOW)
    assert r["space"] == {"unavailable": True} and r["collection"]["poll_s"] == 5


def test_api(client, monkeypatch):
    monkeypatch.setattr(selfupdate, "fetch_latest", lambda cfg: pytest.fail("nessuna chiamata di rete"))
    client.cfg.update_check = True
    client.collector.tick()
    client.collector.notifier.sent.append({"ts": time.time(), "channel": "email", "title": "x", "error": "boom"})
    r = client.get("/api/selfcheck").json()
    assert r["collection"]["fetch"]["n"] == 1
    assert next(c for c in r["alerts"]["channels"] if c["id"] == "email")["ok"] is False
    assert client.post("/api/selfcheck/reconnect").status_code == 409            # raccolta non avviata
    client.collector._start_loop()
    try:
        assert client.post("/api/selfcheck/reconnect").json()["ok"]
    finally:
        client.collector.stop()
    assert events(client.db, "reconnect")
    assert client.db.query("SELECT 1 FROM audit WHERE action='collector_reconnect'")


def test_roles(cfg):
    from query_optimizer import auth
    cfg.auth_password = "segretissima"
    app = create_app(cfg, start_collector=False)
    for role, rec, exp in (("viewer", 403, 403), ("operator", 409, 403), ("admin", 409, 200)):
        app.state.auth.users.add(role, role, "password-lunga")
        c = TestClient(app, cookies={"qoa_session": app.state.auth.make_cookie(role, role)})
        assert c.get("/api/selfcheck").status_code == 200
        assert c.post("/api/selfcheck/reconnect").status_code == rec, role
        assert c.get("/api/selfcheck/export").status_code == exp, role
    assert TestClient(app).get("/api/selfcheck/export").status_code == 401


def test_export_has_no_secrets(client, tmp_path, monkeypatch):
    monkeypatch.setattr(selfcheck, "ROOT", tmp_path)
    cfg = client.cfg
    secrets = {
        "smtp_password": "Pw-smtp-9911", "slack_bot_token": "xoxb-111-222-abcdef", "auth_token": "tok-QOA-77778888",
        "slack_webhook_url": "https://hooks.slack.com/services/T0/B0/ZZZsegreto", "history_sql_password": "Sq1-segreta!",
        "notify_webhook_url": "https://prod-11.westeurope.logic.azure.com/workflows/abc?sig=FIRMA123456",
        "pbi_client_secret": "cli-secret-424242", "update_token": "github_pat_ABCDEF123456",
    }
    for k, v in secrets.items():
        setattr(cfg, k, v)
    cfg.peers = [{"name": "b", "url": "http://host:8766", "token": "peer-token-5555"}]
    cfg.ssas_servers = [{"name": "s", "connection": "Provider=MSOLAP;Data Source=X;Password=ssas-pw-3333;"}]
    data = tmp_path / "data"
    (data / "updates").mkdir(parents=True)
    hidden = list(secrets.values()) + ["peer-token-5555", "ssas-pw-3333", "FIRMA123456", "altra-pw-1234", "graffe;pw",
                                       "ZZaltro", "utente:pass-url", "abcDEF123456789"]
    (data / "monitor.out.log").write_text(
        "riga vecchia\n" * 3000 + "\n".join([
            "POST " + secrets["slack_webhook_url"], "errore webhook " + secrets["notify_webhook_url"],
            "Teams https://acme.webhook.office.com/webhookb2/ZZaltro/IncomingWebhook/x",
            "Driver={ODBC};UID=sa;PWD=altra-pw-1234;Server=x", "PWD={graffe;pw};x", "http://utente:pass-url@proxy:8080",
            "Authorization: Bearer abcDEF123456789", "login con " + secrets["history_sql_password"],
            "token " + secrets["auth_token"] + " e " + secrets["slack_bot_token"], "ultima riga utile"]), encoding="utf-8")
    (data / "tray.log").write_text("icona avviata " + secrets["pbi_client_secret"], encoding="utf-8")
    (data / "updates" / "update.log").write_text("scarico con " + secrets["update_token"], encoding="utf-8")
    client.db.execute("INSERT INTO collector_events(ts,kind,detail) VALUES(?,'error',?)",
                      (time.time(), "login fallito: password=Pw-smtp-9911"))
    client.db.save_sample(time.time(), {}, [{"session_id": 1, "stmt": "SELECT testo_riservato FROM clienti"}], [])
    r = client.get("/api/selfcheck/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert {"selfcheck.json", "config.json", "raccolta.txt", "log/monitor.out.log", "log/tray.log", "log/updates/update.log"} <= set(z.namelist())
    blob = "\n".join(z.read(n).decode("utf-8") for n in z.namelist())
    for s in hidden:
        assert s not in blob, s
    assert "testo_riservato" not in blob and "ultima riga utile" in blob
    assert len(z.read("log/monitor.out.log").splitlines()) == 2000
    conf = json.loads(z.read("config.json"))
    assert conf["smtp_password"] == "" and conf["peers"][0]["token"] == "" and conf["ssas_servers"][0]["connection"] == ""
    assert conf["server"] == cfg.server
    json.loads(z.read("selfcheck.json"))


def test_mcp_health_without_collector(cfg, db):
    samples(db, (-100, -10))
    r = selfcheck.report(db, cfg, collector=None, now=NOW)
    assert r["level"] == "ok" and r["parts"] is None and r["collection"]["fetch"] is None
    src = (STATIC.parent / "mcp_server.py").read_text(encoding="utf-8")
    assert re.search(r"def get_monitor_health\(\).*?selfcheck\.report\(db, cfg, collector=None\)", src, re.S)


def test_ui_and_guide_are_wired():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert html.index("/static/v7views.js") < html.index("/static/selfcheck.js") and "showTab('self')" in html
    assert "['self', 'Salute di QOA']" in (STATIC / "v7.js").read_text(encoding="utf-8")
    by = {i["id"]: i for i in guide.ITEMS}
    assert by["stale"]["open"] == by["selfcheck"]["open"] == {"tab": "self"}
    js = (STATIC / "selfcheck.js").read_text(encoding="utf-8")
    assert not re.search(r"(?<![a-zA-Z])(confirm|alert|prompt)\(", js) and ".bar" not in js
