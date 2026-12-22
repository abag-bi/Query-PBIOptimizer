"""v9.5: meno rumore, riepilogo dopo una pausa, verifica delle correzioni, tre cose della settimana, guida."""
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from query_optimizer import fixes, guide, incidents, noise, offline, querystore, settings_schema, week
from query_optimizer.app import create_app
from query_optimizer.collector import Collector
from query_optimizer.config import Config
from query_optimizer.storage import Storage

STATIC = Path(__file__).parent.parent / "query_optimizer" / "static"
NOW = time.time()


@pytest.fixture
def db(tmp_path):
    return Storage(str(tmp_path / "t.sqlite"))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("QOA_CONFIG", str(tmp_path / "config.json"))
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", pbi_enabled=False)
    cfg.config_path = str(tmp_path / "config.json")
    app = create_app(cfg, start_collector=False)
    c = TestClient(app)
    c.cfg, c.db, c.collector = cfg, app.state.db, app.state.collector
    return c


def _inc(db, kind="job_slow", details=None, outcome="falso allarme", key="k"):
    d = {"job": "ETL", "elapsed_min": 60, "p90_min": 20} if details is None else details
    aid = db.add_anomaly(kind, "warning", key, f"{kind} ETL", d)
    iid = db.execute("INSERT INTO incidents(first_ts,last_ts,status,severity,title,chain,kinds,entities,n_events) VALUES(?,?,'open','warning','','[]','[]','[]',0)", (time.time(), time.time()))
    db.execute("UPDATE anomalies SET incident_id=? WHERE id=?", (iid, aid))
    incidents.refresh(db, iid)
    if outcome:
        incidents.resolve(db, iid, outcome, "", "")
    return iid


# ------------------------------------------------------------------ meno rumore
def test_proposal_only_after_two_equal_false_alarms(db):
    cfg = Config()
    _inc(db)
    assert noise.proposals(db, cfg) == []
    _inc(db, details={"job": "ALTRO", "elapsed_min": 60, "p90_min": 20})      # un altro job: caso diverso
    assert noise.proposals(db, cfg) == []
    _inc(db)
    p, = noise.proposals(db, cfg)
    assert p["case"] == "job_slow|job:ETL" and p["count"] == 2 and p["recommended"] == "silence" and "«ETL»" in p["text"]
    assert p["threshold"]["key"] == "job_slow_factor" and p["threshold"]["value"] == 3.3      # visto 3x il p90, +10%


def test_real_problems_stop_the_proposal(db):
    _inc(db), _inc(db), _inc(db, outcome="risolto")
    assert "una volta però era un problema vero" in noise.proposals(db, Config())[0]["text"].lower()
    _inc(db, outcome="risolto")
    assert noise.proposals(db, Config()) == []


def test_case_survives_the_purge_of_the_alerts(db):
    _inc(db), _inc(db)
    db.execute("DELETE FROM anomalies")
    assert noise.proposals(db, Config())[0]["threshold"]["value"] == 3.3


def test_blocking_without_a_job_never_proposes_to_silence_everything(db):
    cfg = Config()
    for w in (40, 55):
        _inc(db, "blocking", {"head_session": 51 + w, "max_wait_s": w})
    p, = noise.proposals(db, cfg)
    assert p["silence"] is None and p["threshold"] == {**p["threshold"], "key": "blocking_warn_sec", "current": 30, "value": 65}
    _inc(db, "blocking", {"head_session": 9, "max_wait_s": 500})     # supererebbe la soglia critica: niente proposta
    assert noise.proposals(db, cfg) == []


