"""v8.5: QOA.exe, punto d'ingresso unico."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_self_cmd_and_root():
    from query_optimizer import frozen
    assert not frozen.FROZEN
    assert frozen.self_cmd("run", "--demo")[-2:] == ["run", "--demo"]
    assert frozen.app_dir() == ROOT


def test_entrypoint_version_and_help():
    from query_optimizer import __version__
    r = subprocess.run([sys.executable, "-I", "-X", "utf8", str(ROOT / "qoa_exe.py"), "version"], capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
    assert r.stdout.strip() == __version__
    r = subprocess.run([sys.executable, "-I", "-X", "utf8", str(ROOT / "qoa_exe.py"), "help"], capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
    assert "QOA.exe password" in r.stdout and "mcp" in r.stdout


def test_updater_refuses_when_frozen(monkeypatch, tmp_path):
    from query_optimizer import frozen, updater
    monkeypatch.setattr(frozen, "FROZEN", True)
    with pytest.raises(updater.UpdateError):
        updater.apply(tmp_path, b"x")


def test_mcp_command_when_frozen(monkeypatch):
    from query_optimizer import frozen
    from query_optimizer.analyzer import ClaudeAnalyzer as Analyzer
    monkeypatch.setattr(frozen, "FROZEN", True)
    cmd, env = Analyzer.mcp_command(type("A", (), {"cfg": type("C", (), {"config_path": "x.json"})(), "mcp_python": lambda s: sys.executable})())
    assert cmd == [sys.executable, "mcp"] and env["QOA_CONFIG"]


def test_build_script_lists_static_and_entry():
    s = (ROOT / "build_exe.py").read_text(encoding="utf-8")
    assert "qoa_exe.py" in s and "query_optimizer/static" in s and "--onefile" in s


def test_expired_session_is_reported_not_connected(tmp_path):
    """Account in cache ma rinnovo silenzioso fallito: lo stato deve dire «scaduta», non «connesso»."""
    from query_optimizer.config import Config
    from query_optimizer.pbi import auth as A

    class App:
        def get_accounts(self): return [{"username": "a@b.c"}]
        def acquire_token_silent(self, scopes, account=None): return {"error": "invalid_grant", "error_description": "AADSTS70043: token scaduto\nTrace"}

    cfg = Config(); cfg.pbi_client_id = "x" * 8; cfg.pbi_tenant_id = "t"
    import threading
    a = object.__new__(A.DelegatedAuth)
    a._app, a._lock, a.flow, a.flow_error, a.last_error = App(), threading.Lock(), None, None, None
    a._cache = type("C", (), {"has_state_changed": False})()
    a.cache_file = tmp_path / "c.json"
    cache = {"key": ("del", "t", cfg.pbi_client_id), "auth": a, "client": object()}
    client, st = A.make_client(cfg, tmp_path, cache)
    assert client is None and not st["ok"] and st["expired"] and "AADSTS70043" in st["why"]


def test_monitor_dies_with_its_parent(tmp_path):
    """Il figlio con QOA_PARENT_PID esce quando il genitore sparisce."""
    import time
    child_py = tmp_path / "child.py"
    child_py.write_text(f"import sys,time\nsys.path.insert(0, {str(ROOT)!r})\nfrom query_optimizer.frozen import die_with_parent\ndie_with_parent(0.2)\ntime.sleep(60)\n")
    parent_py = tmp_path / "parent.py"
    parent_py.write_text(f"import os,subprocess,sys,time\nc=subprocess.Popen([sys.executable,{str(child_py)!r}],env={{**os.environ,'QOA_PARENT_PID':str(os.getpid())}})\nprint(c.pid,flush=True)\ntime.sleep(1)\n")
    p = subprocess.Popen([sys.executable, str(parent_py)], stdout=subprocess.PIPE, text=True)
    child = int(p.stdout.readline())
    p.wait()
    from query_optimizer.frozen import pid_alive
    for _ in range(40):
        if not pid_alive(child):
            break
        time.sleep(0.2)
    assert not pid_alive(child)


def test_installer_files():
    iss = (ROOT / "installer" / "QOA.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss and "QOA.exe" in iss and "uninsneveruninstall" in iss
    wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    assert "windows-latest" in wf and "build_exe.py --installer" in wf
    assert "--installer" in (ROOT / "build_exe.py").read_text(encoding="utf-8")
