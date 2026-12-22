"""v9.2.1: aggiornamento che parte davvero (ambiente pulito) e più veloce (chiude QOA prima, Setup già scaricato)."""
import hashlib
import json
from pathlib import Path

from query_optimizer import frozen
from query_optimizer import selfupdate as su

ROOT = Path(__file__).resolve().parents[1]


def test_clean_env_drops_pyinstaller_and_parent_vars():
    env = frozen.clean_env({"PATH": "x", "_PYI_APPLICATION_HOME_DIR": "C:\\Temp\\_MEI1", "_PYI_ARCHIVE_FILE": "QOA.exe",
                            "_PYI_PARENT_PROCESS_LEVEL": "1", "_MEIPASS2": "old", "QOA_PARENT_PID": "12", "QOA_SUPERVISED": "1"})
    assert env == {"PATH": "x", "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def test_install_and_restart_use_clean_env():
    src = (ROOT / "query_optimizer" / "selfupdate.py").read_text(encoding="utf-8")
    inst = src[src.index("def install("):]
    assert '"update-run"' in inst and "env=clean_env()" in inst
    rs = src[src.index("def _restart("):src.index("def _load_at(")]
    assert "env=clean_env()" in rs
    ru = src[src.index("def run_update("):src.index("def guard(")]
    assert "_stop_qoa(" in ru and ru.index("_stop_qoa(") < ru.index("subprocess.run([setup")   # QOA chiuso PRIMA del Setup
    assert "env=clean_env()" in ru
    assert '"update-run"' in (ROOT / "qoa_exe.py").read_text(encoding="utf-8")


def _fake_root(tmp_path):
    (tmp_path / "data" / "updates").mkdir(parents=True)
    (tmp_path / "data" / "updates" / "QOA.prev.exe").write_bytes(b"old")
    (tmp_path / "QOA.exe").write_bytes(b"new")
    return tmp_path


def test_run_update_ok(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    calls = []
    monkeypatch.setattr(su.subprocess, "run", lambda cmd, **kw: (calls.append((cmd, kw)), type("R", (), {"returncode": 0, "stdout": ""})())[1])
    monkeypatch.setattr(su, "_wait_version", lambda exp, sec: (True, exp))
    r = su.run_update("C:/x/QOA-Setup-9.3.0.exe", "9.3.0", str(root), "9.2.1")
    assert r["ok"] and r["setup_rc"] == 0 and "t_start" in r
    setup_cmd, kw = calls[-1]
    assert "/VERYSILENT" in setup_cmd and kw["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert json.loads((root / "data" / "update_state.json").read_text())["last_result"]["ok"]
    log = (root / "data" / "updates" / "update.log").read_text(encoding="utf-8")
    assert "Setup finito" in log and "pronta" in log


def test_run_update_failed_setup_restores_at_once(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    monkeypatch.setattr(su.subprocess, "run", lambda cmd, **kw: type("R", (), {"returncode": 2, "stdout": ""})())
    waited = []
    monkeypatch.setattr(su, "_wait_version", lambda exp, sec: (waited.append(sec), (False, ""))[1])
    monkeypatch.setattr(su, "_restart", lambda rootp: None)
    r = su.run_update("setup.exe", "9.3.0", str(root), "9.2.1")
    assert not r["ok"] and r["restored"] and waited == []          # Setup fallito: niente attesa di 3 minuti
    assert (root / "QOA.exe").read_bytes() == b"old"


def test_download_reuses_verified_file(tmp_path, monkeypatch):
    data = b"setup-bytes"
    asset = {"name": "QOA-Setup-9.3.0.exe", "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "api_url": "x"}
    (tmp_path / asset["name"]).write_bytes(data)
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("non deve riscaricare")))
    assert su.download(None, asset, tmp_path) == tmp_path / asset["name"]
    assert not (tmp_path / "download.lock").exists()
    (tmp_path / asset["name"]).write_bytes(b"corrotto!!!")          # stessa lunghezza, firma diversa: va riscaricato
    assert not su._ready(tmp_path / asset["name"], asset)


def test_run_update_broken_exe_is_rolled_back(tmp_path, monkeypatch):
    """v9.5: se la nuova QOA.exe non si può nemmeno avviare il guardiano non deve fermarsi: rimette la precedente."""
    root = _fake_root(tmp_path)
    monkeypatch.setattr(su.subprocess, "run", lambda cmd, **kw: type("R", (), {"returncode": 0, "stdout": ""})())
    monkeypatch.setattr(su, "_wait_version", lambda exp, sec: (False, ""))
    monkeypatch.setattr(su, "_stop_qoa", lambda rootp: None)
    monkeypatch.setattr(su, "_qoa_running", lambda: False)
    started = []

    def restart(rootp):
        started.append((rootp / "QOA.exe").read_bytes())
        if started[-1] == b"new":
            raise OSError("%1 non è un'applicazione di Win32 valida")
    monkeypatch.setattr(su, "_restart", restart)
    monkeypatch.setattr(su, "os", type("O", (), {"name": "nt", "environ": su.os.environ, "replace": su.os.replace}))
    r = su.run_update("setup.exe", "9.9.0", str(root), "9.5.0", wait_start=5)
    assert not r["ok"] and r["restored"] and started == [b"new", b"old"]
    assert (root / "QOA.exe").read_bytes() == b"old"