def test_thresholds_stay_valid_and_reduce_alerts(db):
    from query_optimizer import config_store
    cfg = Config()
    vals = {"blocking": [40], "long_running": [61], "open_transaction": [31], "tempdb": [11000], "log_space": [88], "io_latency:write": [150], "io_latency:read": [60],
            "job_slow": [2.4], "job_regression": [40], "spike": [3.4], "memory_pressure": [250]}
    assert set(vals) == set(noise.THRESHOLDS)
    for k, v in vals.items():
        t = noise._threshold(k, v, cfg)
        config_store.validate({**cfg.__dict__, t["key"]: config_store.coerce(t["key"], t["value"])})
        assert t["value"] < t["current"] if k == "memory_pressure" else t["value"] > t["current"], (k, t)
        assert t["value"] <= min(v) if k == "memory_pressure" else t["value"] >= max(v), (k, t)
    assert noise._threshold("log_space", [94], cfg) is None and noise._threshold("log_space", [], cfg) is None


def test_noise_api_silence_threshold_dismiss(client):
    db = client.db
    a = _inc(db, outcome=None)
    _inc(db)
    r = client.post(f"/api/incidents/{a}/resolve", json={"outcome": "falso allarme", "cause": "", "action": ""}).json()
    assert r["noise"]["count"] == 2
    case = r["noise"]["case"]
    j = client.post("/api/noise", json={"case": case, "action": "silence"}).json()
    assert j["ok"] and db.is_silenced("job_slow", "Job ETL in corso", {}) and not db.is_silenced("job_slow", "Job X", {})
    assert client.get("/api/noise").json() == []
    client.delete(f"/api/silences/{j['silence_id']}")
    assert client.get("/api/noise").json() == []            # già deciso: torna solo con altri falsi allarmi
    time.sleep(0.01)
    _inc(db), _inc(db)
    j = client.post("/api/noise", json={"case": case, "action": "threshold"}).json()
    assert j["ok"] and client.cfg.job_slow_factor == 3.3
    assert json.loads(Path(client.cfg.config_path).read_text())["job_slow_factor"] == 3.3
    assert client.post("/api/noise", json={"case": case, "action": "dismiss"}).status_code == 404


def test_only_admin_changes_thresholds(client):
    from query_optimizer.users import allowed
    assert allowed("operator", "POST", "/api/noise") and not allowed("viewer", "POST", "/api/noise")
    src = (STATIC.parent / "v95api.py").read_text(encoding="utf-8")
    assert '"role", "admin") != "admin"' in src


# ------------------------------------------------------------------ mentre QOA era spento
def _run(db, i, job, start, dur, status=1, msg=""):
    db.execute("INSERT INTO job_runs(instance_id,job,run_start,run_end,dur_s,status,message) VALUES(?,?,?,?,?,?,?)", (i, job, start, start + dur, dur, status, msg))


def test_recap_content(db):
    t0, t1 = NOW - 10 * 3600, NOW - 60
    db.execute("INSERT INTO job_baselines(job,n,median_s) VALUES('LENTO',20,600)")
    _run(db, 1, "PRIMA", t0 - 9000, 60, 0)              # fuori dal periodo
    _run(db, 2, "ROTTO", t0 + 3600, 60, 0, "errore X")
    _run(db, 3, "RIPRESO", t0 + 3600, 60, 0)
    _run(db, 4, "RIPRESO", t0 + 7200, 60, 1)
    _run(db, 5, "LENTO", t0 + 100, 2400, 1)
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.123", time.gmtime(t0 + 500))
    db.execute("INSERT INTO deadlocks VALUES('k',?,?,'','a contro b')", (ts, NOW))
    r = offline.build(db, t0, t1, {"known": True, "enabled": ["D"], "rows": [{"db": "D", "obj": "usp_X", "query_id": 1, "execs": 2, "total_ms": 3e5, "max_ms": 2e5}]}, NOW)
    txt = " ".join(r["bullets"])
    assert r["level"] == "warn" and r["jobs_n"] == 4 and "Fallito e non ancora riuscito: ROTTO." in txt and "Fallito ma poi riuscito: RIPRESO." in txt
    assert "LENTO (40 min invece di 10 min)" in txt and "usp_X" in txt and "1 deadlock" in txt and "PRIMA" not in txt
    assert any("blocchi" in x for x in r["limits"]) and len(r["limits"]) == 1


