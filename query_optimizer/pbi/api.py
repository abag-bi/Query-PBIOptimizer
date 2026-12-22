"""API REST della sezione Power BI (/api/pbi/...). Le GET leggono solo il file locale; le azioni (refresh, avvio job,
pipeline, mapping) richiedono il ruolo operatore, login e import il ruolo amministratore (vedi users.ADMIN_PREFIXES)."""
from __future__ import annotations

import csv
import io
import json
import time

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, Response


def _actor() -> str:
    try:
        from ..users import CURRENT
        return CURRENT.get() or "dashboard"
    except Exception:  # noqa: BLE001
        return "dashboard"


def register(app: FastAPI, eng) -> None:
    def guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except KeyError:
            raise HTTPException(404, "dataset non trovato") from None
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/pbi/overview")
    def overview(request: Request, hours: int = Query(24, ge=1, le=336)):
        etag, data = eng.overview(hours)
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        return Response(json.dumps(data, default=str, separators=(",", ":")), media_type="application/json", headers={"ETag": etag})

    @app.get("/api/pbi/status")
    def status():
        _, auth = eng.client()
        return {"auth": auth, "poll": eng.db.get_kv("pbi_status") or {}, "enabled": eng.cfg.pbi_enabled, "demo": eng.demo,
                "rs": eng.cfg.pbi_rs_enabled, "auto_orchestrate": eng.cfg.pbi_auto_orchestrate}

    @app.post("/api/pbi/poll")
    def poll():
        return {"task": eng.poll_now()}

    @app.get("/api/pbi/task/{tid}")
    def task(tid: str):
        t = eng.tasks.get(tid)
        if not t:
            raise HTTPException(404, "attività sconosciuta")
        return t

    # ---- dataset
    @app.get("/api/pbi/datasets")
    def datasets(q: str = "", monitored: bool = False):
        return eng.datasets(q, monitored)

    @app.post("/api/pbi/browse")
    def browse():
        return {"task": eng.tasks.start("browse", eng.browse)}

    @app.post("/api/pbi/datasets/monitor")
    async def monitor(request: Request):
        b = await request.json()
        ids = [str(x) for x in (b.get("ids") or [])][:2000]
        n = eng.set_monitored(ids, bool(b.get("on", True)))
        eng.db.audit(_actor(), "pbi_monitor", None, {"ids": len(ids), "on": bool(b.get("on", True))})
        return {"ok": True, "changed": n}

    # «:path»: gli id dei report di Report Server contengono «/» (rs:/Finance/...). Il contesto va prima, o lo prenderebbe la scheda
    @app.get("/api/pbi/dataset/{did:path}/context")
    def context(did: str, ts: float | None = None):
        return guard(eng.context, did, ts)

    @app.get("/api/pbi/dataset/{did:path}")
    def dataset(did: str):
        return guard(eng.dataset_detail, did)

    @app.post("/api/pbi/dataset/{did:path}/tables")
    def tables(did: str, force: bool = False):
        if not eng.store.dataset(did):
            raise HTTPException(404, "dataset non trovato")
        return {"task": eng.tasks.start("tables", eng.tables_jobs, did, force)}

    @app.post("/api/pbi/dataset/{did:path}/refresh")
    def refresh(did: str):
        return {"ok": True, "request_id": guard(eng.trigger_refresh, did, _actor())}

    @app.post("/api/pbi/dataset/{did:path}/pipeline")
    def pipeline(did: str, force: bool = False):
        return {"task": guard(eng.run_pipeline, did, force, _actor())}

    @app.post("/api/pbi/dataset/{did:path}/link-all")
    def link_all(did: str):
        return {"ok": True, "linked": guard(eng.link_all, did)}

    @app.post("/api/pbi/dataset/{did:path}/link")
    async def link(did: str, request: Request):
        b = await request.json()
        if b.get("remove"):
            eng.store.del_dataset_table(did, b.get("schema") or "dbo", b["table"])
        else:
            eng.store.add_dataset_table(did, b.get("schema") or "dbo", b["table"])
        eng.db.execute("DELETE FROM kv WHERE k=?", (f"pbi_tj:{did}",))
        return {"ok": True}

    @app.post("/api/pbi/job/start")
    async def start_job(request: Request):
        b = await request.json()
        job = str(b.get("job") or "").strip()
        if not job:
            raise HTTPException(400, "job mancante")
        guard(eng.start_job, job, _actor())
        return {"ok": True}

    # ---- mapping
    @app.get("/api/pbi/mappings")
    def mappings(q: str = "", db: str = "", limit: int = Query(2000, ge=1, le=20000)):
        return eng.store.mappings([db] if db else None, q, limit)

    @app.post("/api/pbi/mappings")
    async def mapping_save(request: Request):
        b = await request.json()
        mid = guard(eng.store.upsert_mapping, b)
        eng.store.log("MAPPING_SAVE", "INFO", f"{b.get('database_name')}.{b.get('schema_name')}.{b.get('table_name')} → {b.get('job_name') or b.get('proc_name') or 'vista'}",
                      actor=_actor())
        return {"ok": True, "mapping_id": mid}

    @app.delete("/api/pbi/mappings/{mid}")
    def mapping_del(mid: int):
        n = eng.store.delete_mapping(mid)
        eng.store.log("MAPPING_DELETE", "INFO", f"mapping {mid} eliminato", actor=_actor())
        return {"ok": bool(n)}

    # ---- discovery
    @app.get("/api/pbi/databases")
    def databases():
        try:
            return eng.sql.get_available_databases()
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"SQL Server non raggiungibile: {str(e)[:200]}") from None

    @app.post("/api/pbi/discovery")
    async def discovery(request: Request):
        b = await request.json()
        dbs = [str(x) for x in (b.get("databases") or [])][:200]
        if not dbs:
            raise HTTPException(400, "scegli almeno un database")
        return {"task": eng.tasks.start("discovery", eng.discovery, dbs)}

    @app.post("/api/pbi/discovery/import")
    async def discovery_import(request: Request):
        b = await request.json()
        n = eng.import_discovered(b.get("rows") or [], bool(b.get("overwrite")))
        return {"ok": True, "imported": n}

    # ---- log
    @app.get("/api/pbi/logs")
    def logs(limit: int = Query(300, ge=1, le=5000), dataset_id: str = "", status: str = "", q: str = ""):
        return eng.store.logs(limit, dataset_id or None, status or None, q)

    @app.get("/api/pbi/logs.csv")
    def logs_csv(dataset_id: str = "", status: str = "", q: str = ""):
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["ora", "evento", "esito", "workspace", "dataset", "tabella", "job", "tentativo", "messaggio", "utente"])
        for r in eng.store.logs(5000, dataset_id or None, status or None, q):
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])), r["event_type"], r["status"], r.get("workspace_name") or "",
                        r.get("dataset_name") or r.get("dataset_id") or "", f"{r['schema_name'] or ''}.{r['table_name'] or ''}".strip("."), r["job_name"] or "",
                        r["attempt"] or "", r["message"] or "", r["actor"] or ""])
        return PlainTextResponse("﻿" + buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=pbi_log.csv"})

    # ---- v8.1: scadenze, silenzi, azioni multiple, analisi
    @app.post("/api/pbi/dataset/{did:path}/meta")
    async def meta(did: str, request: Request):
        return guard(eng.set_meta, did, await request.json(), _actor())


    @app.post("/api/pbi/mute")
    async def mute(request: Request):
        b = await request.json()
        ids = [str(x) for x in (b.get("ids") or [])][:500]
        return {"ok": True, "muted": eng.mute(ids, float(b.get("hours") or 0), _actor(), str(b.get("note") or ""))}

    @app.post("/api/pbi/bulk")
    async def bulk(request: Request):
        b = await request.json()
        ids = [str(x) for x in (b.get("ids") or [])][:200]
        action = str(b.get("action") or "")
        if action not in ("refresh", "pipeline") or not ids:
            raise HTTPException(400, "azione o dataset mancanti")
        eng.db.audit(_actor(), "pbi_bulk_" + action, None, {"ids": len(ids)})
        return {"task": eng.tasks.start("bulk", eng.bulk, action, ids, _actor())}

    @app.get("/api/pbi/errors")
    def errors(days: int = Query(14, ge=1, le=90)):
        from .insights import error_groups
        return error_groups(eng.db, days)

    @app.get("/api/pbi/heatmap")
    def heatmap(days: int = Query(28, ge=7, le=90)):
        from .insights import heatmap as hm
        return hm(eng.db, days)

    @app.get("/api/pbi/impact")
    def impact(job: str):
        from .insights import impact as imp
        return imp(eng.db, job)

    @app.get("/api/pbi/datasets.csv")
    def datasets_csv():
        _, ov = eng.overview(24)
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["workspace", "dataset", "stato", "ultimo refresh", "durata min", "mediana min", "falliti 7g", "refresh 7g", "scadenza", "stato scadenza", "referente", "errore"])
        f = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else ""  # noqa: E731
        for d in ov["datasets"]:
            s = d.get("sla") or {}
            w.writerow([d["workspace_name"], d["dataset_name"], d["status"], f(d["start_ts"]), d["dur_min"] or "", d["median_min"] or "", d["fails_7d"], d["runs_7d"],
                        s.get("deadline") or "", s.get("state") or "", d.get("contact") or "", (d.get("error") or "")[:300]])
        return PlainTextResponse("\ufeff" + buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=pbi_dataset.csv"})

    # ---- Report Server
    @app.get("/api/pbi/reports")
    def reports(hours: int = Query(24, ge=1, le=24 * 90)):
        from .rs import report_stats
        return report_stats(eng.db, hours, eng.cfg.pbi_slow_report_sec)

    # ---- login / import (amministratore)
    @app.post("/api/pbi/auth/device")
    def auth_device():
        r = guard(eng.auth_device)
        eng.db.audit(_actor(), "pbi_login_start", None, {"mode": eng.cfg.pbi_auth_mode})
        return r

    @app.post("/api/pbi/auth/logout")
    def auth_logout():
        eng.auth_logout()
        eng.db.audit(_actor(), "pbi_logout", None, {})
        return {"ok": True}

    @app.post("/api/pbi/auth/test")
    def auth_test():
        c, st = eng.client()
        if c is None:
            return {"ok": False, "error": st.get("why")}
        try:
            return {"ok": True, "workspaces": len(c.list_workspaces())}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)[:300]}

    @app.post("/api/pbi/import-legacy")
    async def import_legacy(request: Request):
        b = await request.json()
        path = str(b.get("path") or "").strip().strip('"')
        if not path:
            raise HTTPException(400, "indica il percorso di orchestrator.db")
        r = guard(eng.store.import_legacy, path)
        eng.db.audit(_actor(), "pbi_import_legacy", None, r)
        eng._ov_cache = None
        return r
