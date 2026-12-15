"""v8.7: installer guidato, segreti cifrati, rotazione log, più istanze, aggiornamento con ripristino."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_secretbox_roundtrip_with_fake_dpapi(monkeypatch, tmp_path):
    from query_optimizer import config_store as cs, secretbox as sb
    monkeypatch.setattr(sb, "available", lambda: True)
    monkeypatch.setattr(sb, "_call", lambda fn, data: data[::-1])          # «cifratura» finta ma reversibile
    p = tmp_path / "config.json"
    cs.save({"smtp_password": "segreta", "server": "S1"}, p)
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw["smtp_password"].startswith("dpapi:") and raw["server"] == "S1"     # su disco cifrato, il resto in chiaro
    assert cs.read_raw(p)["smtp_password"] == "segreta"
    from query_optimizer.config import load_config
    assert load_config(str(p)).smtp_password == "segreta"


def test_secretbox_plain_values_and_other_os(monkeypatch):
    from query_optimizer import secretbox as sb
    monkeypatch.setattr(sb, "available", lambda: False)
    assert sb.protect("x") == "x" and sb.unprotect("x") == "x"
    assert sb.unprotect("dpapi:AAAA") == ""                # non decifrabile qui: vuoto, non crash


def test_rotate_log(tmp_path):
    from query_optimizer.frozen import rotate_log
    f = tmp_path / "monitor.out.log"
    for i in range(4):
        f.write_bytes(b"x" * 20)
        rotate_log(f, max_bytes=10, keep=3)
    assert not f.exists() and (tmp_path / "monitor.out.log.1").exists() and (tmp_path / "monitor.out.log.3").exists()
    assert not (tmp_path / "monitor.out.log.4").exists()


def _run(args, tmp_path, **env):
    e = {**os.environ, "QOA_CONFIG": str(tmp_path / "config.json"), **env}
    return subprocess.run([sys.executable, "-I", str(ROOT / "qoa_exe.py"), *args], capture_output=True, text=True, cwd=ROOT, env=e, timeout=60)


def test_configure_from_installer(tmp_path):
    f = tmp_path / "setup.json"
    f.write_text(json.dumps({"server": "SRV1", "port": 8799, "password": "password123", "phone": False, "pbi_client_id": "cid"}), encoding="utf-8")
    r = _run(["configure", str(f)], tmp_path)
    assert r.returncode == 0, r.stderr
    assert not f.exists()                                   # il file con la password viene cancellato
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert cfg["server"] == "SRV1" and cfg["port"] == 8799 and cfg["pbi_enabled"] and cfg["auth_password_hash"] and "password123" not in json.dumps(cfg)


def test_multi_without_servers_json(tmp_path):
    r = _run(["multi", str(tmp_path / "nope.json")], tmp_path)
    assert r.returncode == 1 and "servers" in r.stdout


def test_guard_records_failure(tmp_path, monkeypatch):
    from query_optimizer import selfupdate as su
    monkeypatch.setattr(su, "_wait_version", lambda exp, s: (False, "8.0.0"))
    monkeypatch.setattr(su, "_restart", lambda root: None)
    (tmp_path / "data" / "updates").mkdir(parents=True)
    (tmp_path / "data" / "updates" / "QOA.prev.exe").write_bytes(b"old")
    (tmp_path / "data" / "updates" / "setup.log").write_text("errore X", encoding="utf-8")
    r = su.guard(999999, "9.9.9", str(tmp_path), "8.7.0", wait_setup=1, wait_start=1)
    assert not r["ok"] and r["restored"] and (tmp_path / "QOA.exe").read_bytes() == b"old" and "errore X" in r["log"]
    st = json.loads((tmp_path / "data" / "update_state.json").read_text(encoding="utf-8"))
    assert st["last_result"]["version"] == "9.9.9"


def test_installer_has_wizard_and_options():
    iss = (ROOT / "installer" / "QOA.iss").read_text(encoding="utf-8")
    for k in ("CreateInputQueryPage", "OdbcMissing", "IACCEPTMSODBCSQLLICENSETERMS", "advfirewall", "service install", "configure", "DelTree"):
        assert k in iss, k
    wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    assert "QOA.exe\n" not in wf.split("Release con i file")[1]          # nella Release solo il Setup