def test_recap_says_what_it_cannot_know(db):
    q = lambda x: " ".join(offline.build(db, NOW - 7200, NOW, x, NOW)["limits"])  # noqa: E731
    assert "spento sui database" in q({"known": True, "enabled": [], "rows": []})
    assert "non ho potuto" in q(None) and "non ho potuto" in q({"known": False, "enabled": [], "rows": []})
    assert offline.build(db, NOW - 7200, NOW, None, NOW)["level"] == "ok"


def _coll(tmp_path, name="c.sqlite", **k):
    cfg = Config(demo=True, db_path=str(tmp_path / name), **k)
    d = Storage(cfg.db_path)
    return cfg, d


class FakePush:
    available = True

    def __init__(self):
        self.sent = []

    def notify_anomaly(self, *a):
        pass

    def _muted(self, s, k):
        return k in s

    def send(self, payload, only=None):
        self.sent.append((payload, only))


def test_collector_builds_one_recap_after_a_pause(tmp_path):
    cfg, d = _coll(tmp_path)
    t = time.time()
    c = Collector(cfg, d)
    c.tick(t - 8 * 3600)
    assert d.get_kv("offline_recap") is None and c._offline is None      # primo avvio di sempre: nessuna pausa
    c.tick(t - 8 * 3600 + 5)
    c2 = Collector(cfg, d)                 # riavvio dopo 8 ore
    c2.push = FakePush()
    c2.tick(t)
    c2.tick(t + 61)
    r = d.get_kv("offline_recap")
    assert r and abs(r["t0"] - (t - 8 * 3600 + 5)) < 1 and abs(r["t1"] - t) < 1 and r["queries"][0]["obj"] == "usp_CaricaFactVoucher"
    time.sleep(0.2)
    (p, only), = [x for x in c2.push.sent if x[0]["kind"] == "offline"]
    assert only([]) and not only(["offline"]) and p["murl"] == "/m/"
    offline.ack(d)
    c2.tick(t + 130)
    assert offline.current(d) is None


def test_recap_can_be_turned_off_and_short_pauses_are_ignored(tmp_path):
    t = time.time()
    for name, mins, gap, want in (("a", 0, 9999, False), ("b", 30, 20, False), ("c", 30, 31, True)):
        cfg, d = _coll(tmp_path, name, offline_recap_min=mins)
        c = Collector(cfg, d)
        c.tick(t - gap * 60)
        c.tick(t)
        c._offline_recap(t + 901)
        assert bool(d.get_kv("offline_recap")) is want, name


def test_recap_waits_for_the_job_history_but_not_forever(tmp_path):
    cfg, d = _coll(tmp_path)
    c = Collector(cfg, d)
    t = time.time()
    c._offline = {"t0": t - 9000, "t1": t, "since": t}
    c._jobhist_ts = t - 5
    c._offline_recap(t + 60)
    assert d.get_kv("offline_recap") is None
    c._offline_recap(t + 901)
    assert d.get_kv("offline_recap")


def test_querystore_window_reads_only_enabled_databases():
    class Cur:
        def __init__(self):
            self.sql = []

        def execute(self, s, *a):
            self.sql.append(s)
            self.description = [(x,) for x in ("query_id", "execs", "total_ms", "max_ms", "obj", "stmt")]

        def fetchall(self):
            return [(1, 2, 5000.0, 90000.0, None, "SELECT 1")]

    class Conn:
        cur = Cur()

        def cursor(self):
            return self.cur
    c = Conn()
    r = querystore.window(c, [{"db": "A]b", "query_store": True}, {"db": "B", "query_store": False}], 1000, 2000, now=5000)
    assert r["enabled"] == ["A]b"] and r["rows"][0]["db"] == "A]b" and c.cur.sql[0] == "USE [A]]b]"
    assert "DATEADD(second, -4000" in c.cur.sql[1] and "DATEADD(second, -3000" in c.cur.sql[1]


