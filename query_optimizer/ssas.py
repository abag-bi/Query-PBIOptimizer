"""Optional SSAS (Analysis Services) monitoring through the DMVs ($SYSTEM.DISCOVER_*). Needs `pyadomd` + the ADOMD.NET
client library (see README); without them the card simply says so. Polling runs in a background thread, read-only."""
from __future__ import annotations

import logging
import sys
import threading
import time

from .config import Config

log = logging.getLogger("qoa.ssas")

QUERIES = {
    "sessions": "SELECT SESSION_ID, SESSION_USER_NAME, SESSION_CURRENT_DATABASE, SESSION_STATUS, SESSION_ELAPSED_TIME_MS, "
                "SESSION_CPU_TIME_MS, SESSION_LAST_COMMAND FROM $SYSTEM.DISCOVER_SESSIONS",
    "commands": "SELECT SESSION_SPID, COMMAND_ELAPSED_TIME_MS, COMMAND_CPU_TIME_MS, COMMAND_TEXT FROM $SYSTEM.DISCOVER_COMMANDS",
    "jobs": "SELECT JOB_ID, JOB_DESCRIPTION, JOB_START_TIME, JOB_STATUS, JOB_SESSION_ID FROM $SYSTEM.DISCOVER_JOBS",
}


def _default_runner(conn_str: str, adomd_path: str = ""):
    if adomd_path and adomd_path not in sys.path:
        sys.path.append(adomd_path)
    from pyadomd import Pyadomd  # noqa: WPS433 (optional dependency)

    def run(query: str) -> list[dict]:
        with Pyadomd(conn_str) as conn:
            with conn.cursor().execute(query) as cur:
                cols = [c.name for c in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
    return run


class SsasMonitor:
    def __init__(self, cfg: Config, db, raise_fn):
        self.cfg, self.db, self.raise_fn = cfg, db, raise_fn
        self._last = 0.0
        self._busy = False
        self.runner_factory = _default_runner  # replaceable in tests

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.ssas_servers)

    def maybe_poll(self, now: float) -> None:
        if not self.enabled or self._busy or now - self._last < self.cfg.ssas_refresh_sec:
            return
        self._last, self._busy = now, True
        threading.Thread(target=self._poll, args=(now,), daemon=True, name="ssas-poll").start()

    def _poll(self, now: float) -> None:
        servers = []
        try:
            for s in self.cfg.ssas_servers:
                name, conn = s.get("name") or s.get("connection", "ssas"), s.get("connection", "")
                item: dict = {"name": name, "ok": False, "error": None}
                try:
                    run = self.runner_factory(conn, self.cfg.ssas_adomd_path)
                    for key, q in QUERIES.items():
                        try:
                            item[key] = run(q)
                        except Exception as e:  # noqa: BLE001  (e.g. no admin rights on one DMV)
                            item[key] = []
                            item.setdefault("warnings", []).append(f"{key}: {str(e)[:120]}")
                    item["ok"] = True
                    self._alerts(name, item, now)
                except ImportError:
                    item["error"] = "pyadomd/ADOMD.NET non installati (vedi README, sezione SSAS)"
                except Exception as e:  # noqa: BLE001
                    item["error"] = f"{type(e).__name__}: {str(e)[:200]}"
                servers.append(item)
            self.db.set_kv("ssas", {"ts": now, "servers": servers})
        finally:
            self._busy = False

    def _alerts(self, name: str, item: dict, now: float) -> None:
        limit = self.cfg.ssas_long_min * 60_000
        for c in item.get("commands", []):
            el = c.get("COMMAND_ELAPSED_TIME_MS") or 0
            key = f"ssas:{name}:{c.get('SESSION_SPID')}:{(c.get('COMMAND_TEXT') or '')[:40]}"
            if el >= limit and self.raise_fn is not None:
                self.raise_fn({"kind": "ssas_long", "severity": "warning", "key": key,
                               "message": f"SSAS {name}: comando in corso da {el/60000:.0f} min (sessione {c.get('SESSION_SPID')})",
                               "details": {"server": name, "spid": c.get("SESSION_SPID"), "elapsed_min": el / 60000,
                                           "text": (c.get("COMMAND_TEXT") or "")[:400]}}, now)


def demo() -> dict:
    return {"ts": time.time(), "servers": [{
        "name": "AMLSQLBI (SSAS demo)", "ok": True, "error": None,
        "sessions": [{"SESSION_ID": "A1", "SESSION_USER_NAME": "ECRMITALIA\\powerbi", "SESSION_CURRENT_DATABASE": "Amilon_Vendite",
                      "SESSION_STATUS": 1, "SESSION_ELAPSED_TIME_MS": 1_200_000, "SESSION_CPU_TIME_MS": 90_000, "SESSION_LAST_COMMAND": "EVALUATE ..."}],
        "commands": [{"SESSION_SPID": 4411, "COMMAND_ELAPSED_TIME_MS": 840_000, "COMMAND_CPU_TIME_MS": 600_000, "COMMAND_TEXT": "<Refresh> Amilon_Vendite"}],
        "jobs": []}]}
