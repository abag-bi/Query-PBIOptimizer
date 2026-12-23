import argparse
import logging

import uvicorn

from .app import create_app
from .config import load_config



def main(argv=None):
    from .frozen import die_with_parent
    die_with_parent()
    ap = argparse.ArgumentParser(description="Query Optimizer & Analyzer dashboard")
    ap.add_argument("--demo", action="store_true", help="simulated data, no SQL Server needed")
    ap.add_argument("--config", default=None)
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if args.demo:
        cfg.demo = True
        cfg.db_path = cfg.db_path.replace("monitor.sqlite", "demo.sqlite")
    if args.port:
        cfg.port = args.port
    ssl = {}
    if cfg.ssl_certfile and cfg.ssl_keyfile:
        ssl = {"ssl_certfile": cfg.ssl_certfile, "ssl_keyfile": cfg.ssl_keyfile}
    scheme = "https" if ssl else "http"
    print(f"Dashboard: {scheme}://{'localhost' if ssl and cfg.host in ('127.0.0.1', '0.0.0.0') else cfg.host}:{cfg.port}  ({'DEMO' if cfg.demo else cfg.server})")
    if ssl:
        from . import httpgate
        gate = httpgate.start(cfg)
        if gate:
            print(f"Porta HTTP di appoggio: {gate.server_address[1]} (http://... -> https, e certificato per il telefono)")
    print(f"App telefono: {scheme}://<nome-o-ip-di-questo-pc>:{cfg.port}/m/" + ("" if ssl else "  (serve HTTPS per notifiche e installazione: vedi make_cert.py)"))
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="warning", log_config=None, **ssl)
