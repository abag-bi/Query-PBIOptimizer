"""Several monitored servers in one dashboard: the instances (one per server, see servers.example.json / QOA.exe multi) are queried
through their own API and shown together: health, open incidents, version, data freshness. Each instance keeps its own collector
and its own database; the long-term history (archive) can be shared, every row carries the server name.
Peers are listed in the `peers` setting: {"name": "DWH", "url": "http://host:8766", "token": "..."} (token only if that instance asks for one)."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TTL = 15.0
_cache: dict = {"ts": 0.0, "data": None}


def _get(url: str, token: str, timeout: float):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    from .localurl import urlopen   # v8.7: istanze locali in HTTPS col certificato QOA
    return json.loads(urlopen(req, timeout=timeout).read())


def fetch_peer(peer: dict, timeout: float = 4.0, getter=_get) -> dict:
    base = str(peer.get("url") or "").rstrip("/")
    out = {"name": peer.get("name") or base, "url": base, "local": False, "ok": False}
    if not base.startswith(("http://", "https://")):
        out["error"] = "indirizzo non valido"
        return out
    tok = peer.get("token") or ""
    try:
        h = getter(base + "/api/health", tok, timeout)
        out.update(ok=True, version=h.get("version"), collector_age_sec=h.get("collector_age_sec"))
        s = getter(base + "/api/health/summary", tok, timeout)
        out["summary"] = {"level": s.get("level"), "headline": s.get("headline"), "items": (s.get("items") or [])[:6]}
        out["incidents"] = [{"id": i["id"], "title": i["title"], "severity": i["severity"], "last_ts": i["last_ts"]}
                            for i in getter(base + "/api/incidents?days=1", tok, timeout) if i.get("status") == "open"][:10]
    except urllib.error.HTTPError as e:
        out["ok"] = e.code != 401 and out["ok"]
        out["error"] = "serve il token di accesso (campo token del peer)" if e.code in (401, 403) else f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        out["error"] = f"non raggiungibile ({type(e).__name__})"
    return out


def collect(cfg, local: dict, getter=_get, use_cache: bool = True) -> dict:
    """`local` = this instance's own row. Cached for a few seconds: several browsers do not multiply the calls."""
    now = time.time()
    if use_cache and _cache["data"] is not None and now - _cache["ts"] < TTL and _cache.get("key") == json.dumps(cfg.peers, sort_keys=True, default=str):
        return {"servers": [local, *_cache["data"]], "ts": _cache["ts"]}
    peers = [p for p in (cfg.peers or []) if isinstance(p, dict)]
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(peers)))) as ex:
        rows = list(ex.map(lambda p: fetch_peer(p, getter=getter), peers))
    _cache.update(ts=now, data=rows, key=json.dumps(cfg.peers, sort_keys=True, default=str))
    return {"servers": [local, *rows], "ts": now}