# ------------------------------------------------------------------ verifica delle correzioni
def _jobs(db, ts, before, after, fail_after=0):
    i = 1
    for k in range(6):
        _run(db, i, "ETL", ts - (k + 1) * 86400, before)
        i += 1
    for k in range(5):
        _run(db, i, "ETL", ts + k * 80000 + 100, after)
        i += 1
    for k in range(fail_after):
        _run(db, i, "ETL", ts + k * 70000 + 200, 5, 0)
        i += 1


@pytest.mark.parametrize("after,fails,want", [(400, 0, "migliorato"), (980, 0, "invariato"), (1500, 0, "peggiorato"), (400, 5, "peggiorato")])
def test_job_verdicts(db, after, fails, want):
    ts = NOW - 8 * 86400
    _jobs(db, ts, 1000, after, fails)
    aid = fixes.register(db, "nuovo indice", "index", "job", "ETL", 7, ts)
    done, = fixes.finish_due(db, NOW)
    assert done["id"] == aid and done["result"]["verdict"] == want and done["result"]["done"]
    assert fixes.finish_due(db, NOW) == [] and fixes.ready(db)[0]["id"] == aid
    if want == "migliorato":
        assert "Da 17 min a 7 min (-60%)" in done["result"]["text"] and done["result"]["saved_min_week"] == 50.0


def test_verdict_is_honest_when_data_is_missing(db):
    _run(db, 99, "NUOVO", NOW - 100, 10)
    a = {"target_kind": "job", "target": "NUOVO", "ts": NOW - 3600, "check_days": 7}
    assert fixes.measure(db, a, NOW)["verdict"] == "senza confronto"
    _jobs(db, NOW - 3600, 100, 50)
    r = fixes.measure(db, {**a, "target": "ETL"}, NOW)
    assert r["verdict"] == "in corso" and not r["done"]


def test_procedure_times_survive_counter_resets(db):
    ts = NOW - 4 * 86400
    def snap(t, ex, el):
        db.execute("INSERT INTO procstats VALUES(?,?,?,?,?,0,0)", (t, "DB.x", "usp", ex, el))
    snap(ts - 9000, 100, 100_000_000), snap(ts - 7000, 110, 120_000_000), snap(ts - 100, 5, 10_000_000)      # 2 s a chiamata, piano ricreato in mezzo
    snap(ts + 100, 6, 11_000_000), snap(ts + 9000, 26, 21_000_000)                                              # 0,5 s
    fixes.register(db, "riscritta", "proc", "proc", "DB.x.usp", 3, ts)
    r = fixes.finish_due(db, NOW)[0]["result"]
    assert r["before"] == {"n": 15, "failed": 0, "ms": 2000.0} and r["after"]["ms"] == 500.0 and r["verdict"] == "migliorato"


def test_fix_api_and_register_page(client):
    db = client.db
    _jobs(db, NOW - 2 * 86400, 1000, 500)
    bad = client.post("/api/fixes", json={"text": "x", "target_kind": "job", "target": "NON ESISTE"})
    assert bad.status_code == 400 and "Non conosco" in bad.json()["detail"]
    assert client.post("/api/fixes", json={"text": "x", "target_kind": "job", "target": "ETL", "ts": NOW + 9999}).status_code == 400
    assert client.post("/api/fixes", json={"text": "indice", "kind": "index", "target_kind": "job", "target": "ETL", "days": 7, "ts": NOW - 2 * 86400}).json()["ok"]
    client.post("/api/v7/changes", json={"text": "deploy generico", "kind": "deploy"})
    ch = client.get("/api/v7/changes").json()
    one = next(c for c in ch if c["text"] == "indice")
    assert one["target"] == "ETL" and one["verdict"] == "migliorato" and "provvisorio" in one["detail"] and not one["done"]
    assert next(c for c in ch if c["text"] == "deploy generico")["verdict"] == "dati insufficienti"
    assert "ETL" in client.get("/api/fixes/targets").json()["jobs"]


