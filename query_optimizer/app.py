"""FastAPI app: REST API + dashboard. Run with:  python -m query_optimizer"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import analytics, job_analysis, reports
from .analyzer import ClaudeAnalyzer
from .collector import Collector
from .config import Config, load_config
from .notifications import suggest, SEV_ORDER, TITLES, describe
from .push import PushManager
from .actions import KillGuard
from .guided import ActionGuard
from . import __version__
from .config import ROOT
from . import config_store, settings_schema
from .live import DemoLive, LiveSql
from .storage import Storage

log = logging.getLogger("qoa.app")
STATIC = Path(__file__).parent / "static"


def Auth_ok_to_remove(cfg, a) -> bool:
    return a.is_loopback(cfg.host) and not cfg.auth_token


def create_app(cfg: Config | None = None, start_collector: bool = True) -> FastAPI:
    cfg = cfg or load_config()
    db = Storage(cfg.db_path)
    collector = Collector(cfg, db)
    analyzer = ClaudeAnalyzer(cfg, db)
    push = PushManager(cfg, db)
    collector.push = push
    collector.analyzer = analyzer
    from .pbi.engine import PbiEngine
    pbi = PbiEngine(cfg, db, lambda a, now: collector._raise(a))
    collector.pbi = pbi
    live = None if cfg.demo else LiveSql(cfg)
    guard = KillGuard(cfg, db, live if live is not None else DemoLive(db))
    gactions = ActionGuard(cfg, db, live if live is not None else DemoLive(db), guard)

    upd_stop = threading.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_collector:
            collector.start()
            if not cfg.demo and analyzer.backend()[0] == "cli":   # early warning: is the data server reachable for Claude?
                threading.Timer(25.0, lambda: analyzer.check_mcp()).start()
            if not cfg.demo:   # v9.2: push quando esce una nuova versione
                from . import selfupdate as _su0
                _su0.start_push_watch(cfg, db, push, upd_stop)
        yield
        upd_stop.set()
        collector.stop()
        analyzer.stop()

    app = FastAPI(title="Query Optimizer & Analyzer", lifespan=lifespan)
    app.state.db, app.state.collector, app.state.cfg, app.state.analyzer, app.state.push = db, collector, cfg, analyzer, push

    from . import auth as _auth
    _auth.install(app, cfg)

    def since(minutes: int) -> float:
        return time.time() - minutes * 60

    @app.get("/api/status")
    def status():
        return {"demo": cfg.demo, "server": "DEMO" if cfg.demo else cfg.server, "poll_interval_sec": cfg.poll_interval_sec,
                "last_ok": collector.last_ok, "last_error": collector.last_error,
                "slow_errors": collector.slow_errors, "started": collector._started, "slow_running_since": collector.slow_running_since, "slow_async": collector.async_slow, "allow_kill": cfg.allow_kill, "auth": app.state.auth.enabled, "version": __version__, "root": str(ROOT), "peers": [{k: v for k, v in p.items() if k != "token"} for p in cfg.peers if isinstance(p, dict)], "now": time.time()}

    @app.get("/api/live")
    def get_live():
        return db.get_kv("live") or {}

    @app.get("/api/metrics")
    def metrics(minutes: int = Query(30, ge=1, le=10080), t0: float | None = None, t1: float | None = None):
        return analytics.metrics_window(db, minutes, t0, t1)

    @app.get("/api/waits")
    def waits(minutes: int = Query(30, ge=1, le=10080), top: int = 10, t0: float | None = None, t1: float | None = None):
        a, b = analytics.window(minutes, t0, t1)
        return db.query("SELECT wait_type, SUM(delta_ms) AS total_ms, SUM(delta_tasks) AS tasks FROM waits "
                        "WHERE ts BETWEEN ? AND ? GROUP BY wait_type ORDER BY total_ms DESC LIMIT ?", (a, b, top))

    @app.get("/api/anomalies")
    def anomalies(minutes: int = Query(1440, ge=1, le=10080), unacked: bool = False):
        sql = "SELECT * FROM anomalies WHERE ts >= ?" + (" AND acknowledged=0" if unacked else "") + " ORDER BY ts DESC LIMIT 200"
        rows = db.query(sql, (since(minutes),))
        for r in rows:
            r["details"] = json.loads(r["details"] or "{}")
            r["title"] = TITLES.get(r["kind"], r["kind"])
        return rows

    @app.post("/api/anomalies/{aid}/ack")
    def ack(aid: int):
        db.execute("UPDATE anomalies SET acknowledged=1 WHERE id=?", (aid,))
        return {"ok": True}

    @app.get("/api/blocking")
    def blocking(minutes: int = Query(1440, ge=1, le=10080), open_only: bool = False):
        sql = ("SELECT id, head_session, head_login, head_program, first_seen, last_seen, resolved_at, max_wait_ms, "
               "max_blocked, signature, root_cause, (analysis IS NOT NULL) AS has_analysis, "
               "(SELECT COUNT(*) FROM blocking_events b2 WHERE b2.signature = blocking_events.signature "
               "AND b2.id <> blocking_events.id) AS seen_before FROM blocking_events WHERE COALESCE(resolved_at,last_seen) >= ?"
               + (" AND resolved_at IS NULL" if open_only else "") + " ORDER BY first_seen DESC LIMIT 200")
        return db.query(sql, (since(minutes),))

    @app.get("/api/blocking/{eid}")
    def blocking_detail(eid: int):
        rows = db.query("SELECT * FROM blocking_events WHERE id=?", (eid,))
        if not rows:
            raise HTTPException(404, "event not found")
        r = rows[0]
        r["first_chain"], r["worst_chain"] = json.loads(r["first_chain"]), json.loads(r["worst_chain"])
        r["actions"] = analyzer.actions("blocking", eid)
        return r

    @app.get("/api/blocking/{eid}/similar")
    def blocking_similar(eid: int):
        rows = db.query("SELECT id, signature, head_program FROM blocking_events WHERE id=?", (eid,))
        if not rows:
            raise HTTPException(404, "event not found")
        r = rows[0]
        return db.query("SELECT id, first_seen, resolved_at, max_wait_ms, max_blocked, root_cause, resolution, substr(analysis,1,400) AS analysis "
                        "FROM blocking_events WHERE id <> ? AND (signature = ? OR head_program = ?) ORDER BY first_seen DESC LIMIT 10",
                        (eid, r["signature"], r["head_program"]))

    @app.get("/api/jobs")
    def jobs():
        return analytics.jobs_overview(db)

    # ---- job analysis (separate from the real-time view; works on the monitor's own copy of the job history)
    @app.get("/api/jobanalysis/ranking")
    def ja_ranking(days: int = Query(0, ge=0, le=365)):
        return job_analysis.ranking(db, days or cfg.job_analysis_days)

    @app.post("/api/jobanalysis/resync")
    async def ja_resync(request: Request):
        try:
            days = int((await request.json()).get("days") or 0)
        except Exception:  # noqa: BLE001
            days = 0
        days = max(0, min(days, 3650))
        db.set_kv("jobhist_resync", {"ts": time.time(), "days": days})
        db.audit("dashboard", "job_history_resync_requested", None, {"days": days})
        return {"ok": True, "note": "Rilettura dal server avviata: il ciclo lento la esegue entro qualche secondo."}

    @app.get("/api/jobanalysis/runs")
    def ja_runs(job: str, days: int = Query(30, ge=1, le=365), limit: int = Query(300, ge=1, le=2000)):
        return job_analysis.run_history(db, job, days, limit)

    @app.get("/api/jobanalysis/detail")
    def ja_detail(job: str, days: int = Query(0, ge=0, le=365)):
        d = job_analysis.detail(db, job, days or cfg.job_analysis_days)
        if not d["runs"] and not d.get("definition") and not d.get("running_since"):
            raise HTTPException(404, "job not found in the history")
        d["claude_actions"] = analyzer.actions("job", job)
        d["claude_state"] = (analyzer.jobs.get(f"job:{job}") or {}).get("status")
        return d

    @app.get("/api/jobanalysis/recommendations")
    def ja_recs(days: int = Query(0, ge=0, le=365)):
        return job_analysis.recommendations(db, days or cfg.job_analysis_days)

    @app.get("/api/jobanalysis/profile")
    def ja_profile(days: int = Query(14, ge=2, le=90)):
        return job_analysis.load_profile(db, days)

    @app.get("/api/jobanalysis/plans")
    def ja_plans(job: str):
        if live is None:
            return job_analysis.demo_plans(job)
        return job_analysis.live_plans(live, db, job)

    @app.post("/api/jobanalysis/analyze")
    def ja_analyze(job: str):
        """'Analizza con Claude' for a job. Only ever started by this click (or by the opt-in auto analysis, which does not cover jobs)."""
        if not job_analysis.job_known(db, job):
            raise HTTPException(404, "job not found in the history")
        res = analyzer.enqueue("job", job, reason="", source="manual")
        if not res["ok"]:
            raise HTTPException(503, res["error"])
        db.audit("dashboard", "job_analysis_requested", None, {"job": job})
        return res

    @app.get("/api/jobanalysis/simulate")
    def ja_simulate(job: str, start: str, days: int = Query(30, ge=7, le=180)):
        try:
            return job_analysis.simulate(db, job, start, days)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/jobanalysis/integrations")
    def ja_integrations():
        return job_analysis.integrations(db)

    @app.get("/api/deadlocks")
    def deadlocks(limit: int = 10):
        return db.query("SELECT key, ts, summary FROM deadlocks ORDER BY ts DESC LIMIT ?", (limit,))

    @app.get("/api/resources")
    def resources():
        return db.get_kv("resources") or {}

    @app.get("/api/io")
    def io(minutes: int = Query(60, ge=1, le=10080)):
        return analytics.io_history(db, minutes)

    @app.get("/api/series/waits")
    def series_waits(minutes: int = Query(30, ge=1, le=10080), top: int = 5, t0: float | None = None, t1: float | None = None):
        return analytics.series_waits(db, minutes, top, t0, t1)

    @app.get("/api/series/resources")
    def series_resources(minutes: int = Query(60, ge=1, le=10080), t0: float | None = None, t1: float | None = None):
        return analytics.series_resources(db, minutes, t0, t1)

    @app.get("/api/metrics/compare")
    def metrics_compare(minutes: int = Query(30, ge=1, le=1440), t0: float | None = None, t1: float | None = None):
        return analytics.compare_metrics(db, minutes, cfg.retention_days, t0, t1)

    @app.get("/api/jobs/timeline")
    def jobs_timeline(minutes: int = Query(360, ge=5, le=10080), t0: float | None = None, t1: float | None = None):
        return analytics.jobs_timeline(db, minutes, t0, t1)

    @app.get("/api/by-user")
    def by_user(minutes: int = Query(60, ge=1, le=1440), by: str = "user"):
        return analytics.by_user(db, minutes, by)

    @app.get("/api/requests/period")
    def requests_period(t0: float, t1: float):
        if t1 < t0:
            t0, t1 = t1, t0
        return analytics.requests_period(db, t0, min(t1, t0 + 86400))

    @app.get("/api/replay")
    def replay(ts: float):
        r = analytics.replay_at(db, ts)
        if r is None:
            raise HTTPException(404, "no data at or before that time")
        return r

    # ---- silenced alerts
    @app.get("/api/silences")
    def silences():
        return db.active_silences()

    @app.post("/api/silences")
    async def add_silence(request: Request):
        b = await request.json()
        kind = str(b.get("kind") or "").strip()
        if not kind:
            raise HTTPException(400, "kind required")
        hours = min(max(float(b.get("hours") or 24), 0.1), 24 * 30)
        sid, acked = db.silence_now(kind, str(b.get("match") or "").strip(), hours, str(b.get("note") or ""))
        db.audit("dashboard", "silence_added", None, {"kind": kind, "match": b.get("match"), "hours": hours, "acknowledged": acked})
        return {"ok": True, "id": sid, "acknowledged": acked}

    @app.delete("/api/silences/{sid}")
    def del_silence(sid: int):
        db.execute("UPDATE silences SET until=0 WHERE id=?", (sid,))
        return {"ok": True}

    # ---- exports
    @app.get("/api/export/incident/{eid}")
    def export_incident(eid: int):
        md = reports.incident_md(db, eid, "DEMO" if cfg.demo else cfg.server)
        if md is None:
            raise HTTPException(404, "event not found")
        return PlainTextResponse(md, media_type="text/markdown; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="incident_{eid}.md"'})

    @app.get("/api/export/report")
    def export_report(hours: int = Query(24, ge=1, le=168)):
        return PlainTextResponse(reports.period_md(db, hours, "DEMO" if cfg.demo else cfg.server),
                                 media_type="text/markdown; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="report_{hours}h.md"'})

    @app.get("/api/export/requests.csv")
    def export_requests(minutes: int = Query(60, ge=1, le=1440)):
        return Response("\ufeff" + reports.requests_csv(db, minutes), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="requests.csv"'})

    @app.get("/api/top-queries/window")
    def top_window(minutes: int = Query(60, ge=5, le=10080), order: str = "cpu"):
        return analytics.window_top_queries(db, minutes, order)

    @app.get("/api/analyzer")
    def analyzer_status():
        return analyzer.status()

    @app.post("/api/analyzer/check")
    def analyzer_check():
        """Starts the MCP server like the Claude CLI does and checks it answers (a few seconds)."""
        return analyzer.check_mcp()

    @app.post("/api/auto_analyze")
    def auto_analyze(enabled: bool):
        analyzer.set_auto(enabled)
        return analyzer.status()

    @app.get("/api/actions")
    def actions(kind: str, id: int):
        return analyzer.actions(kind, id)

    # ---- settings window (same engine as manage.py)
    @app.get("/api/settings")
    def settings_get():
        return {"groups": settings_schema.GROUPS, "menu": settings_schema.MENU, "pages": settings_schema.PAGES,
                "channels": {**collector.notifier.channels(), "push": bool(cfg.push_enabled)},
                "values": config_store.public_values(cfg), "auth": config_store.password_state(cfg),
                "config_path": cfg.config_path or str(config_store.config_path()), "version": __version__, "root": str(ROOT),
                "supervised": os.environ.get("QOA_SUPERVISED") == "1", "demo": cfg.demo}

    def settings_apply(updates: dict) -> list[str]:
        """Validate, save and apply settings already converted to their type. Returns the ones that need a restart."""
        config_store.validate({**cfg.__dict__, **updates})
        if not cfg.demo or cfg.config_path:
            config_store.save(updates, Path(cfg.config_path) if cfg.config_path else None)
        for k, v in updates.items():
            setattr(cfg, k, v)
        app.state.auth.reload()
        if any(k.startswith("history_") for k in updates):
            collector.archiver.reset()
        db.audit("dashboard", "settings_changed", None, {"keys": [k for k in updates if k not in settings_schema.SECRETS]})
        return [k for k in updates if settings_schema.FIELDS[k].get("restart")]

    @app.put("/api/settings")
    async def settings_put(request: Request):
        body = await request.json()
        updates = {}
        try:
            for k, v in body.items():
                f = settings_schema.FIELDS.get(k)
                if f is None:
                    raise ValueError(f"impostazione sconosciuta: {k}")
                if f["type"] == "secret":
                    if isinstance(v, dict) and v.get("clear"):
                        updates[k] = ""
                    elif isinstance(v, str) and v.strip():
                        updates[k] = v.strip()
                    continue
                val = config_store.coerce(k, v)
                if val != getattr(cfg, k):
                    updates[k] = val
            if not updates:
                return {"ok": True, "changed": [], "restart_required": []}
            restart = settings_apply(updates)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "changed": list(updates), "restart_required": restart}

    @app.post("/api/settings/password")
    async def settings_password(request: Request):
        from . import auth as _a
        body = await request.json()
        new = str(body.get("new") or "")
        a = app.state.auth
        if a.enabled and (cfg.auth_password or cfg.auth_password_hash) and not a.verify_password(str(body.get("current") or "")):
            raise HTTPException(403, "Password attuale errata.")
        if body.get("remove"):
            if not Auth_ok_to_remove(cfg, a):
                raise HTTPException(400, "Con un indirizzo di ascolto diverso da 127.0.0.1 non puoi rimuovere la password.")
            upd = {"auth_password_hash": "", "auth_password": ""}
        else:
            if len(new) < 8:
                raise HTTPException(400, "La password deve avere almeno 8 caratteri.")
            upd = {"auth_password_hash": _a.hash_password(new), "auth_password": ""}
        config_store.save(upd, Path(cfg.config_path) if cfg.config_path else None)
        for k, v in upd.items():
            setattr(cfg, k, v)
        a.reload()
        db.audit("dashboard", "password_changed" if not body.get("remove") else "password_removed", None, {})
        resp = JSONResponse({"ok": True, "auth": config_store.password_state(cfg)})
        if a.enabled and not body.get("remove"):
            resp.set_cookie("qoa_session", a.make_cookie(), max_age=cfg.auth_session_hours * 3600, httponly=True, samesite="strict")
        return resp

    @app.post("/api/settings/test-sql")
    def settings_test_sql():
        if cfg.demo:
            return {"ok": True, "detail": "Modalità demo: nessun SQL Server collegato."}
        from .sources import SqlServerSource
        src = SqlServerSource(cfg)
        try:
            conn = src.connect()
            row = conn.cursor().execute("SELECT @@SERVERNAME, SUSER_SNAME(), @@VERSION").fetchone()
            conn.close()
            return {"ok": True, "detail": f"Connesso a {row[0]} come {row[1]}. {str(row[2]).splitlines()[0]}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "detail": f"{type(e).__name__}: {str(e)[:300]}"}

    @app.post("/api/settings/restart")
    def settings_restart():
        if os.environ.get("QOA_SUPERVISED") != "1":
            return {"ok": False, "manual": True, "detail": "Il monitor non è avviato dal servizio: chiudilo e riavvialo a mano."}
        threading.Timer(1.0, lambda: os._exit(0)).start()   # the supervisor starts it again within seconds
        return {"ok": True, "detail": "Riavvio in corso: la pagina si ricarica da sola."}

    @app.get("/api/recurring")
    def recurring(days: int = Query(7, ge=1, le=30)):
        return analytics.recurring(db, days)

    @app.get("/api/ssas")
    def ssas_status():
        if cfg.demo:
            from . import ssas
            return ssas.demo()
        return db.get_kv("ssas") or {"ts": None, "servers": [], "configured": collector.ssas.enabled}

    @app.get("/api/maintenance")
    def maintenance_status():
        return db.get_kv("maintenance") or {}

    @app.get("/api/annotations")
    def annotations_list(minutes: int = Query(60, ge=1, le=43200), t0: float | None = None, t1: float | None = None):
        a, b = (t0, t1) if t0 is not None and t1 is not None else (time.time() - minutes * 60, time.time() + 60)
        return analytics.annotations(db, a, b)

    @app.post("/api/annotations")
    async def annotation_add(request: Request):
        body = await request.json()
        text = str(body.get("text") or "").strip()[:200]
        if not text:
            raise HTTPException(400, "text required")
        ts = float(body.get("ts") or time.time())
        author = getattr(request.state, "user", None) or "dashboard"
        if body.get("source") == "phone":
            author = f"{author} (telefono)"
        aid = db.execute("INSERT INTO annotations(ts,text,kind,author) VALUES(?,?,?,?)", (ts, text, "manual", author[:60]))
        return {"ok": True, "id": aid}

    @app.delete("/api/annotations/{aid}")
    def annotation_del(aid: int):
        db.execute("DELETE FROM annotations WHERE id=?", (aid,))
        return {"ok": True}

    @app.post("/api/notify/test")
    def notify_test(channel: str = ""):
        ch = collector.notifier.channels()
        if channel in ("webhook", "email"):   # v9.3: prova di un solo canale, con esito leggibile
            if not ch[channel]:
                return {"ok": False, "detail": "Teams non è configurato: manca l'URL del webhook." if channel == "webhook" else "Email non configurata: servono server SMTP e almeno un destinatario."}
            n = collector.notifier
            try:
                if channel == "webhook":
                    n._send_webhook("Prova da QOA", f"Messaggio di prova da Query Optimizer ({cfg.server}).", "info", n._link(None))
                else:
                    n._send_email("Prova da QOA", f"Messaggio di prova da Query Optimizer ({cfg.server}).", n._link(None))
            except Exception as e:  # noqa: BLE001
                msg = str(getattr(e, "reason", "") or e)
                for sec in (cfg.smtp_password, cfg.notify_webhook_url):
                    if sec:
                        msg = msg.replace(sec, "•••")
                return {"ok": False, "detail": f"Invio non riuscito: {msg[:300]}"}
            return {"ok": True, "detail": "Messaggio di prova inviato a Teams." if channel == "webhook" else f"Email di prova inviata a {', '.join(cfg.mail_to)}."}
        if not any(ch.values()):
            raise HTTPException(400, "nessun canale configurato (notify_webhook_url o smtp_host + mail_to)")
        collector.notifier.send("Test notifica", f"Messaggio di prova da Query Optimizer ({cfg.server}).", "critical", blocking=True)
        return {"channels": ch, "result": collector.notifier.sent[-2:]}

    @app.post("/api/notify/slack/test")
    def notify_slack_test():
        r = collector.notifier.slack.test()
        return JSONResponse(r, status_code=200 if r["ok"] else 400) if False else r

    @app.get("/api/notify/slack/status")
    def notify_slack_status():
        return collector.notifier.slack.status()

    @app.get("/api/reports")
    def reports_list():
        d = Path(cfg.db_path).parent / "reports"
        return sorted([f.name for f in d.glob("*.md")], reverse=True)[:60] if d.exists() else []

    @app.get("/api/reports/{name}")
    def report_get(name: str):
        f = Path(cfg.db_path).parent / "reports" / Path(name).name
        if not f.exists() or f.suffix != ".md":
            raise HTTPException(404, "report not found")
        return PlainTextResponse(f.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8")

    @app.post("/api/analyze")
    def analyze(kind: str, id: int):
        if kind not in ("blocking", "anomaly"):
            raise HTTPException(400, "kind must be blocking or anomaly")
        res = analyzer.enqueue(kind, id, source="manual")
        if not res["ok"]:
            raise HTTPException(503, res["error"])
        return res

    # ---- notifications panel + browser push
    def _sev_list(min_severity: str) -> list[str]:
        lvl = SEV_ORDER.get(min_severity, 1)
        return [k for k, v in SEV_ORDER.items() if v >= lvl]

    def _notif_item(r: dict) -> dict:
        r["details"] = json.loads(r["details"] or "{}") if isinstance(r["details"], str) else (r["details"] or {})
        d = describe(r)
        target = ("blocking", r["blocking_event_id"]) if r["blocking_event_id"] else ("anomaly", r["id"])
        if r["kind"] == "job_regression" and r["details"].get("job"):
            target = ("job", r["details"]["job"])
            ja_res = db.get_kv(f"jobanalysis:{target[1]}")
            if ja_res:
                r["analysis"], r["analysis_source"] = ja_res["analysis"], ja_res.get("source")
        job = analyzer.jobs.get(f"{target[0]}:{target[1]}")
        return {"id": r["id"], "ts": r["ts"], "kind": r["kind"], "severity": r["severity"], "title": d["title"],
                "what": d["what"], "hint": d["hint"], "read": bool(r["acknowledged"]),
                "blocking_event_id": r["blocking_event_id"], "ask_kind": target[0], "ask_id": target[1],
                "analysis": r.get("analysis"), "analysis_source": r.get("analysis_source"),
                "analysis_state": job["status"] if job else None, "analysis_error": job["error"] if job else None,
                "suggestions": suggest(r), "actions": analyzer.actions(*target),
                "silence_match": r["details"].get("job") or r["details"].get("head_program") or r["details"].get("db") or ""}

    @app.get("/api/notifications")
    def notifications(min_severity: str = "warning", unread_only: bool = False, minutes: int = Query(1440, ge=1, le=10080)):
        sev = _sev_list(min_severity)
        q = ",".join("?" * len(sev))
        rows = db.query(f"SELECT * FROM anomalies WHERE ts >= ? AND severity IN ({q})" + (" AND acknowledged=0" if unread_only else "")
                        + " ORDER BY ts DESC LIMIT 100", (since(minutes), *sev))
        unread = db.query(f"SELECT COUNT(*) c FROM anomalies WHERE ts >= ? AND severity IN ({q}) AND acknowledged=0", (since(minutes), *sev))[0]["c"]
        items = []
        for r in rows:
            try:
                items.append(_notif_item(r))
            except Exception as e:  # noqa: BLE001  one broken row must never take the whole panel down
                log.exception("notification %s could not be rendered", r.get("id"))
                items.append({"id": r["id"], "ts": r["ts"], "kind": r["kind"], "severity": r["severity"], "title": r["kind"],
                              "what": (r.get("message") or "") + f"  [dettaglio non disponibile: {type(e).__name__}]", "hint": "",
                              "read": bool(r["acknowledged"]), "blocking_event_id": r["blocking_event_id"], "ask_kind": "anomaly",
                              "ask_id": r["id"], "analysis": None, "analysis_source": None, "analysis_state": None,
                              "analysis_error": None, "suggestions": [], "actions": [], "silence_match": ""})
        return {"unread": unread, "items": items}

    @app.post("/api/notifications/read_all")
    def read_all(min_severity: str = "info"):
        sev = _sev_list(min_severity)
        db.execute(f"UPDATE anomalies SET acknowledged=1 WHERE severity IN ({','.join('?' * len(sev))})", tuple(sev))
        return {"ok": True}

    @app.get("/api/push/status")
    def push_status():
        return push.status()

    @app.post("/api/push/subscribe")
    async def push_subscribe(request: Request):
        try:
            push.subscribe(await request.json(), request.headers.get("user-agent", ""))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "subscriptions": push.count()}

    @app.post("/api/push/unsubscribe")
    async def push_unsubscribe(request: Request):
        push.unsubscribe((await request.json()).get("endpoint", ""))
        return {"ok": True}

    @app.post("/api/push/test")
    def push_test():
        res = push.send({"title": f"✅ Test notifica - {cfg.server}", "body": "Le notifiche push funzionano.",
                         "tag": "test", "severity": "info", "url": "/"})
        return {**res, "subscriptions": push.count(), "available": push.available}

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        return FileResponse(STATIC / "sw.js", media_type="application/javascript", headers={"Service-Worker-Allowed": "/"})

    @app.get("/api/audit")
    def audit(limit: int = 30, actor: str = ""):
        if actor:
            return db.query("SELECT * FROM audit WHERE actor=? ORDER BY ts DESC LIMIT ?", (actor, limit))
        return db.query("SELECT * FROM audit ORDER BY ts DESC LIMIT ?", (limit,))

    @app.get("/api/audit/actors")
    def audit_actors(days: int = Query(30, ge=1, le=365)):
        """Who did what: number of audited actions per person (kill, azioni guidate, impostazioni, accessi...)."""
        return db.query("SELECT actor, COUNT(*) n, MAX(ts) last_ts, SUM(action LIKE '%executed') executed FROM audit WHERE ts >= ? GROUP BY actor ORDER BY n DESC",
                        (time.time() - days * 86400,))

    @app.get("/api/requests/history")
    def req_history(minutes: int = Query(15, ge=1, le=1440), min_elapsed_s: int = 0):
        return db.query("SELECT * FROM requests WHERE ts >= ? AND elapsed_ms >= ? ORDER BY ts DESC LIMIT 1000",
                        (since(minutes), min_elapsed_s * 1000))

    @app.get("/api/session/{sid}")
    def session(sid: int):
        if live is None:
            from .live import demo_session
            return demo_session(db.get_kv("live") or {}, sid)
        sets = live.session_detail(sid)
        return {"session": sets[0], "locks": sets[1], "input_buffer": sets[2], "request": sets[3]}

    @app.post("/api/kill/request")
    async def kill_request(request: Request):
        body = await request.json()
        try:
            sid = int(body.get("session_id"))
        except (TypeError, ValueError):
            raise HTTPException(400, "session_id required")
        try:
            return guard.request(sid, str(body.get("reason") or "Richiesto dalla dashboard"), bool(body.get("force")))
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)

    @app.post("/api/kill/confirm")
    async def kill_confirm(request: Request):
        body = await request.json()
        try:
            return guard.confirm(str(body.get("token") or ""))
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)

    # ---- v5.4: incidents, forecast, dynamic baselines, guided actions
    from . import baselines as _bl, forecast as _fc, incidents as _inc

    def _incident_actions(inc: dict) -> list[dict]:
        """Actions that make sense for this incident. Only proposals: each one still needs request -> preview -> confirm."""
        out, seen = [], set()
        for c in inc["chain"]:
            if c["kind"] not in ("blocking", "open_transaction"):
                continue
            rows = db.query("SELECT details FROM anomalies WHERE id=?", (c["id"],))
            d = json.loads(rows[0]["details"] or "{}") if rows else {}
            sid = d.get("head_session") or d.get("session_id")
            if sid and ("kill", sid) not in seen:
                seen.add(("kill", sid))
                out.append({"kind": "kill", "params": {"session_id": sid},
                            "label": f"Termina la sessione {sid} ({'testa del blocco' if c['kind'] == 'blocking' else 'transazione aperta da sessione inattiva'})",
                            "enabled": cfg.allow_kill, "why": None if cfg.allow_kill else "Il kill è disattivato nelle impostazioni."})
        jobs = {e.split(":", 1)[1] for e in inc["entities"] if e.startswith("job:")}
        for it in _fc.forecast(db, cfg)["jobs"]:
            if it["job"] in jobs or any(c["job"] in jobs for c in it.get("conflicts", [])):
                for r in it.get("remedies", []):
                    a = r.get("action")
                    if a and a["kind"] == "job_reschedule" and ("rs", a["job"]) not in seen:
                        seen.add(("rs", a["job"]))
                        out.append({"kind": "job_reschedule", "params": {k: a[k] for k in ("job", "schedule", "to")}, "label": a["label"],
                                    "enabled": cfg.allow_actions, "why": None if cfg.allow_actions else "Le azioni guidate sono disattivate nelle impostazioni."})
        dbs = {e.split(":", 1)[1] for e in inc["entities"] if e.startswith("db:")}
        for ss in ((db.get_kv("maintenance") or {}).get("stale_stats") or [])[:30]:
            related = ss.get("db") in dbs or any(j.split("_")[-1].lower() in (ss.get("tbl") or "").lower() for j in jobs)
            if related and ("st", ss["tbl"]) not in seen and ({"plan_regression", "job_regression"} & set(inc["kinds"])):
                seen.add(("st", ss["tbl"]))
                out.append({"kind": "update_stats", "params": {"db": ss["db"], "table": ss["tbl"]},
                            "label": f"Aggiorna statistiche {ss['db']}.{ss['tbl']}", "enabled": cfg.allow_actions,
                            "why": None if cfg.allow_actions else "Le azioni guidate sono disattivate nelle impostazioni."})
        return out

    @app.get("/api/incidents")
    def incidents_list(days: int = Query(14, ge=1, le=365)):
        return _inc.listing(db, days)

    @app.get("/api/incidents/{iid}")
    def incident_get(iid: int):
        x = _inc.get(db, iid)
        if not x:
            raise HTTPException(404, "incidente non trovato")
        x["actions"] = _incident_actions(x)
        x["diagnosis"] = db.get_kv(f"incident_diag:{iid}")
        x["diagnosis_actions"] = analyzer.actions("incident", iid) if x["diagnosis"] else []
        x["diagnosis_job"] = analyzer.jobs.get(f"incident:{iid}")
        return x

    @app.post("/api/incidents/{iid}/diagnose")
    def incident_diagnose(iid: int):
        """Claude diagnosis on request only (never automatic). Its suggested actions stay proposals: they run only via request -> preview -> confirm."""
        x = _inc.get(db, iid)
        if not x:
            raise HTTPException(404, "incidente non trovato")
        res = analyzer.enqueue("incident", iid, reason=f"Incidente: {x['title']}. Causa probabile (regole): {x.get('root_cause') or 'n/d'}", source="manual")
        if not res["ok"]:
            raise HTTPException(503, res["error"])
        db.audit("dashboard", "incident_diagnose_requested", None, {"incident": iid})
        return res

    @app.post("/api/incidents/{iid}/resolve")
    async def incident_resolve(iid: int, request: Request):
        b = await request.json()
        try:
            r = _inc.resolve(db, iid, str(b.get("outcome") or ""), str(b.get("cause") or ""), str(b.get("action") or ""))
            if r["outcome"] == "falso allarme" and r.get("case_key"):       # v9.5: più falsi allarmi uguali, una proposta
                from . import noise
                r["noise"] = next(iter(noise.proposals(db, cfg, case=r["case_key"])), None)
            return r
        except KeyError:
            raise HTTPException(404, "incidente non trovato")
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/incidents-range")
    def incidents_range(t0: float, t1: float):
        return _inc.in_range(db, t0, min(t1, t0 + 8 * 86400))

    @app.get("/api/incidents-patterns")
    def incidents_patterns(days: int = Query(60, ge=7, le=365)):
        return _inc.patterns(db, days)

    @app.get("/api/incidents/{iid}/summary")
    def incident_summary(iid: int):
        t = _inc.summary_text(db, iid, cfg.server)
        if t is None:
            raise HTTPException(404, "incidente non trovato")
        return {"text": t}

    # ---- v6.0: dependency map, what-if / capacity, long-term history
    from . import archive as _arch, deps as _deps, whatif as _wi

    @app.get("/api/deps")
    def deps_list(q: str = "", kind: str = ""):
        g = _deps.graph_from_db(db, cfg)
        return {"summary": g.to_dict(), "nodes": _deps.find(g, q, kind), "ts": (db.get_kv("deps") or {}).get("ts"),
                "errors": (db.get_kv("deps") or {}).get("errors", {})}

    @app.get("/api/deps/impact")
    def deps_impact(node: str):
        r = _deps.impact(_deps.graph_from_db(db, cfg), node.lower())
        if r is None:
            raise HTTPException(404, "nodo non trovato")
        return r

    @app.post("/api/whatif")
    async def whatif_post(request: Request):
        b = await request.json()
        try:
            return _wi.simulate(db, cfg, str(b.get("job") or ""), str(b.get("to") or ""), b.get("weekday"))
        except KeyError:
            raise HTTPException(404, "job non trovato")
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/whatif/suggest")
    def whatif_suggest(job: str):
        try:
            return _wi.suggest(db, cfg, job)
        except KeyError:
            raise HTTPException(404, "job non trovato")

    @app.get("/api/capacity/growth")
    def capacity_growth():
        return {"jobs": _wi.growth(db)[:40], "profile": __import__("query_optimizer.job_analysis", fromlist=["x"]).load_profile(db)}

    @app.get("/api/plans")
    def plans_get():
        qs = db.get_kv("querystore") or {}
        return {"querystore": {k: qs.get(k) for k in ("ts", "enabled_dbs", "off_dbs", "errors")}, "regressions": qs.get("regressions", []),
                "indexes": db.get_kv("indexes") or {}, "missing_indexes": (db.get_kv("maintenance") or {}).get("missing_indexes", [])}

    @app.get("/api/welcome")
    def welcome_get(request: Request):
        """v9: finestra di benvenuto al primo avvio (se QOA non è stato configurato dal Setup)."""
        from . import config_store as _cs
        raw = _cs.read_raw(_cs.config_path())
        show = (getattr(request.state, "role", "admin") == "admin" and not db.get_kv("welcome_done") and not raw.get("auth_password_hash")
                and not (ROOT / "data" / "setup.log").exists() and not cfg.demo)
        return {"show": bool(show), "server": cfg.server, "port": cfg.port}

    @app.post("/api/welcome")
    async def welcome_post(request: Request):
        from .firstrun import apply_setup
        b = await request.json()
        db.set_kv("welcome_done", {"ts": time.time()})
        if b.get("action") == "dismiss":
            return {"ok": True}
        pw = str(b.get("password") or "")
        if pw and len(pw) < 8:
            raise HTTPException(400, "la password deve avere almeno 8 caratteri")
        log = await asyncio.to_thread(apply_setup, b)
        db.audit("dashboard", "first_run_setup", None, {"server": b.get("server"), "phone": bool(b.get("phone"))})
        return {"ok": True, "log": log}

    @app.get("/api/servers")
    def servers_get():
        from .frozen import FROZEN
        f = ROOT / "servers.json"
        d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        return {"exists": f.exists(), "servers": d.get("servers", []), "common": d.get("common", {}), "frozen": FROZEN, "port": cfg.port, "server": cfg.server}

    @app.post("/api/servers")
    async def servers_set(request: Request):
        import re as _re
        b = await request.json()
        rows, seen_n, seen_p = [], set(), set()
        for s in b.get("servers") or []:
            name, server = str(s.get("name", "")).strip(), str(s.get("server", "")).strip()
            try:
                port = int(s.get("port"))
            except (TypeError, ValueError):
                raise HTTPException(400, f"porta non valida per {name or server}")
            if not _re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name):
                raise HTTPException(400, f"nome «{name}» non valido: lettere, numeri, - e _")
            if not server:
                raise HTTPException(400, f"manca il server per {name}")
            if not 1 <= port <= 65535 or port in seen_p or name.lower() in seen_n:
                raise HTTPException(400, f"porta o nome ripetuti/non validi ({name}:{port})")
            seen_n.add(name.lower()); seen_p.add(port)
            rows.append({"name": name, "server": server, "port": port})
        f = ROOT / "servers.json"
        if len(rows) < 2:
            if f.exists():
                f.unlink()
            db.audit("dashboard", "servers_single", None, {})
            return {"ok": True, "multi": False, "note": "Un solo server: QOA torna a un'istanza unica al prossimo riavvio."}
        old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        f.write_text(json.dumps({"common": old.get("common", {}), "servers": rows}, indent=2), encoding="utf-8")
        db.audit("dashboard", "servers_saved", None, {"n": len(rows)})
        return {"ok": True, "multi": True, "note": "Salvato. Riavvia QOA (icona → Esci, poi riaprilo): partirà un'istanza per ogni server e la scheda Server li mostrerà insieme."}

    @app.get("/api/fleet")
    def fleet_get():
        from . import fleet, health, __version__ as _v
        hs = health.summary(db, cfg, collector)
        inc = [{"id": i["id"], "title": i["title"], "severity": i["severity"], "last_ts": i["last_ts"]}
               for i in _inc.listing(db, 1) if i.get("status") == "open"][:10]
        local = {"name": cfg.server or "questo server", "url": "", "local": True, "ok": True, "version": _v,
                 "collector_age_sec": (time.time() - collector.last_ok) if collector.last_ok else None,
                 "summary": {"level": hs["level"], "headline": hs["headline"], "items": hs["items"][:6]}, "incidents": inc}
        return fleet.collect(cfg, local)

    # ---- v6.0.1: updates with rollback (administrators only; see updater.py)
    from . import updater as _upd

    from . import selfupdate as _su

    @app.get("/api/update/gh")
    def gh_status(force: bool = False):
        return _su.status(cfg, force=False)

    @app.post("/api/update/gh/check")
    def gh_check():
        return _su.status(cfg, force=True)

    @app.post("/api/update/gh/install")
    def gh_install():
        r = _su.install(cfg)
        db.audit("dashboard", "selfupdate_install", None, {"to": _su.status(cfg).get("latest"), "ok": r.get("ok")})
        return r

    @app.post("/api/update/gh/ack")
    def gh_ack():
        _su.ack_result()
        return {"ok": True}

    @app.post("/api/update/gh/prompted")
    async def gh_prompted(request: Request):
        _su.mark_prompted(str((await request.json()).get("version") or ""))
        return {"ok": True}

    @app.post("/api/update/gh/later")
    async def gh_later(request: Request):
        try:
            h = float((await request.json()).get("hours") or 24)
        except Exception:  # noqa: BLE001
            h = 24
        _su.snooze(max(1, min(h, 24 * 14)))
        return {"ok": True}

    @app.post("/api/update/gh/skip")
    async def gh_skip(request: Request):
        v = str((await request.json()).get("version") or "")
        if v:
            _su.skip(v)
        return {"ok": True}

    @app.get("/api/update/backups")
    def update_backups():
        return {"version": __version__, "backups": _upd.list_backups(ROOT)}

    @app.post("/api/update")
    async def update_apply(request: Request, force: bool = False):
        data = await request.body()
        try:
            r = _upd.apply(ROOT, data, force=force)
        except _upd.UpdateError as e:
            raise HTTPException(400, str(e))
        db.audit("dashboard", "update_applied" if r["ok"] else "update_rolled_back", None, {k: r.get(k) for k in ("from", "to", "backup")})
        return r

    @app.post("/api/update/rollback")
    async def update_rollback(request: Request):
        b = await request.json()
        try:
            r = _upd.rollback(ROOT, b.get("name"))
        except _upd.UpdateError as e:
            raise HTTPException(400, str(e))
        db.audit("dashboard", "update_rollback", None, {"to": r["to"], "backup": r["backup"]})
        return r

    @app.get("/api/archive/status")
    def archive_status():
        return collector.archiver.status()

    @app.post("/api/archive/sync")
    def archive_sync():
        return collector.archiver.sync()

    @app.post("/api/archive/migrate")
    async def archive_migrate(request: Request):
        """Copy the whole history into the other backend and verify the counts. With switch=true the setting is changed only if every count matches."""
        b = await request.json()
        target = str(b.get("to") or "")
        try:
            r = collector.archiver.migrate_to(target)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": collector.archiver._clean(f"{type(e).__name__}: {e}")}, status_code=500)
        if r["ok"] and b.get("switch"):
            if not cfg.demo or cfg.config_path:
                config_store.save({"history_backend": target}, Path(cfg.config_path) if cfg.config_path else None)
            cfg.history_backend = target
            collector.archiver.reset()
            r["switched"] = True
        db.audit("dashboard", "history_migrate", None, {"to": target, "ok": r["ok"], "switched": bool(r.get("switched"))})
        return r

    @app.post("/api/archive/restore")
    def archive_restore():
        try:
            return collector.archiver.restore_local()
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": collector.archiver._clean(f"{type(e).__name__}: {e}")}, status_code=500)

    @app.get("/api/archive/job-history")
    def archive_job_history(job: str, days: int = Query(365, ge=1, le=3650)):
        if not collector.archiver.enabled():
            raise HTTPException(400, "lo storico a lungo termine è spento")
        return collector.archiver.job_history(job, days)

    @app.get("/api/health/summary")
    def health_summary():
        from . import health
        return health.summary(db, cfg, collector)

    @app.post("/api/health/snooze")
    async def health_snooze(request: Request):
        """Hide an item of the «stato in breve» for a while; it comes back if something newer happens (marker)."""
        b = await request.json()
        key = str(b.get("key") or "").strip()
        if not key:
            raise HTTPException(400, "key required")
        hours = min(max(float(b.get("hours") or 24), 0.1), 24 * 30)
        db.snooze_health(key, hours, float(b.get("marker") or 0), str(b.get("label") or ""))
        db.audit("dashboard", "health_snoozed", None, {"key": key, "hours": hours})
        return {"ok": True}

    @app.post("/api/health/restore")
    async def health_restore(request: Request):
        b = await request.json() if (await request.body()) else {}
        key = str(b.get("key") or "")
        db.execute("DELETE FROM health_snooze WHERE key=?" if key else "DELETE FROM health_snooze", (key,) if key else ())
        return {"ok": True}

    @app.get("/api/eta")
    def eta_get():
        from . import eta as _eta
        return {"ts": time.time(), "jobs": _fc.forecast(db, cfg)["jobs"], "queries": _eta.running_queries(db)}

    @app.get("/api/upcoming")
    def upcoming_get(hours: float = Query(6, ge=1, le=48)):
        from . import upcoming as _up
        return _up.upcoming(db, hours)

    @app.get("/api/forecast")
    def forecast_get():
        return _fc.forecast(db, cfg)

    @app.get("/api/baselines/summary")
    def baselines_summary():
        return _bl.summary(db)

    @app.get("/api/baselines/band")
    def baselines_band(metric: str, t0: float, t1: float):
        if metric not in _bl.METRICS or t1 - t0 > 8 * 86400:
            raise HTTPException(400, "metrica o intervallo non validi")
        return _bl.band(db, metric, t0, t1, 300 if t1 - t0 > 6 * 3600 else 60)

    @app.post("/api/actions/request")
    async def action_request(request: Request):
        b = await request.json()
        try:
            return gactions.request(str(b.get("kind") or ""), b.get("params") or {}, str(b.get("reason") or ""), b.get("incident_id"))
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)

    @app.post("/api/actions/confirm")
    async def action_confirm(request: Request):
        b = await request.json()
        try:
            return gactions.confirm(str(b.get("token") or ""))
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)

    @app.get("/api/actions/log")
    def action_log(limit: int = 50):
        return db.query("SELECT * FROM audit WHERE action LIKE 'kill_%' OR action LIKE 'update_stats_%' OR action LIKE 'job_reschedule_%' "
                        "OR action LIKE 'incident_%' ORDER BY ts DESC LIMIT ?", (limit,))

    @app.get("/api/top-queries")
    def top_queries(n: int = 20, order: str = "cpu"):
        if live is None:
            raise HTTPException(400, "not available in demo mode")
        return live.top_queries(n, order)

    @app.exception_handler(Exception)
    async def err(_, exc: Exception):
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=500)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    from . import v7api as _v7
    _v7.register(app, db, cfg, collector, analyzer)
    from . import v95api as _v95
    _v95.register(app, db, cfg, settings_apply)
    from . import v99api as _v99
    _v99.register(app, db, cfg, collector, push, analyzer)
    from . import nowapi as _now
    _now.register(app, db, cfg)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(status_code=204)

    from .pbi import api as _pbi_api
    _pbi_api.register(app, pbi)
    app.state.pbi = pbi

    from . import mobile as _mobile      # v8.2: app per telefono (/m/)
    _mobile.register(app, cfg, db, collector, push, pbi)

    @app.get("/")
    def home():
        """v8: finestra iniziale «in quale strumento vuoi entrare» (SQL Server / Power BI)."""
        return FileResponse(STATIC / "home.html")

    @app.get("/sql")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/pbi")
    def pbi_page():
        return FileResponse(STATIC / "pbi.html")

    return app
