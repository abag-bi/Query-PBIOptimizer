"""v9.9: GET /api/now, «perché il server è lento adesso?» (vedi whynow.py)."""
from __future__ import annotations

import time

from . import whynow


def register(app, db, cfg) -> None:
    @app.get("/api/now")
    def now_get():
        return whynow.explain(db, cfg, time.time())