# ------------------------------------------------------------------ tre cose della settimana
def test_week_is_sorted_by_minutes_and_hides(db, monkeypatch):
    from query_optimizer import job_analysis
    rec = lambda j, k, m, s="warning": {"job": j, "kind": k, "severity": s, "title": "Titolo", "why": "w", "action": "a", "saving_min_week": m, "evidence": {}, "sql": None}  # noqa: E731
    monkeypatch.setattr(job_analysis, "recommendations", lambda d, n: {"items": [rec("A", "contention", 90), rec("A", "regression", 50), rec("B", "blocker", None), rec("C", "wait", None, "info")]})
    db.set_kv("querystore", querystore.demo())
    week._cache.clear()
    w = week.top(db)
    assert [i["target"] for i in w["items"]] == ["A", "Amilon_DW_v4_0.usp_CaricaFactVoucher", "B"]        # un solo punto per job
    assert w["items"][1]["min_week"] == 37.8 and "@plan_id = 640" in w["items"][1]["sql"]                  # (412-88) s x 14 / 2 settimane
    assert w["items"][2]["min_week"] is None
    week.hide(db, w["items"][0]["key"], "fatto")
    assert "A" not in [i["target"] for i in week.top(db)["items"]]
    week.restore(db)
    assert week.top(db)["items"][0]["target"] == "A"


def test_today_and_phone_carry_the_same_cards(client):
    client.collector.tick()
    t = client.get("/api/today").json()
    m = client.get("/api/mobile/summary").json()
    assert set(t) == {"recap", "week", "noise", "fixes"} and all(m[k] == t[k] for k in t)


# ------------------------------------------------------------------ guida
def test_guide_points_to_things_that_exist(client):
    v7 = (STATIC / "v7.js").read_text(encoding="utf-8")
    pages = {g["id"] for g in settings_schema.GROUPS} | set(settings_schema.PAGES)
    ids = [i["id"] for i in guide.ITEMS]
    assert len(ids) == len(set(ids)) >= 20
    for i in client.get("/api/guide").json()["items"]:
        o = i["open"]
        assert i["group"] in guide.GROUPS and i["steps"] and len(o) in (1, 2), i["id"]
        if "page" in o:
            assert o["page"] in pages and ("key" not in o or settings_schema.FIELDS[o["key"]]["group"] == o["page"]), i["id"]
        elif "tab" in o:
            assert f"'{o['tab']}'" in v7, i["id"]
        elif "url" in o:
            assert client.get(o["url"].split("#")[0]).status_code == 200, i["id"]
        else:
            assert o["act"] in ("push", "bell")


def test_guide_state_follows_the_settings(client):
    on = lambda k: next(i for i in client.get("/api/guide").json()["items"] if i["id"] == k)["on"]  # noqa: E731
    assert on("kill") is False and on("thresholds") is None
    client.put("/api/settings", json={"allow_kill": True})
    assert on("kill") is True
    assert "hooks.slack" not in client.get("/api/guide").text


def test_alert_texts_have_no_english_left():
    src = (STATIC.parent / "collector.py").read_text(encoding="utf-8")
    assert "already seen" not in src and "top readers" not in src


def test_ui_is_wired():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "/static/v95.js" in html and 'id="hmToday"' in html and 'id="guideBtn"' in html
    js = (STATIC / "v95.js").read_text(encoding="utf-8")
    assert "confirm(" not in js and "prompt(" not in js.replace("qoaPrompt(", "")


