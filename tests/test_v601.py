import io
import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from query_optimizer import auth as A, fleet, plans, updater, users as U
from query_optimizer.app import create_app
from query_optimizer.config import Config
from query_optimizer.storage import Storage


# ---------------------------------------------------------------- plans and indexes
def test_index_analysis_unused_redundant_and_uptime_guard():
    rows = [{"db": "D", "tbl": "dbo.T", "idx": "ix_a", "index_id": 5, "size_mb": 100.0, "reads": 0, "updates": 9, "keycols": "A", "is_unique": 0, "is_primary_key": 0},
            {"db": "D", "tbl": "dbo.T", "idx": "ix_ab", "index_id": 6, "size_mb": 200.0, "reads": 50, "updates": 9, "keycols": "A,B", "is_unique": 0, "is_primary_key": 0},
            {"db": "D", "tbl": "dbo.T", "idx": "ix_u", "index_id": 7, "size_mb": 50.0, "reads": 0, "updates": 9, "keycols": "C", "is_unique": 1, "is_primary_key": 0}]
    r = plans.analyze_indexes(rows, 30.0)
    assert [x["idx"] for x in r["unused"]] == ["ix_a"]               # unique index never proposed
    assert r["redundant"][0]["idx"] == "ix_a" and r["redundant"][0]["covered_by"] == "ix_ab" and "DROP INDEX [ix_a]" in r["redundant"][0]["script"]
    assert plans.analyze_indexes(rows, 2.0)["unused"] == []           # counters too young: no verdict
    assert not plans.analyze_indexes(rows, None)["reliable"]


def test_plan_diff_readable():
    xml = ('<ShowPlanXML xmlns="http://schemas.microsoft.com/sqlserver/2004/07/showplan"><BatchSequence><Batch><Statements><StmtSimple StatementText="s" StatementSubTreeCost="900">'
           '<QueryPlan DegreeOfParallelism="1"><RelOp NodeId="0" PhysicalOp="Clustered Index Scan" EstimatedTotalSubtreeCost="800" EstimateRows="10"><IndexScan><Object Table="[T]" Index="[PK]"/></IndexScan></RelOp>'
           '</QueryPlan></StmtSimple></Statements></Batch></BatchSequence></ShowPlanXML>')
    best = xml.replace("Clustered Index Scan", "Index Seek").replace('DegreeOfParallelism="1"', 'DegreeOfParallelism="8"').replace("900", "300")
    d = plans.diff_plans(xml, best)
    assert any("scansioni complete" in n for n in d["notes"]) and any("DOP 1" in n for n in d["notes"])


# ---------------------------------------------------------------- roles
def test_required_role_matrix():
    assert U.required_role("GET", "/api/status") == "viewer"
    assert U.required_role("POST", "/api/whatif") == "viewer"
    assert U.required_role("POST", "/api/actions/confirm") == "operator"
    assert U.required_role("POST", "/api/incidents/3/diagnose") == "operator"
    assert U.required_role("PUT", "/api/settings") == "admin"
    assert U.required_role("GET", "/api/users") == "admin"
    assert U.required_role("POST", "/api/archive/migrate") == "admin"
    assert U.required_role("POST", "/api/update") == "admin"
    assert U.allowed("operator", "POST", "/api/kill/confirm") and not U.allowed("viewer", "POST", "/api/kill/confirm") and not U.allowed("operator", "PUT", "/api/settings")


def test_ldap_role_from_groups_highest_wins_and_denial():
    cfg = Config(auth_ldap_server="ldaps://dc", auth_ldap_domain="ECRM", auth_ldap_groups={"admin": ["QOA-Admins"], "viewer": ["BI"]})

    def conn_for(groups):
        class Ent: pass
        class Mem:
            def __init__(s, v): s.values = v
        e = Ent(); e.memberOf = Mem([f"CN={g},OU=G,DC=ecrm,DC=local" for g in groups])
        class C:
            entries = [e]
            def search(s, *a, **k): s.q = (a, k)
            def unbind(s): pass
        return lambda server, bind, pw, tls: C()
    assert U.ldap_authenticate(cfg, "ECRM\\mario", "pw", conn_for(["BI", "qoa-admins"]))[0] == "admin"
    assert U.ldap_authenticate(cfg, "mario", "pw", conn_for(["Altro"]))[0] is None
    cfg.auth_ldap_default_role = "viewer"
    assert U.ldap_authenticate(cfg, "mario", "pw", conn_for(["Altro"]))[0] == "viewer"

    def bad(*a): raise RuntimeError("invalid credentials secretpw")
    role, why = U.ldap_authenticate(cfg, "mario", "secretpw", bad)
    assert role is None and "secretpw" not in why
    assert U.ldap_authenticate(cfg, "mario", "", conn_for([]))[0] is None       # empty password never binds (anonymous bind)


