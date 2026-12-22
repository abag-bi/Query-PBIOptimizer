"""v8.3.2: plain-HTTP side door used only when HTTPS is on.

* `/m/ca.crt` is served over plain HTTP: a phone cannot trust the QOA certificate before it has installed it, so the
  download of the (public) authority certificate must not need HTTPS. The private key never leaves the data folder.
* Any other address is redirected to the same address over HTTPS, so an old `http://` link or bookmark still arrives.

It listens on `ssl_http_port` (default: port + 10; 0 = off) on the same interface as the dashboard."""
from __future__ import annotations

import logging
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("qoa.httpgate")
_HOST = re.compile(r"^(\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]+)(:\d+)?$")


def gate_port(cfg) -> int:
    """Port of the HTTP side door, 0 when it is off (no HTTPS, or switched off)."""
    if not (cfg.ssl_certfile and cfg.ssl_keyfile):
        return 0
    p = int(cfg.ssl_http_port)
    return cfg.port + 10 if p < 0 else p


def make_handler(cfg, ca_file: Path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "QOA"

        def log_message(self, *a):          # quiet
            pass

        def _redirect(self):
            host = (self.headers.get("Host") or "").strip()
            m = _HOST.match(host)
            name = m.group(1) if m else "localhost"
            path = self.path if self.path.startswith("/") and "\r" not in self.path and "\n" not in self.path else "/"
            self.send_response(301)
            self.send_header("Location", f"https://{name}:{cfg.port}{path}")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if self.path.split("?")[0] == "/m/ca.crt":
                if not ca_file.exists():
                    self.send_error(404, "nessun certificato creato con make_cert.py")
                    return
                body = ca_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-x509-ca-cert")
                self.send_header("Content-Disposition", 'attachment; filename="qoa-ca.crt"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._redirect()

        do_HEAD = do_GET

        def do_POST(self):
            self._redirect()

    return Handler


class GateServer(ThreadingHTTPServer):
    # v9.5: su Windows SO_REUSEADDR lascia aprire una porta già usata da un altro programma, e le richieste finiscono a caso
    # all'uno o all'altro; altrove serve solo a riaprire subito la porta dopo un riavvio.
    allow_reuse_address = os.name != "nt"


def start(cfg) -> ThreadingHTTPServer | None:
    port = gate_port(cfg)
    if not port:
        return None
    ca = Path(cfg.db_path).parent / "certs" / "qoa-ca.crt"
    try:
        srv = GateServer((cfg.host, port), make_handler(cfg, ca))
    except OSError as e:
        log.warning("HTTP side door on port %s not started: %s", port, e)
        return None
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="qoa-httpgate").start()
    return srv
