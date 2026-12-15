"""Apre la dashboard nel browser con l'indirizzo giusto (https se c'è il certificato) appena il monitor risponde.
Usato da start_dashboard.bat / start_demo.bat."""
import sys
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from query_optimizer.config import load_config   # noqa: E402
from query_optimizer.localurl import browser_url, urlopen   # noqa: E402

cfg = load_config()
url = browser_url(cfg)
health = url.replace("localhost", "127.0.0.1") + "/api/health"
for _ in range(60):
    try:
        if urlopen(health, timeout=2).status == 200:
            break
    except Exception:  # noqa: BLE001
        time.sleep(1)
print("Apro", url)
webbrowser.open(url)
