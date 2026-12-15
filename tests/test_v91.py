"""v9.1: repository pulito, Setup che chiede la cartella, telefono con Strumenti e uso senza installare."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from query_optimizer.config import Config

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "query_optimizer" / "static"


@pytest.fixture
def cl(tmp_path, monkeypatch):
    import query_optimizer.app as appmod
    monkeypatch.setattr(appmod, "ROOT", tmp_path)
    monkeypatch.setenv("QOA_CONFIG", str(tmp_path / "config.json"))
    from query_optimizer.app import create_app
    c = Config(demo=False, db_path=str(tmp_path / "t.sqlite"), claude_backend="off", port=8765)
    return TestClient(create_app(c, start_collector=False))


def test_legacy_files_gone():
    for n in ["install.bat", "install.py", "install_autostart.bat", "install_service.ps1",
              "uninstall_autostart.bat", "uninstall_service.ps1", "launch_all.py", "open_browser.py",
              "set_password.py", "settings.bat", "setup.bat", "start_dashboard.bat", "start_demo.bat"]:
        assert not (ROOT / n).exists(), n
    assert not list(ROOT.glob("*.bat")) and not list(ROOT.glob("*.ps1"))


def test_installer_asks_folder():
    iss = (ROOT / "installer" / "QOA.iss").read_text(encoding="utf-8")
    assert "DisableDirPage=no" in iss and "CanWrite" in iss and "wpSelectDir" in iss


def test_tools_js_served_and_cached(cl):
    r = cl.get("/m/tools.js")
    assert r.status_code == 200 and "toolsHome" in r.text
    sw = cl.get("/m/sw.js").text
    assert "/m/tools.js" in sw


def test_phone_tools_and_browser_mode():
    m = (STATIC / "m.html").read_text(encoding="utf-8")
    assert 'id="tab-strumenti"' in m and "/m/tools.js" in m
    assert "senza installare" in m and "wakeLock" in m and "pageshow" in m
    js = (STATIC / "m-tools.js").read_text(encoding="utf-8")
    for v in ["salute", "incidenti", "blocchi", "job", "pbi", "silenzi", "claude"]:
        assert v in js
    assert not re.search(r"(?<![\w.])(confirm|prompt|alert)\(", js)
