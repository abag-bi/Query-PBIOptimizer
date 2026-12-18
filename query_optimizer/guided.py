"""Guided actions: propose -> show the expected impact -> execute ONLY after an explicit confirmation -> audit.

Kinds: kill (delegates to KillGuard, gated by allow_kill), update_stats and job_reschedule (gated by allow_actions).
Nothing here runs by itself: every action needs a request (which returns the preview and a short-lived token) and a
separate confirm call carrying that token. Protected jobs/programs are never touched. Every step is written to the audit table
and every executed action leaves a mark on the charts.
"""
from __future__ import annotations

import json
import re
import secrets
import time

from .actions import KillGuard, _actor
from .config import Config
from .storage import Storage

_IDENT = re.compile(r"^[A-Za-z0-9_$# .\-]{1,128}$")


def _q(name: str) -> str:
    if not _IDENT.match(name or ""):
        raise ValueError(f"nome non valido: {name!r}")
    return "[" + name.replace("]", "]]") + "]"


def _hhmm_to_int(v: str) -> int:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", v or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("orario non valido (HH:MM)")
    return int(m.group(1)) * 10000 + int(m.group(2)) * 100


class ActionGuard:
    def __init__(self, cfg: Config, db: Storage, live, kill: KillGuard):
        self.cfg, self.db, self.live, self.kill = cfg, db, live, kill

    # ------------------------------------------------------------ helpers
    def _refuse(self, kind: str, why: str, params: dict | None = None) -> dict:
        self.db.audit(_actor(), f"{kind}_refused", None, {"reason": why, **(params or {})})
        return {"ok": False, "refused": True, "reason": why}

    def _protected(self, job: str) -> bool:
        return job in (self.cfg.protected_jobs or [])

    def _sql(self, sql: str, database: str | None = None) -> list[list[dict]]:
        return self.live.run(sql, database)

    # ------------------------------------------------------------ request
    def request(self, kind: str, params: dict, reason: str = "", incident_id: int | None = None) -> dict:
        reason = (reason or "").strip() or "Richiesto dalla dashboard"
        if kind == "kill":
            r = self.kill.request(int(params["session_id"]), reason, bool(params.get("force")))
            if r.get("ok"):   # the kill token lives in kill_requests; mirror it so the UI has a single confirm path
                self._store(r["token"], "kill", {"session_id": int(params["session_id"])}, r, reason, incident_id,
                            self.cfg.kill_token_ttl_sec, mirror=True)
                r["kind"] = "kill"
                r["preview"] = {"azione": f"KILL sessione {params['session_id']}", "impatto": r.get("impact"),
                                "rollback": r.get("rollback_estimate"), "sessione": r["target"].get("job_name") or r["target"].get("program_name")}
            return r
        if kind not in ("update_stats", "job_reschedule"):
            return self._refuse(kind, "Azione sconosciuta.")
        if not getattr(self.cfg, "allow_actions", False):
            return self._refuse(kind, 'Le azioni guidate sono disattivate. Attivale in Impostazioni → Azioni consentite → «Azioni guidate».', params)
        try:
            preview = getattr(self, f"_preview_{kind}")(params)
        except (ValueError, KeyError) as e:
            return self._refuse(kind, str(e) if not isinstance(e, KeyError) else f"parametro mancante: {e}", params)
        if preview.get("refuse"):
            return self._refuse(kind, preview["refuse"], params)
        token = secrets.token_hex(8)
        self._store(token, kind, preview["params"], preview, reason, incident_id, self.cfg.kill_token_ttl_sec)
        self.db.audit(_actor(), f"{kind}_requested", None, {"params": preview["params"], "reason": reason, "incident": incident_id})
        return {"ok": True, "kind": kind, "token": token, "expires_in_sec": self.cfg.kill_token_ttl_sec, "preview": preview["show"],
                "next_step": "Mostra l'impatto all'utente: esegui solo dopo la sua conferma esplicita (confirm)."}

    def _store(self, token, kind, params, preview, reason, incident_id, ttl, mirror=False):
        now = time.time()
        self.db.execute("INSERT OR REPLACE INTO action_requests(token,kind,params,preview,reason,incident_id,created,expires) VALUES(?,?,?,?,?,?,?,?)",
                        (token, kind, json.dumps(params), json.dumps(preview, default=str), reason, incident_id, now, now + ttl))

    # ---- previews (read-only) -------------------------------------------------
    def _preview_update_stats(self, p: dict) -> dict:
        db_, tbl = str(p["db"]), str(p["table"])
        parts = [x.strip("[]") for x in tbl.split(".")]
        if len(parts) == 1:
            parts = ["dbo", parts[0]]
        sch, name = parts[-2], parts[-1]
        qn = f"{_q(sch)}.{_q(name)}"
        show = {"azione": f"UPDATE STATISTICS {qn} in {db_}", "scopo": "Aggiorna le statistiche con campionamento predefinito."}
        if self.cfg.demo:
            show.update(righe=12_400_000, modifiche_dopo_ultimo_aggiornamento=3_100_000, ultimo_aggiornamento="2026-11-02")
        else:
            esc = qn.replace("'", "''")
            rows = self._sql("SELECT SUM(p.rows) AS r FROM sys.partitions p WHERE p.object_id=OBJECT_ID(N'%s') AND p.index_id IN (0,1)" % esc, db_)
            if not rows or not rows[0] or rows[0][0]["r"] is None:
                return {"refuse": f"Tabella {qn} non trovata in {db_}."}
            st = self._sql("SELECT TOP 1 CONVERT(varchar(19),sp.last_updated,120) AS last_updated, sp.modification_counter AS mods "
                           "FROM sys.stats s CROSS APPLY sys.dm_db_stats_properties(s.object_id,s.stats_id) sp "
                           "WHERE s.object_id=OBJECT_ID(N'%s') ORDER BY sp.modification_counter DESC" % esc, db_)
            show.update(righe=rows[0][0]["r"])
            if st and st[0]:
                show.update(modifiche_dopo_ultimo_aggiornamento=st[0][0]["mods"], ultimo_aggiornamento=st[0][0]["last_updated"])
        show["impatto"] = ("Lettura della tabella (I/O proporzionale alle righe) e lock brevi di schema; i piani in cache che la usano "
                           "verranno ricompilati alla prossima esecuzione. Meglio fuori dall'orario dei carichi pesanti.")
        return {"params": {"db": db_, "schema": sch, "table": name}, "show": show}

    def _preview_job_reschedule(self, p: dict) -> dict:
        job, sched, to = str(p["job"]), str(p["schedule"]), str(p["to"])
        if self._protected(job):
            return {"refuse": f"Job protetto ({job}): vedi protected_jobs."}
        new_int = _hhmm_to_int(to)
        cur = None
        if self.cfg.demo:
            cur = {"schedule_id": 1, "active_start_time": 10000, "enabled": 1, "freq_type": 4}
        else:
            e = lambda s: s.replace("'", "''")  # noqa: E731
            rows = self._sql("SELECT s.schedule_id, s.active_start_time, s.enabled, s.freq_type FROM msdb.dbo.sysjobs j "
                             "JOIN msdb.dbo.sysjobschedules js ON js.job_id=j.job_id JOIN msdb.dbo.sysschedules s ON s.schedule_id=js.schedule_id "
                             f"WHERE j.name=N'{e(job)}' AND s.name=N'{e(sched)}'")
            cur = rows[0][0] if rows and rows[0] else None
        if not cur:
            return {"refuse": f"Pianificazione «{sched}» del job {job} non trovata."}
        if cur["freq_type"] != 4:
            return {"refuse": "Solo le pianificazioni giornaliere possono essere spostate da qui; usa SQL Server Agent per le altre."}
        old = f"{cur['active_start_time'] // 10000:02d}:{cur['active_start_time'] // 100 % 100:02d}"
        show = {"azione": f"Sposta l'avvio di {job} ({sched}) da {old} a {to}", "da": old, "a": to}
        try:
            from . import job_analysis as ja
            sim = ja.simulate(self.db, job, to)
            show["impatto"] = (f"Simulazione sullo storico ({sim['days_considered']} g): giorni con sovrapposizioni "
                               f"{sim['current_overlap_days']} → {sim['proposed_overlap_days']} ({sim['verdict']}); "
                               f"finirebbe verso le {sim['ends_median']} (al peggio {sim['ends_p95']}).")
            show["simulazione"] = {k: sim[k] for k in ("current_overlap_days", "proposed_overlap_days", "verdict", "ends_median", "ends_p95")}
        except Exception as e:  # noqa: BLE001
            show["impatto"] = f"Simulazione non disponibile ({e}). Cambia solo l'orario di avvio, non il resto della pianificazione."
        show["annullamento"] = f"Per tornare indietro: nuova richiesta con orario {old} (stessa conferma)."
        return {"params": {"job": job, "schedule": sched, "schedule_id": int(cur["schedule_id"]), "from": old, "to": to, "to_int": new_int}, "show": show}

    # ------------------------------------------------------------ confirm
    def confirm(self, token: str) -> dict:
        rows = self.db.query("SELECT * FROM action_requests WHERE token=?", (token,))
        if not rows or rows[0]["used"] or rows[0]["expires"] < time.time():
            return self._refuse("action", "Richiesta sconosciuta, già usata o scaduta.")
        r = rows[0]
        kind, p = r["kind"], json.loads(r["params"])
        self.db.execute("UPDATE action_requests SET used=1 WHERE token=?", (token,))
        if kind == "kill":
            res = self.kill.confirm(token)
            self.db.execute("UPDATE action_requests SET result=? WHERE token=?", (json.dumps(res, default=str), token))
            self._note_incident(r, "kill", f"KILL sessione {p['session_id']}", res.get("ok"))
            return res
        if not getattr(self.cfg, "allow_actions", False):
            return self._refuse(kind, "Azioni guidate disattivate.")
        try:
            res = getattr(self, f"_do_{kind}")(p)
        except Exception as e:  # noqa: BLE001
            self.db.audit(_actor(), f"{kind}_failed", None, {"params": p, "error": str(e)[:300]})
            res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        self.db.execute("UPDATE action_requests SET result=? WHERE token=?", (json.dumps(res, default=str), token))
        if res.get("ok"):
            self.db.audit(_actor(), f"{kind}_executed", None, {"params": p, "reason": r["reason"], "incident": r["incident_id"], "token": token})
            self.db.execute("INSERT INTO annotations(ts,text,kind,author) VALUES(?,?,?,?)", (time.time(), res["note"], "action", _actor()))
            self._note_incident(r, kind, res["note"], True)
        return res

    def _note_incident(self, r: dict, kind: str, text: str, ok) -> None:
        """An executed action is remembered in the incident, so the memory can later say 'last time you did X'."""
        if not r.get("incident_id") or not ok:
            return
        rows = self.db.query("SELECT action_note FROM incidents WHERE id=?", (r["incident_id"],))
        if rows:
            prev = (rows[0]["action_note"] or "").strip()
            self.db.execute("UPDATE incidents SET action_note=? WHERE id=?", ((prev + "; " if prev else "") + text, r["incident_id"]))

    def _do_update_stats(self, p: dict) -> dict:
        target = f"{_q(p['schema'])}.{_q(p['table'])}"
        if not self.cfg.demo:
            self._sql(f"UPDATE STATISTICS {target}", p["db"])
        return {"ok": True, "simulated": bool(self.cfg.demo), "note": f"UPDATE STATISTICS {p['db']}.{p['schema']}.{p['table']}",
                "next": "Controlla nei prossimi minuti che la query/il job migliori."}

    def _do_job_reschedule(self, p: dict) -> dict:
        if not self.cfg.demo:
            now = self._sql("SELECT s.active_start_time AS t FROM msdb.dbo.sysschedules s WHERE s.schedule_id=%d" % int(p["schedule_id"]))
            cur = now[0][0]["t"] if now and now[0] else None
            if cur is None or f"{cur // 10000:02d}:{cur // 100 % 100:02d}" != p["from"]:
                return {"ok": False, "error": "L'orario nel frattempo è cambiato: nessuna modifica. Rifai la richiesta."}
            self._sql("EXEC msdb.dbo.sp_update_schedule @schedule_id=%d, @active_start_time=%d" % (int(p["schedule_id"]), int(p["to_int"])))
        return {"ok": True, "simulated": bool(self.cfg.demo), "note": f"Orario di {p['job']} spostato {p['from']} → {p['to']}",
                "undo": {"kind": "job_reschedule", "job": p["job"], "schedule": p["schedule"], "to": p["from"]}}

    def pending(self) -> list[dict]:
        return self.db.query("SELECT token,kind,reason,incident_id,created,expires FROM action_requests WHERE used=0 AND expires>? ORDER BY created DESC", (time.time(),))
