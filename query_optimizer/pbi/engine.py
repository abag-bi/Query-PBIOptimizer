"""Motore della sezione Power BI: poller dei refresh, avvisi, Monitor «tabelle & job», discovery, pipeline.

Prestazioni rispetto al PBI Manager (app desktop):
* lo stato dei refresh lo legge un solo poller in background (in parallelo, `pbi_parallel` chiamate): le pagine leggono
  il file locale e non chiamano mai Power BI per disegnarsi; la panoramica è una risposta sola, con ETag (304 se invariata);
* le sorgenti del modello (Scanner API / INFO.PARTITIONS / probe, anche 30 s per dataset) sono in cache 12 ore;
* lo stato dei job collegati arriva con una query per blocco di 500 job, non una connessione per job;
* le operazioni lunghe (carica workspace, discovery, pipeline) sono attività in background con avanzamento.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path

from . import insights
from .store import PbiStore

log = logging.getLogger("qoa.pbi")
MODEL_TTL = 12 * 3600
PREFIXES = ("Fact", "Dim", "tbl_", "tbl", "vw_", "stg_", "staging_")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def fuzzy(a: str, b: str) -> bool:
    """Come nel PBI Manager: nomi simili se, normalizzati, il più corto (≥4 caratteri) è contenuto nell'altro."""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    s, l = (na, nb) if len(na) <= len(nb) else (nb, na)
    return len(s) >= 4 and s in l


class Tasks:
    def __init__(self):
        self._t: dict[str, dict] = {}
        self._lock = threading.Lock()

    def start(self, kind: str, fn, *a, **kw) -> str:
        with self._lock:          # una sola attività dello stesso tipo e argomento alla volta
            for tid, t in self._t.items():
                if t["kind"] == kind and t["status"] == "running" and t.get("arg") == repr(a):
                    return tid
            tid = uuid.uuid4().hex[:12]
            self._t[tid] = {"id": tid, "kind": kind, "status": "running", "started": time.time(), "progress": "", "arg": repr(a)}
            if len(self._t) > 200:
                for k in sorted(self._t, key=lambda k: self._t[k]["started"])[:100]:
                    self._t.pop(k, None)

        def run():
            try:
                res = fn(*a, progress=lambda p: self._t[tid].__setitem__("progress", p), **kw)
                self._t[tid].update(status="done", result=res, ended=time.time())
            except Exception as e:  # noqa: BLE001
                log.exception("attività %s fallita", kind)
                self._t[tid].update(status="error", error=f"{type(e).__name__}: {str(e)[:400]}", ended=time.time())
        threading.Thread(target=run, daemon=True, name=f"pbi-{kind}").start()
        return tid

    def get(self, tid: str) -> dict | None:
        t = self._t.get(tid)
        return {k: v for k, v in t.items() if k != "arg"} if t else None


