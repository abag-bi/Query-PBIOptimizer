"""Più server SQL = più istanze (ognuna con il proprio database di storico e la propria porta), avviate insieme.
Copia servers.example.json in servers.json, poi:  python launch_all.py
Ogni dashboard mostra nell'intestazione i link alle altre."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent
spec = json.loads((ROOT / "servers.json").read_text(encoding="utf-8"))
base = json.loads((ROOT / "config.json").read_text(encoding="utf-8")) if (ROOT / "config.json").exists() else {}
servers = spec["servers"]
out = ROOT / "data" / "instances"
out.mkdir(parents=True, exist_ok=True)
procs = []
for s in servers:
    cfg = {**base, **spec.get("common", {}), "server": s["server"], "port": s["port"],
           "db_path": str(ROOT / "data" / s["name"] / "monitor.sqlite"),
           "peers": [{"name": o["name"], "url": f"{'https' if (base.get('ssl_certfile') and base.get('ssl_keyfile')) else 'http'}://{'localhost' if base.get('ssl_certfile') else '127.0.0.1'}:{o['port']}"} for o in servers if o is not s]}
    cfg.update({k: v for k, v in s.items() if k not in ("name", "server", "port")})
    f = out / f"{s['name']}.json"
    f.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    procs.append(subprocess.Popen([sys.executable, str(ROOT / "supervisor.py"), "--config", str(f), "--port", str(s["port"])], cwd=ROOT))
    print(f"{s['name']}: {'https://localhost' if base.get('ssl_certfile') else 'http://127.0.0.1'}:{s['port']}  ({s['server']})")
try:
    for p in procs:
        p.wait()
except KeyboardInterrupt:
    for p in procs:
        p.terminate()
