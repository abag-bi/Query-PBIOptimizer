"""v8.2: address of this instance for the local checks (supervisor, manage.py), over HTTPS when ssl_certfile is set."""
from __future__ import annotations

import ssl
import urllib.request


def base(cfg, port: int | None = None) -> str:
    scheme = "https" if (getattr(cfg, "ssl_certfile", "") and getattr(cfg, "ssl_keyfile", "")) else "http"
    return f"{scheme}://127.0.0.1:{port or cfg.port}"


def browser_url(cfg) -> str:
    """Address to open in a browser on this PC: https://localhost when there is a certificate, else http://127.0.0.1."""
    if getattr(cfg, "ssl_certfile", "") and getattr(cfg, "ssl_keyfile", ""):
        return f"https://localhost:{cfg.port}"
    return f"http://127.0.0.1:{cfg.port}"


def urlopen(url, timeout: float = 5):
    """Loopback only: the certificate is made for the names the phone uses, not for 127.0.0.1, so it is not verified here.
    `url` può essere una stringa o una urllib.request.Request."""
    ctx = None
    full = url.full_url if hasattr(url, "full_url") else url
    if full.startswith(("https://127.0.0.1", "https://localhost")):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return urllib.request.urlopen(url, timeout=timeout, context=ctx)