@pytest.fixture
def env(tmp_path):
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", auth_password="shared-pass-1")
    app = create_app(cfg, start_collector=False)
    return cfg, app, Storage(cfg.db_path)


def login(app, user, pw):
    c = TestClient(app, follow_redirects=False)
    r = c.post("/login", content=f"username={user}&password={pw}", headers={"Content-Type": "application/x-www-form-urlencoded"})
    return c, r


def test_users_login_roles_and_audit_actor(env):
    cfg, app, db = env
    admin, r = login(app, "", "shared-pass-1")
    assert r.status_code == 303 and admin.get("/api/me").json()["role"] == "admin"
    assert admin.post("/api/users", json={"username": "anna", "password": "password-anna", "role": "viewer"}).status_code == 200
    assert admin.post("/api/users", json={"username": "olga", "password": "password-olga", "role": "operator"}).status_code == 200
    assert admin.post("/api/users", json={"username": "x", "password": "short", "role": "viewer"}).status_code == 400
    v, r = login(app, "anna", "password-anna")
    assert r.status_code == 303 and v.get("/api/me").json() == {"user": "anna", "role": "viewer", "auth": True, "ldap": False, "sso": False}
    assert v.get("/api/status").status_code == 200
    assert v.post("/api/annotations", json={"text": "x", "kind": "note"}).status_code == 403
    assert v.get("/api/users").status_code == 403 and v.put("/api/settings", json={"poll_interval_sec": 5}).status_code == 403
    o, _ = login(app, "olga", "password-olga")
    assert o.put("/api/settings", json={"poll_interval_sec": 5}).status_code == 403
    assert o.post("/api/annotations", json={"text": "nota di olga", "kind": "note"}).status_code == 200
    # the audited actor is the logged-in person
    o.post("/api/incidents/9999/diagnose")      # 404 but nothing audited; use a real audited call:
    admin.put("/api/users/anna", json={"role": "operator"})
    assert any(a["actor"] == "dashboard" or a["actor"] for a in db.query("SELECT actor FROM audit"))
    assert login(app, "anna", "wrong")[1].status_code == 401
    # role change applies without a new login; disabling cuts access at once
    assert v.get("/api/me").json()["role"] == "operator"
    admin.put("/api/users/anna", json={"disabled": True})
    assert v.get("/api/status").status_code == 401
    assert admin.put("/api/users/dashboard", json={"disabled": True}).status_code == 404
    # shared password still works, token role applies
    cfg.auth_token, cfg.auth_token_role = "tok", "viewer"
    app.state.auth.reload()
    t = TestClient(app)
    assert t.get("/api/status", headers={"Authorization": "Bearer tok"}).status_code == 200
    assert t.post("/api/annotations", json={"text": "x"}, headers={"Authorization": "Bearer tok"}).status_code == 403


def test_actor_in_audit_is_the_user(env):
    cfg, app, db = env
    admin, _ = login(app, "", "shared-pass-1")
    admin.post("/api/users", json={"username": "olga", "password": "password-olga", "role": "operator"})
    o, _ = login(app, "olga", "password-olga")
    aid = db.add_anomaly("x", "warning", "k", "m", {})
    o.post("/api/silences", json={"kind": "x", "match": "", "hours": 1})
    assert db.query("SELECT actor FROM audit WHERE action='silence_added'")[0]["actor"] == "olga"
    actors = admin.get("/api/audit/actors").json()
    assert any(a["actor"] == "olga" for a in actors)
    assert admin.get("/api/audit?actor=olga").json()