class PbiEngine:
    def __init__(self, cfg, db, raise_fn=None):
        self.cfg, self.db, self.raise_fn = cfg, db, raise_fn
        self.store = PbiStore(db)
        self.demo = bool(cfg.demo)
        self.tasks = Tasks()
        self._auth_cache: dict = {}
        self._last_poll = 0.0
        self._busy = False
        self._ov_cache: tuple[float, str, dict] | None = None
        self._orch_seen: dict[str, float] = {}
        self._orch_lock = threading.Lock()
        self._last_purge = 0.0
        if self.demo:
            from .demo import DemoPbiClient, DemoSql
            self._demo_client, self.sql = DemoPbiClient(), DemoSql()
            if not self.store.monitored():
                self._seed_demo()
        else:
            from .sqlside import SqlSide
            self.sql = SqlSide(cfg)
        self.sql.parallel = max(1, min(8, cfg.pbi_parallel // 2 or 1))

    # ------------------------------------------------------------------ client / auth
    @property
    def data_dir(self) -> Path:
        return Path(self.cfg.db_path).parent

    def client(self):
        if self.demo:
            return self._demo_client, {"mode": "demo", "ok": True, "account": "demo@amilon"}
        from .auth import make_client
        return make_client(self.cfg, self.data_dir, self._auth_cache)

    def need_client(self):
        c, st = self.client()
        if c is None:
            raise RuntimeError(st.get("why") or "Power BI non configurato")
        return c

    def auth_device(self) -> dict:
        if self.demo:
            return {"user_code": "DEMO-1234", "verification_uri": "https://microsoft.com/devicelogin", "message": "Demo: nessun login reale"}
        self.client()
        a = self._auth_cache.get("auth")
        if a is None:
            raise RuntimeError("Il login con codice serve solo in modalità delegated e richiede il Client ID.")
        return a.start_device_flow()

    def auth_logout(self) -> None:
        a = self._auth_cache.get("auth")
        if a:
            a.logout()

    def _seed_demo(self):
        c = self._demo_client
        for ws in c.list_workspaces():
            for d in c.list_datasets(ws["id"]):
                self.store.upsert_dataset(d, ws["id"], ws["name"], monitored="usage metrics" not in d["name"].lower())
        for d in self.store.monitored():
            self.store.save_refreshes(d["dataset_id"], c.get_refresh_history(d["workspace_id"], d["dataset_id"], top=60))
        self.store.upsert_mapping({"database_name": "Amilon_MS", "schema_name": "dbo", "table_name": "SpiikyUsers", "job_type": "AGENT_JOB",
                                   "job_name": "Align_Spiiky_Users", "max_retries": 2, "retry_delay_seconds": 30, "backoff_factor": 2, "auto_retry": 1})
        try:
            from .rs import ReportServer
            ReportServer(self.cfg, self.store, demo=True).poll()
        except Exception:  # noqa: BLE001
            log.exception("demo Report Server")
        for d in self.store.monitored():
            if d["dataset_name"] in ("Vendite Giornaliere", "Spiiky Users", "Ordini Region", "Fatturato Mensile"):
                self.store.set_meta(d["dataset_id"], {"Vendite Giornaliere": "07:30", "Spiiky Users": "06:30", "Ordini Region": "23:30"}.get(d["dataset_name"], "08:00"),
                                    "all", "Dataset letto dal report di direzione alle 8" if d["dataset_name"] == "Fatturato Mensile" else "", "BI team")
        self.store.log("DEMO", "INFO", "Dati Power BI dimostrativi caricati", actor="demo")

    # ------------------------------------------------------------------ poller
    def maybe_poll(self, now: float) -> None:
        if not self.cfg.pbi_enabled or self._busy or now - self._last_poll < max(60, self.cfg.pbi_poll_min * 60):
            return
        self._last_poll, self._busy = now, True
        threading.Thread(target=self._poll_safe, daemon=True, name="pbi-poll").start()

    def poll_now(self) -> str:
        return self.tasks.start("poll", lambda progress=None: self.poll())

    def _poll_safe(self):
        try:
            self.poll()
        except Exception:  # noqa: BLE001
            log.exception("poll Power BI fallito")
        finally:
            self._busy = False

    def poll(self) -> dict:
        t0 = time.time()
        st = {"ts": t0, "service": None, "rs": None, "errors": []}
        client, auth = self.client()
        mon = [d for d in self.store.monitored() if (d.get("source") or "service") == "service"]
        if client is not None and mon:
            res = client.last_refresh_many([(d["workspace_id"], d["dataset_id"]) for d in mon], top=5)
            names = {d["dataset_id"]: d for d in mon}
            n_err = 0
            for ds, items in res.items():
                if isinstance(items, Exception):
                    n_err += 1
                    if n_err <= 5:
                        st["errors"].append(f"{names[ds]['dataset_name'] or ds}: {str(items)[:160]}")
                    continue
                self.store.save_refreshes(ds, items)
            self._alert_failures(names, t0)
            st["service"] = {"datasets": len(mon), "errors": n_err}
        elif mon:
            st["errors"].append(auth.get("why") or "Power BI non autenticato")
            # v9: avviso (anche push) quando l'accesso Microsoft scade, una volta al giorno finché non si rifà il login
            if auth.get("expired") and self._once(f"pbiauth:{time.strftime('%Y-%m-%d', time.localtime(t0))}"):
                self._raise("critical", "Power BI: accesso Microsoft scaduto, il monitoraggio dei refresh è fermo",
                            {"reason": auth.get("reason"), "fix": "Pagina Power BI → Impostazioni → «Accedi con Microsoft». "
                             "Per non doverlo rifare: account di servizio (service principal)."}, key="pbiauth", kind="pbi_auth")
        if client is not None:
            self._poll_gateways(client, t0)
        if self.cfg.pbi_rs_enabled or self.demo:
            try:
                from .rs import ReportServer
                st["rs"] = ReportServer(self.cfg, self.store, demo=self.demo).poll()
            except Exception as e:  # noqa: BLE001
                st["errors"].append(f"Report Server: {str(e)[:200]}")
        self._check_long(t0)
        self._check_sla(t0)
        st["took_s"] = round(time.time() - t0, 2)
        self.db.set_kv("pbi_status", st)
        self._ov_cache = None
        if self.cfg.pbi_auto_orchestrate and client is not None:
            self._auto_orchestrate(client)
        if t0 - self._last_purge > 86400:
            self.store.purge(self.cfg.pbi_retention_days)
            self._last_purge = t0
        return st

    _once_lock = __import__("threading").Lock()

    def _once(self, key: str) -> bool:
        """True la prima volta che si vede questa chiave di avviso (ricordata 3 giorni): niente avvisi ripetuti a ogni controllo.
        v9.1: con un lock, perché il controllo automatico e «Controlla ora» possono girare insieme (avviso doppio)."""
        with self._once_lock:
            return self._once_nolock(key)

    def _once_nolock(self, key: str) -> bool:
        seen = self.db.get_kv("pbi_alerted") or {}
        now = time.time()
        if key in seen:
            return False
        seen = {k: v for k, v in seen.items() if v > now - 3 * 86400}
        seen[key] = now
        self.db.set_kv("pbi_alerted", seen)
        return True

    def _raise(self, sev: str, message: str, details: dict, key: str, kind: str = "pbi_refresh_failed"):
        if self.raise_fn is not None:
            try:
                self.raise_fn({"kind": kind, "severity": sev, "key": key, "message": message, "details": details}, time.time())
            except Exception:  # noqa: BLE001
                log.exception("avviso Power BI non registrato")

    def _alert_failures(self, names: dict, now: float):
        """Avvisa sui refresh falliti nelle ultime 6 ore, una volta sola per refresh (anche se li ha già salvati «Carica da Power BI»)."""
        if not self.cfg.pbi_alert_failures:
            return
        for r in self.db.query("SELECT dataset_id, start_ts, status, error_code, error_message, request_id FROM pbi_refreshes WHERE status='Failed' AND start_ts > ?",
                               (now - 6 * 3600,)):
            ds = names.get(r["dataset_id"])
            if ds is not None and self._once(f"pbifail:{r['dataset_id']}:{r['request_id']}:{int(r['start_ts'])}"):
                self._alert_refresh(ds, {"status": "Failed", "start_ts": r["start_ts"], "_errorMessage": r["error_message"], "_errorCode": r["error_code"], "requestId": r["request_id"]})

    def _alert_refresh(self, ds: dict, ch: dict):
        if not self.cfg.pbi_alert_failures or ch["status"] != "Failed":
            return
        if (ch.get("start_ts") or 0) < time.time() - 6 * 3600:      # storico vecchio (primo giro, import): niente avvisi
            return
        prev = self.db.query("SELECT status FROM pbi_refreshes WHERE dataset_id=? AND start_ts < ? ORDER BY start_ts DESC LIMIT 1",
                             (ds["dataset_id"], ch["start_ts"]))
        twice = bool(prev and prev[0]["status"] == "Failed")
        name = ds.get("dataset_name") or ds["dataset_id"]
        self._raise("critical" if twice else "warning",
                    f"Power BI: refresh fallito di «{name}» ({ds.get('workspace_name') or ''})" + (" - secondo fallimento di fila" if twice else ""),
                    {"dataset_id": ds["dataset_id"], "dataset": name, "workspace": ds.get("workspace_name"), "error": (ch.get("_errorMessage") or "")[:500],
                     "error_code": ch.get("_errorCode"), "request_id": ch.get("requestId")}, key=f"pbi:{ds['dataset_id']}")
        self.store.log("REFRESH_FAILED", "ERROR", (ch.get("_errorMessage") or "Refresh fallito")[:1000], dataset_id=ds["dataset_id"], actor="monitor")

    def _check_long(self, now: float):
        rows = self.db.query("SELECT r.dataset_id, r.start_ts, d.dataset_name, d.workspace_name FROM pbi_refreshes r JOIN pbi_datasets d ON d.dataset_id=r.dataset_id "
                             "WHERE r.status='Unknown' AND r.end_ts IS NULL AND r.start_ts > ?", (now - 2 * 86400,))
        for r in rows:
            mins = (now - r["start_ts"]) / 60
            lim = self.cfg.pbi_long_refresh_min or max(30.0, 2 * (self.store.p90_minutes(r["dataset_id"]) or 15))
            if mins > lim and self._once(f"pbilong:{r['dataset_id']}:{int(r['start_ts'])}"):
                self._raise("warning", f"Power BI: refresh di «{r['dataset_name']}» in corso da {mins:.0f} min (soglia {lim:.0f})",
                            {"dataset_id": r["dataset_id"], "dataset": r["dataset_name"], "elapsed_min": round(mins), "limit_min": round(lim)},
                            key=f"pbilong:{r['dataset_id']}:{int(r['start_ts'])}", kind="pbi_refresh_long")

    def _poll_gateways(self, client, now: float):
        """Stato dei gateway (al massimo ogni ora: serve essere amministratore del gateway, altrimenti la lista è vuota)."""
        g = self.db.get_kv("pbi_gw") or {}
        if g.get("ts", 0) > now - 3600:
            return
        try:
            items = client.list_gateways() or []
            g = {"ts": now, "items": [{"id": x.get("id"), "name": x.get("name"), "type": x.get("type"),
                                       "status": x.get("gatewayStatus") or (x.get("gatewayAnnotation") and "Live") or "?"} for x in items], "error": None}
        except Exception as e:  # noqa: BLE001
            g = {"ts": now, "items": [], "error": str(e)[:200]}
        self.db.set_kv("pbi_gw", g)
        for x in g["items"]:
            if x["status"] not in ("Live", "?") and self._once(f"pbigw:{x['id']}:{time.strftime('%Y-%m-%d %H', time.localtime(now))}"):
                self._raise("critical", f"Power BI: gateway «{x['name']}» non online (stato {x['status']})", {"gateway": x["name"], "status": x["status"]},
                            key=f"pbigw:{x['id']}", kind="pbi_gateway")

    def _check_sla(self, now: float):
        meta = {k: v for k, v in self.store.meta_all().items() if v.get("deadline")}
        if not meta:
            return
        names = {d["dataset_id"]: d for d in self.store.monitored()}
        for did, m in meta.items():
            if did not in names:
                continue
            hist = self.db.query("SELECT start_ts, end_ts, status FROM pbi_refreshes WHERE dataset_id=? AND start_ts >= ?", (did, now - 2 * 86400))
            s = insights.sla_state(m, hist, self.store.median_minutes(did), now)
            if not s or s["state"] not in ("miss", "risk"):
                continue
            day = time.strftime("%Y-%m-%d", time.localtime(now))
            if not self._once(f"pbisla:{did}:{day}:{s['state']}"):
                continue
            d = names[did]
            self._raise("critical" if s["state"] == "miss" else "warning",
                        f"Power BI: «{d['dataset_name']}» " + ("non aggiornato entro la scadenza" if s["state"] == "miss" else "rischia di mancare la scadenza") + f" delle {m['deadline']}: {s['why']}",
                        {"dataset_id": did, "dataset": d["dataset_name"], "workspace": d["workspace_name"], "deadline": m["deadline"], "state": s["state"],
                         "contact": m.get("contact") or ""}, key=f"pbisla:{did}", kind="pbi_sla")

    def _auto_orchestrate(self, client):
        latest = self.store.latest_refresh()
        for d in self.store.monitored():
            if (d.get("source") or "service") != "service":
                continue
            lr = latest.get(d["dataset_id"])
            if not lr or lr["status"] not in ("Failed", "Disabled", "Cancelled"):
                continue
            if time.time() - self._orch_seen.get(d["dataset_id"], 0) < 3600:
                continue
            self._orch_seen[d["dataset_id"]] = time.time()
            self.tasks.start("pipeline", self._pipeline_task, d["workspace_id"], d["dataset_id"], False, "auto")

    # ------------------------------------------------------------------ panoramica
    def overview(self, hours: int = 24) -> tuple[str, dict]:
        c = self._ov_cache
        if c and c[0] > time.time() - 5 and c[2].get("hours") == hours:
            return c[1], c[2]
        now = time.time()
        mon = self.store.monitored()
        latest = self.store.latest_refresh()
        ids = [d["dataset_id"] for d in mon]
        ph = ",".join("?" * len(ids)) or "''"
        hist = self.db.query(f"SELECT dataset_id, start_ts, end_ts, status FROM pbi_refreshes WHERE dataset_id IN ({ph}) AND start_ts >= ? ORDER BY start_ts",
                             (*ids, now - 15 * 86400))
        by: dict[str, list] = {}
        for h in hist:
            by.setdefault(h["dataset_id"], []).append(h)
        counts = {"Completed": 0, "Failed": 0, "Unknown": 0, "Other": 0, "Never": 0}
        meta = self.store.meta_all()
        muted = self.muted()
        sla_n = {"ok": 0, "wait": 0, "risk": 0, "late": 0, "miss": 0, "off": 0}
        rows = []
        for d in mon:
            lr = latest.get(d["dataset_id"])
            s = lr["status"] if lr else None
            if s == "Unknown" and lr["end_ts"] is None and lr["start_ts"] < now - 86400:
                s = "Stale"       # «in corso» da più di un giorno: stato vecchio mai chiuso (es. storico importato)
            k = "Never" if not lr else (s if s in counts else "Other")
            if s in ("Disabled", "Cancelled"):
                k = "Failed" if s == "Disabled" else "Other"
            counts[k] += 1
            hs = by.get(d["dataset_id"], [])
            durs = [round((h["end_ts"] - h["start_ts"]) / 60, 1) for h in hs if h["end_ts"] and h["status"] == "Completed" and h["end_ts"] > h["start_ts"]]
            rows.append({"dataset_id": d["dataset_id"], "dataset_name": d["dataset_name"] or d["dataset_id"], "workspace_name": d["workspace_name"],
                         "source": d.get("source") or "service", "status": s or "Mai letto", "start_ts": lr["start_ts"] if lr else None,
                         "end_ts": lr["end_ts"] if lr else None, "error": (lr or {}).get("error_message"),
                         "dur_min": round(((lr["end_ts"] or now) - lr["start_ts"]) / 60, 1) if lr and lr["start_ts"] else None,
                         "spark": durs[-14:], "fails_7d": sum(1 for h in hs if h["status"] == "Failed" and h["start_ts"] > now - 7 * 86400),
                         "runs_7d": sum(1 for h in hs if h["start_ts"] > now - 7 * 86400),
                         "median_min": sorted(durs)[len(durs) // 2] if durs else None})
            r = rows[-1]
            # v9.6: cosa serve leggere per primo: fino a quando sono buoni i dati, come sono andati gli ultimi refresh, causa e rimedio
            r["last_ok"] = max((h["end_ts"] for h in hs if h["status"] == "Completed" and h["end_ts"]), default=None)
            # «in corso» vale solo per l'ultimo: se dopo ne è partito un altro, l'esito non è mai stato letto
            r["outcomes"] = [h["status"] if h["status"] != "Unknown" or h is hs[-1] else "" for h in hs[-10:]]
            if s in ("Failed", "Disabled"):
                r["cause"] = insights.hint(f"{lr.get('error_message') or ''} {lr.get('error_code') or ''}")
            if s == "Unknown" and not r["end_ts"] and r["median_min"]:
                r["eta_ts"] = r["start_ts"] + r["median_min"] * 60
            m = meta.get(d["dataset_id"])
            if m:
                r["note"], r["contact"] = m.get("note") or "", m.get("contact") or ""
                r["sla"] = insights.sla_state(m, hs, r["median_min"], now)
                if r["sla"]:
                    sla_n[r["sla"]["state"]] += 1
            if d["dataset_id"] in muted:
                r["muted_until"] = muted[d["dataset_id"]]
        names = {d["dataset_id"]: d for d in mon}
        t0 = now - hours * 3600
        timeline = [{"dataset_id": h["dataset_id"], "name": names[h["dataset_id"]]["dataset_name"], "ws": names[h["dataset_id"]]["workspace_name"],
                     "start": h["start_ts"], "end": h["end_ts"] or (now if h["status"] == "Unknown" and h["start_ts"] > now - 86400 else h["start_ts"] + 60),
                     "status": h["status"]}
                    for h in hist if (h["end_ts"] or now) >= t0]
        daily: dict[str, dict] = {}
        for h in hist:
            day = time.strftime("%Y-%m-%d", time.localtime(h["start_ts"]))
            x = daily.setdefault(day, {"day": day, "ok": 0, "ko": 0, "min": 0.0})
            if h["status"] == "Completed":
                x["ok"] += 1
                if h["end_ts"]:
                    x["min"] += (h["end_ts"] - h["start_ts"]) / 60
            elif h["status"] in ("Failed", "Disabled", "Cancelled"):
                x["ko"] += 1
        failures = sorted([r for r in rows if r["status"] in ("Failed", "Disabled")], key=lambda r: -(r["start_ts"] or 0))
        running = [r for r in rows if r["status"] == "Unknown" and not r["end_ts"]]
        client, auth = self.client()
        out = {"hours": hours, "now": now, "auth": auth, "status": self.db.get_kv("pbi_status") or {}, "counts": counts, "monitored": len(mon),
               "known": self.db.query("SELECT COUNT(*) c FROM pbi_datasets")[0]["c"], "datasets": rows, "timeline": timeline,
               "daily": [daily[k] for k in sorted(daily)], "failures": failures[:12], "running": running,
               "log": self.store.logs(8), "auto_orchestrate": self.cfg.pbi_auto_orchestrate,
               "mappings": self.db.query("SELECT COUNT(*) c FROM pbi_mappings")[0]["c"], "demo": self.demo,
               "sla": sla_n, "gateways": self.db.get_kv("pbi_gw")}
        if self.cfg.pbi_include_ssas:
            out["ssas"] = self.db.get_kv("ssas") or (self._ssas_demo() if self.demo else None)
        if self.cfg.pbi_rs_enabled or self.demo:
            from .rs import report_stats
            out["rs"] = report_stats(self.db, 24, self.cfg.pbi_slow_report_sec)
            out["rs"]["reports"] = out["rs"]["reports"][:8]
        body = json.dumps(out, default=str, separators=(",", ":"))
        etag = hashlib.md5(json.dumps({k: v for k, v in out.items() if k not in ("now",)}, default=str, sort_keys=True).encode()).hexdigest()[:16]
        self._ov_cache = (now, etag, out)
        return etag, out

    def _ssas_demo(self):
        from ..ssas import demo
        return demo()

    # ------------------------------------------------------------------ dataset
    def datasets(self, q: str = "", only_monitored: bool = False) -> list[dict]:
        sql = "SELECT * FROM pbi_datasets WHERE 1=1" + (" AND monitored=1" if only_monitored else "")
        p: list = []
        if q:
            sql += " AND (dataset_name LIKE ? OR workspace_name LIKE ? OR dataset_id LIKE ?)"
            p += [f"%{q}%"] * 3
        rows = self.db.query(sql + " ORDER BY workspace_name, dataset_name LIMIT 3000", tuple(p))
        latest = self.store.latest_refresh()
        for r in rows:
            lr = latest.get(r["dataset_id"])
            r["status"], r["start_ts"], r["error"] = (lr or {}).get("status"), (lr or {}).get("start_ts"), (lr or {}).get("error_message")
        return rows

    def dataset_detail(self, did: str) -> dict:
        d = self.store.dataset(did)
        if not d:
            raise KeyError(did)
        hist = self.store.durations(did, 90)
        sched = None
        if (d.get("source") or "service") == "service":
            sched = self.db.get_kv(f"pbi_sched:{did}")
            if sched is None or sched.get("_ts", 0) < time.time() - 6 * 3600:
                c, _ = self.client()
                if c is not None:
                    try:
                        sched = {**(c.get_refresh_schedule(d["workspace_id"], did) or {}), "_ts": time.time()}
                        self.db.set_kv(f"pbi_sched:{did}", sched)
                    except Exception:  # noqa: BLE001
                        sched = None
        return {"dataset": d, "history": hist, "p90_min": self.store.p90_minutes(did), "schedule": sched,
                "linked": self.store.dataset_tables(did), "log": self.store.logs(40, dataset_id=did),
                "tables_cache": self.db.get_kv(f"pbi_tj:{did}"), "meta": self.store.meta_all().get(did), "muted_until": self.muted().get(did),
                "sla": insights.sla_state(self.store.meta_all().get(did), hist, self.store.median_minutes(did), time.time())}

    def browse(self, progress=None) -> dict:
        """«Carica da PBI»: tutti i workspace e dataset visibili, con l'ultimo refresh (in parallelo)."""
        c = self.need_client()
        wss = c.list_workspaces()
        from concurrent.futures import ThreadPoolExecutor
        out = []

        def one(ws):
            try:
                return ws, c.list_datasets(ws["id"])
            except Exception as e:  # noqa: BLE001
                return ws, e
        with ThreadPoolExecutor(max_workers=c.parallel) as pool:
            for i, (ws, dss) in enumerate(pool.map(one, wss)):
                if progress:
                    progress(f"workspace {i + 1}/{len(wss)}")
                if isinstance(dss, Exception):
                    continue
                for d in dss:
                    self.store.upsert_dataset(d, ws["id"], ws.get("name", ""))
                    out.append((ws["id"], d["id"]))
        if progress:
            progress(f"ultimo refresh di {len(out)} dataset")
        res = c.last_refresh_many(out, top=3)
        for ds, items in res.items():
            if not isinstance(items, Exception):
                self.store.save_refreshes(ds, items)
        self.store.log("BROWSE", "INFO", f"Caricati {len(wss)} workspace e {len(out)} dataset da Power BI", actor="monitor")
        self._ov_cache = None
        return {"workspaces": len(wss), "datasets": len(out)}

    def set_monitored(self, ids: list[str], on: bool) -> int:
        n = self.store.set_monitored(ids, on)
        self._ov_cache = None
        return n

    # ------------------------------------------------------------------ tabelle & job (Monitor del PBI Manager)
    def tables_jobs(self, did: str, force: bool = False, progress=None) -> dict:
        d = self.store.dataset(did)
        if not d:
            raise KeyError(did)
        cached = self.store.dataset_tables(did)
        dbs = [t["table_name"] for t in cached if t["schema_name"].lower() == "datasource"]
        info, fetch_error = "", ""
        c, auth = self.client()
        if (not dbs or force) and c is not None:
            if progress:
                progress("database sorgente")
            try:
                dbs = c.get_dataset_datasources(d["workspace_id"], did)
                for db in dbs:
                    self.store.add_dataset_table(did, "datasource", db)
            except Exception as e:  # noqa: BLE001
                fetch_error = str(e)[:200]
        if not dbs:
            return {"rows": [], "info": f"Errore datasources: {fetch_error}" if fetch_error else "Nessun database sorgente: accedi a Power BI per caricarli.",
                    "databases": [], "method": None, "ts": time.time()}
        allm = self.store.mappings(dbs)
        if not allm:
            return {"rows": [], "info": f"Nessun job collegato alle tabelle di {', '.join(dbs)}: cercali da «Job collegati», scheda «Ricerca automatica».", "databases": dbs, "method": None, "ts": time.time()}
        explicit = {(t["schema_name"].lower(), t["table_name"].lower()) for t in cached if t["schema_name"].lower() != "datasource"}
        maps, method, fuzzy_n = None, None, 0
        if explicit:
            f = [m for m in allm if (m["schema_name"].lower(), m["table_name"].lower()) in explicit]
            if f:
                maps, method = f, "collegamento esplicito"
        if maps is None and c is not None:
            model = None if force else self.db.get_kv(f"pbi_model:{did}")
            if not model or model.get("ts", 0) < time.time() - MODEL_TTL:
                model = {"ts": time.time(), "sources": [], "names": [], "via": None}
                for via, fn in (("Scanner API", c.get_model_table_sources_scanner), ("INFO.PARTITIONS", c.get_model_table_sources)):
                    if progress:
                        progress(via)
                    try:
                        src = fn(d["workspace_id"], did)
                    except Exception:  # noqa: BLE001
                        src = []
                    if src:
                        model.update(sources=src, via=via)
                        break
                if not model["sources"]:
                    if progress:
                        progress("probe tabelle del modello")
                    cands = set(m["table_name"] for m in allm)
                    for n in list(cands):
                        for p in PREFIXES:
                            if n.lower().startswith(p.lower()):
                                cands.add(n[len(p):])
                    try:
                        model.update(names=c.get_model_tables(d["workspace_id"], did, sorted(cands)), via="probe")
                    except Exception:  # noqa: BLE001
                        pass
                self.db.set_kv(f"pbi_model:{did}", model)
            if model["sources"]:
                st = {s["source_table"].lower() for s in model["sources"]}
                f = [m for m in allm if m["table_name"].lower() in st]
                if f:
                    maps, method = f, model["via"]
            elif model["names"]:
                low = {n.lower() for n in model["names"]}
                f = []
                for m in allm:
                    t = m["table_name"]
                    ok = t.lower() in low or any(t.lower().startswith(p.lower()) and t[len(p):].lower() in low for p in PREFIXES)
                    if not ok and any(fuzzy(t, n) for n in model["names"]):
                        ok, fuzzy_n = True, fuzzy_n + 1
                    if ok:
                        f.append(m)
                if f:
                    maps, method = f, "probe" + (f" ({fuzzy_n} per nome simile)" if fuzzy_n else "")
        if maps is None:
            maps = allm
            info = ("Power BI non autenticato: " if c is None else "Nomi delle tabelle Power BI diversi dai nomi SQL: ") + f"mostro tutti i {len(allm)} collegamenti dei database sorgente."
        else:
            info = f"{len(maps)}/{len(allm)} tabelle SQL del modello ({method})"
        if progress:
            progress("stato dei job")
        jobs = [m["job_name"] for m in maps if m["job_type"] == "AGENT_JOB" and m["job_name"]]
        runs, running, err = {}, {}, None
        try:
            runs = self.sql.last_runs(jobs) if jobs else {}
            running = self.sql.running_jobs() if jobs else {}
        except Exception as e:  # noqa: BLE001
            err = f"Stato job non disponibile: {str(e)[:160]}"
        rows = []
        for m in maps:
            r = runs.get(m["job_name"]) if m["job_name"] else None
            status = "View" if m["job_type"] == "VIEW" else ("Running" if m["job_name"] in running else (r["status"] if r else "Unknown"))
            rows.append({"mapping_id": m["mapping_id"], "database": m["database_name"], "schema": m["schema_name"], "table": m["table_name"],
                         "job_type": m["job_type"], "job": m["job_name"] or (f"{m['proc_schema']}.{m['proc_name']}" if m["proc_name"] else ""),
                         "status": status, "last_run": r["last_run"] if r else None, "dur_s": r["run_duration_sec"] if r else None,
                         "message": (r or {}).get("outcome_msg"), "running_since": running.get(m["job_name"]),
                         "linked": (m["schema_name"].lower(), m["table_name"].lower()) in explicit, "auto_retry": m.get("auto_retry"),
                         "max_retries": m.get("max_retries")})
        order = {"Failed": 0, "Cancelled": 1, "Retry": 1, "Running": 2, "Unknown": 3, "Succeeded": 4, "View": 5}
        rows.sort(key=lambda r: (order.get(r["status"], 3), r["table"].lower()))
        out = {"rows": rows, "info": info, "databases": dbs, "method": method, "error": err, "ts": time.time()}
        self.db.set_kv(f"pbi_tj:{did}", out)
        return out

    def link_all(self, did: str) -> int:
        tj = self.db.get_kv(f"pbi_tj:{did}") or self.tables_jobs(did)
        n = 0
        for r in tj["rows"]:
            if not r["linked"]:
                self.store.add_dataset_table(did, r["schema"], r["table"])
                n += 1
        self.store.log("LINK_ALL", "INFO", f"Collegate {n} tabelle/viste al dataset", dataset_id=did)
        self.db.execute("DELETE FROM kv WHERE k=?", (f"pbi_tj:{did}",))
        return n

    # ------------------------------------------------------------------ azioni
    def trigger_refresh(self, did: str, actor: str = "dashboard") -> str:
        d = self.store.dataset(did)
        if not d or (d.get("source") or "service") != "service":
            raise ValueError("Refresh manuale disponibile solo per i dataset del Power BI Service")
        rid = self.need_client().trigger_refresh(d["workspace_id"], did)
        self.store.save_refreshes(did, [{"requestId": rid, "startTime": time.time(), "status": "Unknown", "refreshType": "ViaApi"}], triggered_by="manual")
        self.store.log("PBI_TRIGGER", "INFO", f"Refresh avviato a mano (request_id={rid})", dataset_id=did, actor=actor)
        self.db.audit(actor, "pbi_refresh", None, {"dataset_id": did, "dataset": d["dataset_name"], "request_id": rid})
        self._ov_cache = None
        return rid

    def start_job(self, job: str, actor: str = "dashboard") -> None:
        if job in self.sql.running_jobs():
            raise ValueError(f"Il job '{job}' è già in esecuzione")
        self.sql.start_job(job)
        self.store.log("JOB_START", "INFO", f"Job avviato a mano: {job}", job_name=job, actor=actor)
        self.db.audit(actor, "pbi_start_job", None, {"job": job})

    def _pipeline_task(self, ws: str, did: str, force: bool, actor: str, progress=None):
        from .pipeline import Pipeline
        lock_ok = self._orch_lock.acquire(timeout=1)
        if not lock_ok:
            raise RuntimeError("È già in corso un'altra orchestrazione: riprova tra poco.")
        try:
            if progress:
                progress("in corso")

            def alert(sev, msg, ctx):
                self._raise(sev, msg, ctx, key=f"pbiorch:{ctx.get('job_name')}", kind="pbi_orchestration")
            p = Pipeline(self.store, self.sql, self.need_client(), self.cfg, alert=alert, actor=actor,
                         sleep=(lambda s: None) if self.demo else time.sleep)
            r = p.run(ws, did, force_refresh=force)
            self._ov_cache = None
            return {"tables_checked": r.tables_checked, "tables_ok": r.tables_ok, "tables_failed": r.tables_failed,
                    "refresh_triggered": r.pbi_refresh_triggered, "refresh_status": r.pbi_refresh_status, "error": r.error}
        finally:
            self._orch_lock.release()

    def run_pipeline(self, did: str, force: bool, actor: str) -> str:
        d = self.store.dataset(did)
        if not d:
            raise KeyError(did)
        self.db.audit(actor, "pbi_pipeline", None, {"dataset_id": did, "force": force})
        return self.tasks.start("pipeline", self._pipeline_task, d["workspace_id"], did, force, actor)

    # ------------------------------------------------------------------ discovery
    def discovery(self, databases: list[str], progress=None) -> dict:
        from .discovery import SQLDiscovery
        disc = SQLDiscovery(self.sql)
        disc.parallel = self.sql.parallel
        done = []
        r = disc.discover(databases, progress=lambda db: (done.append(db), progress and progress(f"{len(done)}/{len(databases)} database")))
        rows = [{"database": m.database_name, "schema": m.table_schema, "table": m.table_name, "proc": m.proc_fqn if m.proc_name else "",
                 "job": m.job_name, "kind": m.source_kind, "type": m.job_type} for m in r.combined_mappings]
        existing = {(m["database_name"].lower(), m["schema_name"].lower(), m["table_name"].lower()) for m in self.store.mappings(databases)}
        for x in rows:
            x["exists"] = (x["database"].lower(), x["schema"].lower(), x["table"].lower()) in existing
        return {"rows": rows, "error": r.error, "procs": len(r.proc_table_deps), "views": len(r.view_table_deps), "jobs": len(r.job_proc_deps)}

    def import_discovered(self, rows: list[dict], overwrite: bool = False) -> int:
        n = 0
        have = {(m["database_name"].lower(), m["schema_name"].lower(), m["table_name"].lower()) for m in self.store.mappings()}
        for x in rows:
            key = (x["database"].lower(), x["schema"].lower(), x["table"].lower())
            if key in have and not overwrite:
                continue
            proc_schema, _, proc_name = (x.get("proc") or "").rpartition(".")
            jt = "AGENT_JOB" if x.get("job") else ("STORED_PROC" if proc_name else "VIEW")
            try:
                self.store.upsert_mapping({"database_name": x["database"], "schema_name": x["schema"], "table_name": x["table"], "job_type": jt,
                                           "job_name": x.get("job") or None, "proc_schema": proc_schema or None, "proc_name": proc_name or None,
                                           "notes": "da Discovery"})
                have.add(key)
                n += 1
            except ValueError:
                continue
        self.store.log("DISCOVERY_IMPORT", "SUCCESS", f"{n} mapping importati da Discovery")
        return n

    # ------------------------------------------------------------------ v8.1: scadenze, silenzi, azioni multiple, analisi
    def set_meta(self, did: str, b: dict, actor: str) -> dict:
        if not self.store.dataset(did):
            raise KeyError(did)
        self.store.set_meta(did, (b.get("deadline") or "").strip() or None, b.get("days") or "weekdays", b.get("note") or "", b.get("contact") or "")
        self.db.audit(actor, "pbi_meta", None, {"dataset_id": did, "deadline": b.get("deadline")})
        self._ov_cache = None
        return self.store.meta_all().get(did) or {}

    KINDS = ("pbi_refresh_failed", "pbi_refresh_long", "pbi_sla", "pbi_orchestration")

    def muted(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for s in self.db.active_silences():
            if s["kind"] in self.KINDS and s["match"]:
                out[s["match"]] = max(out.get(s["match"], 0), s["until"])
        return out

    def mute(self, ids: list[str], hours: float, actor: str, note: str = "") -> int:
        n = 0
        for did in ids:
            if hours <= 0:
                for s in self.db.active_silences():
                    if s["kind"] in self.KINDS and s["match"] == did:
                        self.db.execute("DELETE FROM silences WHERE id=?", (s["id"],))
                continue
            for k in self.KINDS:
                self.db.add_silence(k, did, hours, note or f"Power BI: silenziato da {actor}")
            n += 1
        self.db.audit(actor, "pbi_mute", None, {"ids": len(ids), "hours": hours})
        self._ov_cache = None
        return n

    def bulk(self, action: str, ids: list[str], actor: str, progress=None) -> dict:
        """Azioni su più dataset: refresh (uno dopo l'altro, max 4 al secondo per non saturare l'API) o pipeline (in fila)."""
        ok, ko = [], []
        for i, did in enumerate(ids):
            if progress:
                progress(f"{i + 1}/{len(ids)}")
            try:
                if action == "refresh":
                    self.trigger_refresh(did, actor)
                    time.sleep(0 if self.demo else 0.25)
                elif action == "pipeline":
                    d = self.store.dataset(did)
                    r = self._pipeline_task(d["workspace_id"], did, True, actor)
                    if r.get("error"):
                        raise RuntimeError(r["error"])
                else:
                    raise ValueError("azione sconosciuta")
                ok.append(did)
            except Exception as e:  # noqa: BLE001
                ko.append({"dataset_id": did, "error": str(e)[:200]})
        self.store.log("BULK_" + action.upper(), "SUCCESS" if not ko else "WARN", f"{len(ok)} ok, {len(ko)} errori su {len(ids)} dataset", actor=actor)
        return {"ok": len(ok), "errors": ko}

    def context(self, did: str, ts: float | None = None) -> dict:
        h = self.store.durations(did, 60)
        r = next((x for x in h if ts is None or abs(x["start_ts"] - ts) < 1), None) if h else None
        if not r:
            raise KeyError(did)
        t1 = r["end_ts"] or time.time()
        out = insights.sql_context(self.db, r["start_ts"] - 15 * 60, t1 + 5 * 60)
        out["refresh"] = r
        out["hint"] = insights.hint((r.get("error_message") or "") + " " + (r.get("error_code") or "")) if r["status"] in ("Failed", "Disabled") else None
        tj = self.db.get_kv(f"pbi_tj:{did}") or {}
        out["tables_bad"] = [x for x in tj.get("rows", []) if x["status"] in ("Failed", "Cancelled", "Retry")][:15]
        return out
