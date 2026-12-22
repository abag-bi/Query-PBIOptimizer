"""v8.2: app per telefono (PWA installabile) sopra lo stesso server.

/m/                 l'app (una pagina, funziona anche senza rete con l'ultimo registro salvato sul telefono)
/m/sw.js            service worker dell'app (scope /m/): notifiche push e copia offline della pagina
/m/manifest.webmanifest, /m/icon-*.png   installazione sulla schermata Home
/m/ca.crt           certificato dell'autorità creata da make_cert.py, da installare sul telefono
/api/mobile/summary un'unica chiamata con tutto ciò che serve alla schermata «Ora»
/api/push/prefs     gravità minima e tipi di avviso silenziati per singolo dispositivo
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from . import analytics
from .notifications import SEV_ORDER, TITLES

STATIC = Path(__file__).parent / "static"


def manifest(server: str) -> dict:
    return {
        "name": f"QOA {server}", "short_name": "QOA", "id": "/m/", "start_url": "/m/", "scope": "/m/",
        "display": "standalone", "orientation": "portrait", "background_color": "#0f1419", "theme_color": "#0f1419",
        "lang": "it", "description": "Eventi, blocchi e job di SQL Server e Power BI registrati da Query Optimizer & Analyzer",
        "icons": [
            {"src": "/m/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/m/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            {"src": "/m/icon.svg", "sizes": "any", "type": "image/svg+xml"},
        ],
    }


def summary(cfg, db, collector, pbi=None) -> dict:
    """What the «Ora» tab shows: health of the monitor, live metrics, open chains, running jobs, unread events."""
    now = time.time()
    live = db.get_kv("live") or {}
    m = live.get("metrics") or {}
    chains = live.get("chains") or []
    open_blocks = db.query("SELECT id, head_session, head_login, head_program, first_seen, max_wait_ms, max_blocked "
                           "FROM blocking_events WHERE resolved_at IS NULL ORDER BY first_seen DESC LIMIT 10")
    try:
        jobs = analytics.jobs_overview(db).get("running") or []
    except Exception:  # noqa: BLE001
        jobs = [{"job": j.get("name"), "elapsed_s": None} for j in (live.get("jobs") or [])]
    unread = {k: 0 for k in SEV_ORDER}
    for r in db.query("SELECT severity, COUNT(*) c FROM anomalies WHERE ts >= ? AND acknowledged=0 GROUP BY severity", (now - 86400,)):
        unread[r["severity"]] = r["c"]
    last = db.query("SELECT id, ts, kind, severity, message FROM anomalies ORDER BY ts DESC LIMIT 1")
    out = {
        "now": now, "server": "DEMO" if cfg.demo else cfg.server, "demo": cfg.demo,
        "collector_ok": bool(collector.last_ok and now - collector.last_ok < max(60, cfg.poll_interval_sec * 6)),
        "collector_age_sec": (now - collector.last_ok) if collector.last_ok else None, "last_error": collector.last_error,
        "metrics": {k: m.get(k) for k in ("cpu_sql", "active_requests", "blocked_processes", "running_jobs", "user_connections",
                                          "ple", "batch_per_sec", "memory_gb", "target_gb", "grants_pending")},
        "chains_now": len(chains), "open_blocks": open_blocks,
        "jobs": [{"job": j.get("job"), "elapsed_s": j.get("elapsed_s"), "median_s": j.get("median_s"),
                  "ratio": j.get("ratio_vs_median")} for j in jobs][:15],
        "unread": unread, "last_event": last[0] if last else None,
        "requests_top": sorted([{"session_id": r.get("session_id"), "login": r.get("login_name"), "db": r.get("db"),
                                 "obj": r.get("obj") or r.get("job_name") or r.get("program_name"), "wait": r.get("wait_type"),
                                 "elapsed_s": round((r.get("total_elapsed_time") or 0) / 1000), "blocked_by": r.get("blocking_session_id") or 0}
                                for r in (live.get("requests") or [])], key=lambda r: -r["elapsed_s"])[:8],
        "pbi": None, "kinds": TITLES,
    }
    from . import fixes, noise, offline, week
    try:      # v9.5: le stesse novità della pagina iniziale
        out["recap"], out["week"], out["noise"], out["fixes"] = offline.current(db), week.top(db), noise.proposals(db, cfg)[:3], fixes.ready(db)
    except Exception:  # noqa: BLE001  (la schermata «Ora» deve arrivare comunque)
        import logging
        logging.getLogger("qoa.mobile").exception("today cards failed")
    if pbi is not None:
        try:
            _, ov = pbi.overview(24)
            out["pbi"] = {"monitored": ov.get("monitored"), "counts": ov.get("counts"), "running": len(ov.get("running") or []),
                          "failures": [{"name": f.get("name") or f.get("dataset_name"), "ts": f.get("start_ts") or f.get("ts")}
                                       for f in (ov.get("failures") or [])[:5]]}
        except Exception:  # noqa: BLE001  Power BI not configured: the phone simply hides the card
            out["pbi"] = None
    return out


def _addresses(cfg, request) -> list[str]:
    """Base URLs the phone could use to reach this PC (best first): the address used now, public_url, name, IPs."""
    import socket
    from urllib.parse import urlparse
    scheme = "https" if (cfg.ssl_certfile and cfg.ssl_keyfile) else "http"
    out, seen = [], set()

    def add(host: str, port=None, sch=None):
        host = (host or "").strip().strip("[]")
        if not host or host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.startswith("127."):
            return
        u = f"{sch or scheme}://{host}:{port or cfg.port}"
        if u not in seen:
            seen.add(u)
            out.append(u)

    try:
        h = request.headers.get("host", "")
        host, _, port = h.rpartition(":") if h.count(":") == 1 else (h, "", "")
        add(host or h, int(port) if port.isdigit() else None, request.url.scheme)
    except Exception:  # noqa: BLE001
        pass
    if cfg.public_url:
        try:
            u = urlparse(cfg.public_url)
            add(u.hostname or "", u.port or (443 if u.scheme == "https" else 80), u.scheme)
        except Exception:  # noqa: BLE001
            pass
    try:
        add(socket.getfqdn().lower())
        add(socket.gethostname().lower())
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return out


def qr_svg(text: str) -> str | None:
    try:
        import segno
    except ImportError:
        return None
    import io
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2, dark="#000", light="#fff", xmldecl=False, svgns=True)
    return buf.getvalue().decode()


def register(app: FastAPI, cfg, db, collector, push, pbi=None) -> None:
    ca = Path(cfg.db_path).parent / "certs" / "qoa-ca.crt"

    @app.get("/m/setup", include_in_schema=False)
    def m_setup_page():
        return FileResponse(STATIC / "m-setup.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/mobile/setup")
    def m_setup(request: Request):
        auth = request.app.state.auth
        https = bool(cfg.ssl_certfile and cfg.ssl_keyfile)
        loop = cfg.host in ("127.0.0.1", "localhost", "::1")
        checks = [
            {"id": "net", "ok": not loop, "title": "QOA ascolta sulla rete",
             "fix": "Impostazioni → Rete, HTTPS e telefono → «Raggiungibile da» = 0.0.0.0 (serve prima una password). Riavvia QOA."},
            {"id": "auth", "ok": bool(auth.enabled), "title": "Accesso protetto da password",
             "fix": "Impostazioni → Password e utenti (o `QOA.exe password`)."},
            {"id": "https", "ok": https, "title": "HTTPS attivo",
             "fix": "Nella cartella di QOA: `python make_cert.py <nome-del-server>`, poi riavvia QOA."},
            {"id": "ca", "ok": ca.exists(), "title": "Certificato QOA pronto da installare sul telefono",
             "fix": "Lo crea `python make_cert.py`. Se usi un certificato aziendale già attendibile sul telefono, questo punto non serve.", "optional": True},
            {"id": "push", "ok": push.available, "title": "Notifiche push disponibili sul server", "fix": push.reason or "pip install pywebpush"},
            {"id": "qr", "ok": qr_svg("x") is not None, "title": "Generatore di QR code", "fix": "pip install segno (senza, qui sotto trovi gli indirizzi da digitare).", "optional": True},
        ]
        from .httpgate import gate_port
        return {"addresses": _addresses(cfg, request), "checks": checks, "https": https, "has_ca": ca.exists(), "server": cfg.server,
                "ca_http_port": gate_port(cfg)}

    @app.get("/m/qr.svg", include_in_schema=False)
    def m_qr(u: str):
        """QR code of an address of this app only (never of an arbitrary text)."""
        from urllib.parse import urlparse
        p = urlparse(u)
        if p.scheme not in ("http", "https") or p.path not in ("/m/", "/m/ca.crt") or p.query or len(u) > 200:
            raise HTTPException(400, "solo indirizzi dell'app telefono")
        svg = qr_svg(u)
        if svg is None:
            raise HTTPException(501, "pip install segno")
        return Response(svg, media_type="image/svg+xml")

    @app.get("/m", include_in_schema=False)
    def m_redirect():
        return RedirectResponse("/m/", status_code=307)

    @app.get("/m/", include_in_schema=False)
    def m_page():
        return FileResponse(STATIC / "m.html", headers={"Cache-Control": "no-cache"})

    @app.get("/m/tools.js", include_in_schema=False)
    def m_tools():
        return FileResponse(STATIC / "m-tools.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/m/sw.js", include_in_schema=False)
    def m_sw():
        return FileResponse(STATIC / "m-sw.js", media_type="application/javascript",
                            headers={"Service-Worker-Allowed": "/m/", "Cache-Control": "no-cache"})

    @app.get("/m/manifest.webmanifest", include_in_schema=False)
    def m_manifest():
        return Response(json.dumps(manifest("DEMO" if cfg.demo else cfg.server)), media_type="application/manifest+json")

    @app.get("/m/icon.svg", include_in_schema=False)
    def m_icon_svg():
        return FileResponse(STATIC / "m-icon.svg", media_type="image/svg+xml")

    @app.get("/m/icon-{size}.png", include_in_schema=False)
    def m_icon(size: int):
        if size not in (192, 512):
            raise HTTPException(404)
        return FileResponse(STATIC / f"m-icon-{size}.png", media_type="image/png")

    @app.get("/m/ca.crt", include_in_schema=False)
    def m_ca():
        """Public certificate of the local authority made by make_cert.py (never the private key)."""
        if not ca.exists():
            raise HTTPException(404, "nessun certificato creato con make_cert.py")
        return FileResponse(ca, media_type="application/x-x509-ca-cert", filename="qoa-ca.crt")

    @app.get("/api/mobile/summary")
    def m_summary(request: Request):
        s = summary(cfg, db, collector, pbi)
        s["https"] = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        s["user"] = getattr(request.state, "user", None)
        s["role"] = getattr(request.state, "role", "admin")
        return s

    @app.post("/api/mobile/sync")
    async def m_sync(request: Request):
        """Two-way sync with one phone. The phone sends what it recorded (notes, manual events) even if it was
        recorded hours ago while the PC was off; it gets back the notes written on the desktop. Idempotent."""
        b = await request.json()
        dev = str(b.get("device_id") or "").strip()[:64]
        if not dev:
            raise HTTPException(400, "device_id required")
        name = (str(b.get("device_name") or "telefono").strip() or "telefono")[:40]
        user = getattr(request.state, "user", None) or ""
        can_ann = getattr(request.state, "role", "admin") in ("operator", "admin")   # a viewer syncs, but does not write on the shared timeline
        author = f"{user + ' ' if user else ''}({name})"[:60]
        now = time.time()
        items = b.get("events") or []
        if not isinstance(items, list) or len(items) > 500:
            raise HTTPException(400, "events: list of at most 500")
        accepted, new = [], 0
        for it in items:
            if not isinstance(it, dict) or not it.get("key"):
                continue
            key = str(it["key"])[:64]
            sev = it.get("severity") if it.get("severity") in SEV_ORDER else "info"
            ts = float(it.get("ts") or now)
            ts = min(ts, now + 300)           # a wrong phone clock must not put events in the far future
            text = str(it.get("what") or it.get("note") or "")[:500]
            title = str(it.get("title") or "Nota")[:120]
            if not text and not it.get("title"):
                continue
            exists = db.query("SELECT annotation_id FROM mobile_events WHERE device_id=? AND key=?", (dev, key))
            ann = exists[0]["annotation_id"] if exists else None
            if not exists and it.get("timeline") and text and can_ann:
                ann = db.execute("INSERT INTO annotations(ts,text,kind,author) VALUES(?,?,?,?)",
                                 (ts, (title + ": " if title not in ("Nota", "") else "") + text, "manual", author))
            if exists:
                db.execute("UPDATE mobile_events SET what=?, title=?, severity=?, device_name=? WHERE device_id=? AND key=?",
                           (text, title, sev, name, dev, key))
            else:
                new += 1
                db.execute("INSERT INTO mobile_events(device_id,key,device_name,ts,severity,kind,title,what,ref_id,received,author,annotation_id) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (dev, key, name, ts, sev, str(it.get("kind") or "note")[:40], title, text, it.get("ref_id"), now, author, ann))
            accepted.append(key)
        since = float(b.get("since") or 0)
        notes = db.query("SELECT id, ts, text, author FROM annotations WHERE ts >= ? AND ts >= ? AND author NOT LIKE '%(%)' "
                         "AND author NOT LIKE '%(telefono)' ORDER BY ts DESC LIMIT 200", (max(since, now - 30 * 86400), now - 30 * 86400))
        others = db.query("SELECT key, device_name, ts, severity, title, what, received FROM mobile_events WHERE device_id<>? AND received>=? "
                          "ORDER BY ts DESC LIMIT 200", (dev, max(since, now - 30 * 86400)))
        return {"ok": True, "accepted": accepted, "new": new, "server_now": now, "desktop_notes": notes, "other_devices": others}

    @app.get("/api/mobile/events")
    def m_events(minutes: int = 10080, limit: int = 100):
        """Events recorded by phones, for the desktop dashboard."""
        t0 = time.time() - min(max(minutes, 1), 43200) * 60
        return db.query("SELECT device_id, key, device_name, ts, severity, kind, title, what, ref_id, received, author FROM mobile_events "
                        "WHERE ts >= ? ORDER BY ts DESC LIMIT ?", (t0, min(max(limit, 1), 500)))

    @app.post("/api/push/prefs")
    async def push_prefs(request: Request):
        b = await request.json()
        try:
            return push.set_prefs(str(b.get("endpoint") or ""), str(b.get("device") or "phone"),
                                  b.get("min_severity"), b.get("kinds") or [])
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/push/prefs/get")
    async def push_prefs_get(request: Request):
        b = await request.json()
        return push.get_prefs(str(b.get("endpoint") or ""))

    @app.post("/api/push/device-test")
    async def push_test_device(request: Request):
        """Test notification only to the device that asks for it (the desktop test goes to every device)."""
        ep = str((await request.json()).get("endpoint") or "")
        if not ep:
            raise HTTPException(400, "endpoint required")
        res = push.send({"title": f"✅ Test notifica - {cfg.server if not cfg.demo else 'DEMO'}",
                         "body": "Le notifiche arrivano su questo telefono.", "tag": "test-device", "severity": "info",
                         "url": "/m/", "murl": "/m/"}, only=lambda s: s["endpoint"] == ep)
        return JSONResponse({**res, "available": push.available})
