"""Supervisore: tiene vivo il monitor (riavvio con backoff se si ferma) e scrive un log con rotazione in data/monitor.log.
Pensato per l'esecuzione da Utilita' di pianificazione all'avvio di Windows (vedi install_service.ps1)."""
import logging
import logging.handlers
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from query_optimizer.frozen import app_dir, self_cmd  # noqa: E402

ROOT = app_dir()
from query_optimizer.frozen import die_with_parent  # noqa: E402
die_with_parent()   # v9: se chi l'ha avviato (QOA.exe multi / tray) muore, si chiude anche il supervisore
_cfg_arg = next((a for i, a in enumerate(sys.argv) if i and sys.argv[i - 1] == "--config"), None)
LOG = ROOT / "data" / (f"monitor-{Path(_cfg_arg).stem}.log" if _cfg_arg else "monitor.log")
LOG.parent.mkdir(exist_ok=True)
h = logging.handlers.RotatingFileHandler(LOG, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
logging.basicConfig(level=logging.INFO, handlers=[h], format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("supervisor")
args = sys.argv[1:]
port = 8765
for i, a in enumerate(args):
    if a == "--port" and i + 1 < len(args):
        port = int(args[i + 1])


def _base() -> str:
    try:   # v8.2: HTTPS when the config has a certificate (app telefono)
        from query_optimizer.config import load_config
        from query_optimizer.localurl import base
        return base(load_config(_cfg_arg), port)
    except Exception:  # noqa: BLE001
        return f"http://127.0.0.1:{port}"


def healthy() -> bool:
    try:
        from query_optimizer.localurl import urlopen
        return urlopen(f"{_base()}/api/health", timeout=5).status == 200
    except Exception:  # noqa: BLE001
        return False


delay = 5
while True:
    started = time.time()
    log.info("starting monitor %s", args)
    from query_optimizer.frozen import rotate_log
    rotate_log(LOG.with_name("monitor.out.log"))
    with open(LOG.with_name("monitor.out.log"), "ab") as out:
        p = subprocess.Popen(self_cmd("run", *args), cwd=ROOT, stdout=out, stderr=out,
                             env={**__import__("os").environ, "QOA_SUPERVISED": "1", "QOA_PARENT_PID": str(__import__("os").getpid())})
        bad = 0
        while p.poll() is None:
            time.sleep(30)
            if time.time() - started > 60:  # let it boot, then watchdog the HTTP endpoint
                bad = 0 if healthy() else bad + 1
                if bad >= 4:
                    log.error("health check failed 4 times: restarting")
                    p.kill()
                    break
    ran = time.time() - started
    delay = 5 if ran > 300 else min(delay * 2, 300)
    log.warning("monitor exited after %.0fs, restart in %ss", ran, delay)
    time.sleep(delay)
