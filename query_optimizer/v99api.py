"""v9.9: API della pagina «Salute di QOA»."""
from __future__ import annotations

import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response

from . import selfcheck
from .storage import Storage


def register(app: FastAPI, db: Storage, cfg, collector, push=None, analyzer=None) -> None:

    @app.get("/api/selfcheck")
    def selfcheck_get():
        return selfcheck.report(db, cfg, collector, push, analyzer)

    @app.post("/api/selfcheck/reconnect")      # POST: serve il ruolo operatore (vedi users.required_role)
    def selfcheck_reconnect():
        if collector._thread is None:
            raise HTTPException(409, "La raccolta non è attiva in questo programma.")
        detail = collector.reconnect()
        db.audit("dashboard", "collector_reconnect", None, {})
        return {"ok": True, "detail": detail}

    @app.get("/api/selfcheck/export")          # solo amministratore (users.required_role)
    def selfcheck_export():
        data = selfcheck.export_zip(db, cfg, collector, push, analyzer)
        db.audit("dashboard", "diagnostics_exported", None, {})
        name = f"qoa-diagnostica-{time.strftime('%Y%m%d-%H%M')}.zip"
        return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})