def test_power_bi_part_of_the_recap(db):
    from query_optimizer.pbi.store import PbiStore
    st = PbiStore(db)
    for d in ("A", "B"):
        st.upsert_dataset({"id": d, "name": "Dataset " + d}, "w", "W", True)
    def ref(d, rid, h, status):
        db.execute("INSERT INTO pbi_refreshes(dataset_id,request_id,start_ts,end_ts,status) VALUES(?,?,?,?,?)", (d, rid, NOW - h * 3600, NOW - h * 3600 + 60, status))
    ref("A", "1", 5, "Failed"), ref("B", "2", 5, "Failed"), ref("B", "3", 4, "Completed"), ref("A", "0", 30, "Failed")
    r = offline.build(db, NOW - 8 * 3600, NOW, None, NOW, jobs_ok=False)
    assert r["bullets"] == ["Power BI: refresh fallito e non ancora riuscito per Dataset A; fallito ma poi riuscito per Dataset B."] and r["level"] == "warn"
    assert len(r["pbi"]["failed"]) == 2 and any("storico dei job" in x for x in r["limits"])


def test_cert_with_long_computer_name(tmp_path, monkeypatch):
    """Il CN di un certificato non può superare 64 caratteri: i nomi di dominio lunghi facevano fallire la creazione."""
    import make_cert
    long = "pc-" + "x" * 50 + ".reparto.azienda.example"
    monkeypatch.setattr(make_cert.socket, "gethostname", lambda: long)
    monkeypatch.setattr(make_cert.socket, "getfqdn", lambda: long)
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    assert len(long) > 64 and long in make_cert.local_names()[0]
    make_cert.make(tmp_path, [long])
    crt = next(x509.load_pem_x509_certificate(f.read_bytes()) for f in tmp_path.rglob("*.crt") if "ca" not in f.name.lower())
    assert len(crt.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value) == 64
    assert long in crt.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)


def test_claude_cmd_gets_instructions_from_stdin(tmp_path, monkeypatch):
    """claude.cmd (npm su Windows): le istruzioni contengono < e |, che cmd.exe interpreterebbe."""
    from query_optimizer import analyzer as A
    seen = {}

    def run(cmd, input=None, **kw):
        seen.update(cmd=cmd, input=input)
        return type("R", (), {"returncode": 0, "stdout": '{"result": "ok", "is_error": false}', "stderr": ""})()
    monkeypatch.setattr(A.subprocess, "run", run)
    db = Storage(str(tmp_path / "t.sqlite"))
    for name, inline in (("claude.cmd", False), ("claude.exe", True)):
        exe = tmp_path / name
        exe.write_text("")
        cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="cli", claude_cli_path=str(exe))
        A.ClaudeAnalyzer(cfg, db)._run_cli("domanda")
        assert (A.SYSTEM in seen["cmd"]) is inline and (A.SYSTEM in seen["input"]) is not inline
        assert seen["input"].endswith("domanda")


def test_startup_survives_missing_run_key(monkeypatch):
    """Profilo Windows nuovo: la chiave Run non c'è. Leggerla non deve dare errore (chiudeva l'icona e il monitor)."""
    import sys
    import types
    import qoa_exe
    keys = {}

    class Key(dict):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def open_key(root, name, *a):
        if name not in keys:
            raise FileNotFoundError(2, name)
        return keys[name]

    def query(k, name):
        if name not in k:
            raise FileNotFoundError(2, name)
        return k[name], 1
    monkeypatch.setitem(sys.modules, "winreg", types.SimpleNamespace(
        HKEY_CURRENT_USER=1, KEY_READ=1, KEY_SET_VALUE=2, REG_SZ=1, OpenKey=open_key, QueryValueEx=query,
        CreateKeyEx=lambda root, name, *a: keys.setdefault(name, Key()),
        SetValueEx=lambda k, name, r, t, v: k.__setitem__(name, v), DeleteValue=lambda k, name: k.pop(name)))
    monkeypatch.setattr(qoa_exe, "os", types.SimpleNamespace(name="nt"))
    assert qoa_exe._startup(None) is False
    assert qoa_exe._startup(True) is True and qoa_exe._startup(None) is True
    qoa_exe._startup(False)
    assert qoa_exe._startup(None) is False
