"""Controlled actions (KILL) with guard rails: disabled by default, two-step confirmation, full audit trail."""
from __future__ import annotations

import getpass
import secrets
import time

from . import sql_queries as Q
from .config import Config
from .live import LiveSql
from .sources import _job_from_program
from .storage import Storage


def _actor() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return "unknown"


class KillGuard:
    def __init__(self, cfg: Config, db: Storage, live: LiveSql):
        self.cfg, self.db, self.live = cfg, db, live

    def _preview(self, sid: int) -> dict | None:
        sets = self.live.run(Q.KILL_PREVIEW_SQL.format(sid=int(sid)))
        return sets[0][0] if sets and sets[0] else None

    def _refuse(self, sid: int, why: str, extra: dict | None = None) -> dict:
        self.db.audit(_actor(), "kill_refused", sid, {"reason": why, **(extra or {})})
        return {"ok": False, "refused": True, "reason": why, **(extra or {})}

    def request(self, session_id: int, reason: str, force: bool = False) -> dict:
        if not self.cfg.allow_kill:
            return self._refuse(session_id, 'Kill is disabled. Set "allow_kill": true in config.json to enable it.')
        if not reason.strip():
            return self._refuse(session_id, "A reason is required.")
        p = self._preview(session_id)
        if not p:
            return self._refuse(session_id, "Session not found.")
        own = self.live.run("SELECT @@SPID AS spid")[0][0]["spid"]
        if session_id == own or session_id <= 50 or not p["is_user_process"]:
            return self._refuse(session_id, "System or own session: never killed by this tool.")
        self.live._src._refresh_job_names()
        job = _job_from_program(p.get("program_name"), self.live._src._job_names)
        p["job_name"] = job
        prog = (p.get("program_name") or "")
        if (job and job in self.cfg.protected_jobs) or any(x.lower() in prog.lower() for x in self.cfg.protected_programs):
            return self._refuse(session_id, f"Protected session ({job or prog}) - see protected_jobs/protected_programs.")
        log_mb = p.get("log_mb") or 0
        if log_mb > self.cfg.kill_max_log_mb and not force:
            return self._refuse(session_id, (
                f"Session has written {log_mb/1024:.1f} GB of transaction log: KILL would trigger a rollback of "
                f"comparable duration, holding its locks all the while. Re-request with force=true only if the "
                f"user explicitly accepts that."), {"log_mb": log_mb})
        token = secrets.token_hex(8)
        now = time.time()
        self.db.execute("INSERT INTO kill_requests VALUES(?,?,?,?,?,0,?,?)",
                        (token, session_id, p["login_time"], now, now + self.cfg.kill_token_ttl_sec, str(p), reason))
        self.db.audit(_actor(), "kill_requested", session_id, {"reason": reason, "force": force, "preview": p})
        return {
            "ok": True, "token": token, "expires_in_sec": self.cfg.kill_token_ttl_sec, "target": p,
            "rollback_estimate": (f"{log_mb:.0f} MB of log written in an open transaction: rollback can take about as "
                                  f"long as the work already done, and locks stay held until it finishes."),
            "impact": f"{p['blocking_count']} session(s) currently blocked by it",
            "next_step": "Show this to the user. Only if they explicitly approve, call confirm_kill_session(token).",
        }

    def confirm(self, token: str) -> dict:
        rows = self.db.query("SELECT * FROM kill_requests WHERE token=?", (token,))
        if not rows or rows[0]["used"] or rows[0]["expires"] < time.time():
            return self._refuse(0, "Unknown, used or expired token.")
        r = rows[0]
        p = self._preview(r["session_id"])
        if not p or p["login_time"] != r["login_time"]:
            return self._refuse(r["session_id"], "The session is gone or its id was reused: nothing killed.")
        self.db.execute("UPDATE kill_requests SET used=1 WHERE token=?", (token,))
        try:
            self.live.run(f"KILL {int(r['session_id'])}")
        except Exception as e:  # noqa: BLE001
            self.db.audit(_actor(), "kill_failed", r["session_id"], {"error": str(e)[:300]})
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        self.db.audit(_actor(), "kill_executed", r["session_id"], {"reason": r["reason"], "token": token})
        self.db.execute("INSERT INTO annotations(ts,text,kind,author) VALUES(?,?,?,?)",
                        (time.time(), f"KILL sessione {r['session_id']}", "kill", _actor()))
        return {"ok": True, "killed": r["session_id"],
                "note": "Rollback may still be running; check get_session_detail / the dashboard."}