def test_trusted_header_only_from_trusted_proxy(env):
    cfg, app, db = env
    cfg.auth_trusted_header, cfg.auth_trusted_proxies = "X-Remote-User", ["testclient"]
    app.state.auth.reload()
    c = TestClient(app)
    r = c.get("/api/me", headers={"X-Remote-User": "ECRM\\mario"})
    assert r.status_code == 200 and r.json()["user"] == "ECRM\\mario" and r.json()["role"] == "viewer"
    cfg.auth_trusted_proxies = ["10.9.9.9"]
    assert TestClient(app).get("/api/me", headers={"X-Remote-User": "root"}).status_code == 401      # header spoofed from elsewhere


def test_settings_validation_for_ad(env):
    cfg, app, db = env
    admin, _ = login(app, "", "shared-pass-1")
    assert admin.put("/api/settings", json={"auth_ldap_server": "dc01"}).status_code == 400
    assert admin.put("/api/settings", json={"auth_ldap_groups": {"boss": ["x"]}}).status_code == 400
    assert admin.put("/api/settings", json={"auth_ldap_server": "ldaps://dc01", "auth_ldap_groups": {"admin": ["QOA-Admins"]}}).status_code == 200


# ---------------------------------------------------------------- fleet
def test_fleet_collect_and_token_not_leaked(tmp_path):
    cfg = Config(peers=[{"name": "DWH", "url": "http://dwh:8766", "token": "TOKSECRET"}, {"name": "Bad", "url": "ftp://x"}])
    seen = []

    def getter(url, token, timeout):
        seen.append((url, token))
        if url.endswith("/api/health"):
            return {"version": "6.0.1", "collector_age_sec": 3}
        if url.endswith("/summary"):
            return {"level": "warn", "headline": "1 cosa", "items": [{"level": "warn", "text": "x", "target": "rt"}]}
        return [{"id": 1, "title": "t", "severity": "critical", "last_ts": 1, "status": "open"}, {"id": 2, "title": "old", "severity": "info", "last_ts": 1, "status": "closed"}]
    local = {"name": "L", "local": True, "ok": True}
    fleet._cache["data"] = None
    out = fleet.collect(cfg, local, getter=getter, use_cache=False)
    s = out["servers"]
    assert s[0]["local"] and s[1]["ok"] and s[1]["incidents"] == [{"id": 1, "title": "t", "severity": "critical", "last_ts": 1}] and not s[2]["ok"]
    assert all(t == "TOKSECRET" for _, t in seen) and "TOKSECRET" not in json.dumps(out)


def test_fleet_endpoint_and_status_hides_token(tmp_path):
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", peers=[{"name": "P", "url": "http://127.0.0.1:1", "token": "TOKSECRET"}])
    c = TestClient(create_app(cfg, start_collector=False))
    j = c.get("/api/fleet").json()
    assert j["servers"][0]["local"] and not j["servers"][1]["ok"]
    assert "TOKSECRET" not in c.get("/api/status").text and "TOKSECRET" not in json.dumps(j)


# ---------------------------------------------------------------- updates and rollback
def make_root(tmp_path, version="1.0.0"):
    root = tmp_path / "inst"
    (root / "query_optimizer").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "query_optimizer" / "__init__.py").write_text(f'__version__ = "{version}"\n')
    for n in ("app.py", "collector.py"):
        (root / "query_optimizer" / n).write_text("X = 1\n")
    (root / "query_optimizer" / "old_module.py").write_text("OLD = 1\n")
    (root / "config.json").write_text('{"server": "KEEP"}')
    (root / "data" / "monitor.sqlite").write_text("db")
    return root


def make_zip(version, extra=None, prefix="qoa/"):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(prefix + "query_optimizer/__init__.py", f'__version__ = "{version}"\n')
        z.writestr(prefix + "query_optimizer/app.py", f"X = '{version}'\n")
        z.writestr(prefix + "query_optimizer/collector.py", "X = 2\n")
        z.writestr(prefix + "config.json", '{"server": "OVERWRITE"}')
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return b.getvalue()


def test_update_keeps_config_data_removes_stale_and_backs_up(tmp_path):
    root = make_root(tmp_path)
    r = updater.apply(root, make_zip("1.1.0"), check=lambda r: (True, ""))
    assert r["ok"] and r["to"] == "1.1.0" and updater.read_version(root) == "1.1.0"
    assert json.loads((root / "config.json").read_text())["server"] == "KEEP" and (root / "data" / "monitor.sqlite").exists()
    assert not (root / "query_optimizer" / "old_module.py").exists()
    bs = updater.list_backups(root)
    assert len(bs) == 1 and bs[0]["version"] == "1.0.0"
    back = updater.rollback(root)
    assert back["to"] == "1.0.0" and (root / "query_optimizer" / "old_module.py").exists()


def test_update_failed_smoke_rolls_back_automatically(tmp_path):
    root = make_root(tmp_path)
    r = updater.apply(root, make_zip("1.1.0"), check=lambda r: (False, "ImportError: boom"))
    assert not r["ok"] and r["rolled_back"] and updater.read_version(root) == "1.0.0" and (root / "query_optimizer" / "old_module.py").exists()


def test_update_refuses_old_bad_and_unsafe_zips(tmp_path):
    root = make_root(tmp_path)
    with pytest.raises(updater.UpdateError):
        updater.apply(root, make_zip("1.0.0"), check=lambda r: (True, ""))       # not newer
    assert updater.apply(root, make_zip("1.0.0"), force=True, check=lambda r: (True, ""))["ok"]
    with pytest.raises(updater.UpdateError):
        updater.inspect_zip(b"not a zip")
    with pytest.raises(updater.UpdateError):
        updater.inspect_zip(make_zip("2.0.0", {"qoa/../../evil.py": "x"}))
    with pytest.raises(updater.UpdateError):
        updater.inspect_zip(make_zip("2.0.0", {"/abs.py": "x"}))
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("readme.txt", "hi")
    with pytest.raises(updater.UpdateError):
        updater.inspect_zip(b.getvalue())


def test_smoke_check_real_import_catches_broken_code(tmp_path):
    root = make_root(tmp_path)
    assert updater.smoke(root)[0]                   # importable fake package
    z = make_zip("1.1.0", {"qoa/query_optimizer/app.py": "import module_that_does_not_exist_zz\n"})
    r = updater.apply(root, z)                      # default check really imports the new code: fails, so it rolls back
    assert not r["ok"] and r["rolled_back"] and "module_that_does_not_exist_zz" in r["error"] and updater.read_version(root) == "1.0.0"


def test_update_endpoints_need_admin_and_work(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    import query_optimizer.app as appmod
    monkeypatch.setattr(appmod, "ROOT", root)
    monkeypatch.setattr(updater, "smoke", lambda r, timeout=90: (True, ""))
    monkeypatch.setattr(updater, "apply", lambda r, d, force=False, with_db=False, check=None, _f=updater.apply: _f(r, d, force, with_db, check=lambda x: (True, "")))
    cfg = Config(demo=True, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", auth_password="shared-pass-1")
    app = create_app(cfg, start_collector=False)
    admin, _ = login(app, "", "shared-pass-1")
    admin.post("/api/users", json={"username": "olga", "password": "password-olga", "role": "operator"})
    o, _ = login(app, "olga", "password-olga")
    assert o.post("/api/update", content=make_zip("1.2.0")).status_code == 403
    r = admin.post("/api/update", content=make_zip("1.2.0"))
    assert r.status_code == 200 and r.json()["ok"] and r.json()["to"] == "1.2.0"
    assert admin.post("/api/update", content=b"junk").status_code == 400
    assert admin.get("/api/update/backups").json()["backups"]
    assert admin.post("/api/update/rollback", json={}).json()["to"] == "1.0.0"


def test_installer_check_and_unpack(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("qoa_install", Path(__file__).resolve().parent.parent / "install.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    assert any(n.startswith("Python") and ok for n, ok, _ in m.checks())
    z = tmp_path / "r.zip"; z.write_bytes(make_zip("3.0.0", {"qoa/requirements.txt": "fastapi\n"}))
    target = tmp_path / "dest"
    (target).mkdir(); (target / "config.json").write_text('{"server": "MINE"}')
    m.unpack(z, target)
    assert (target / "query_optimizer" / "__init__.py").exists() and json.loads((target / "config.json").read_text())["server"] == "MINE"
    assert m.main(["--check"]) == 0
