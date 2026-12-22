"""Incidents: anomalies that belong together are grouped, the probable root cause is picked, and what the user did
about it is remembered so the next similar incident comes with 'last time: ...'.

Rules only (no AI): events within a time window that share an entity (job, session, database, metric) or are all
'system load' kinds join the same incident; the earliest, highest-priority event is the probable cause and the rest
are consequences. Closed incidents that have a recorded cause/action are the memory used for suggestions.
"""
from __future__ import annotations

import json
import time

from .storage import Storage

# higher = more likely a cause than a symptom
PRIORITY = {"deadlock": 85, "blocking": 90, "open_transaction": 80, "log_space": 78, "io_latency": 70, "tempdb": 66,
            "memory_grant": 64, "memory_pressure": 62, "plan_regression": 60, "job_regression": 58, "job_slow": 55,
            "long_running": 52, "job_forecast": 35, "spike": 40, "baseline_deviation": 30, "job_failed": 45,
            "maintenance": 10, "collector_down": 5}
SYSTEM_KINDS = {"spike", "blocking", "memory_pressure", "baseline_deviation", "job_slow", "long_running", "io_latency",
                "memory_grant", "tempdb", "open_transaction", "deadlock", "job_failed", "log_space", "job_regression",
                "job_forecast", "plan_regression"}
LABEL = {"blocking": "Blocco", "deadlock": "Deadlock", "spike": "Picco di carico", "baseline_deviation": "Fuori dal normale",
         "job_slow": "Job lento", "job_regression": "Job che peggiora", "job_failed": "Job fallito", "io_latency": "Latenza disco",
         "memory_pressure": "Pressione memoria", "long_running": "Richiesta lunga", "log_space": "Log pieno", "tempdb": "tempdb",
         "open_transaction": "Transazione aperta", "memory_grant": "Attesa memoria", "plan_regression": "Piano peggiorato",
         "job_forecast": "Previsione sforamento", "pbi_refresh_failed": "Refresh Power BI fallito",
         "pbi_refresh_long": "Refresh Power BI lungo", "pbi_sla": "Power BI in ritardo", "pbi_gateway": "Gateway Power BI",
         "pbi_auth": "Accesso Power BI scaduto", "pbi_orchestration": "Orchestrazione Power BI", "ssis_failures": "Pacchetto SSIS fallito",
         "ssis_slow": "Pacchetto SSIS lento", "ssas_long": "Elaborazione SSAS lunga"}


def entities(kind: str, details: dict) -> set[str]:
    d = details or {}
    out: set[str] = set()
    for k in ("job", "job_name", "head_job"):
        if d.get(k):
            out.add(f"job:{d[k]}")
    for k in ("session_id", "head_session"):
        if d.get(k):
            out.add(f"sid:{d[k]}")
    for k in ("db", "database"):
        if d.get(k):
            out.add(f"db:{d[k]}")
    if d.get("metric"):
        out.add(f"metric:{d['metric']}")
    if d.get("dataset_id"):  # Power BI: alerts about the same dataset belong together
        out.add(f"pbi:{d['dataset_id']}")
    return out


def _sev_rank(s: str) -> int:
    return {"info": 0, "warning": 1, "critical": 2}.get(s, 0)


def _ents(inc: dict) -> set[str]:
    return set(json.loads(inc.get("entities") or "[]"))


def _kinds(inc: dict) -> set[str]:
    return set(json.loads(inc.get("kinds") or "[]"))


def attach(db: Storage, aid: int, a: dict, now: float | None = None, window_min: int = 20) -> int | None:
    """Put anomaly `aid` (dict `a` as raised by the collector) into an open incident or open a new one. Returns incident id."""
    now = now or time.time()
    kind = a["kind"]
    if kind in ("maintenance", "collector_down"):
        return None
    ents = entities(kind, a.get("details") or {})
    cands = db.query("SELECT * FROM incidents WHERE status='open' AND last_ts >= ? ORDER BY last_ts DESC", (now - window_min * 60,))
    inc = None
    for c in cands:
        if _ents(c) & ents or (kind in SYSTEM_KINDS and _kinds(c) & SYSTEM_KINDS):
            inc = c
            break
    if inc is None:
        iid = db.execute("INSERT INTO incidents(first_ts,last_ts,status,severity,title,chain,kinds,entities,n_events) "
                         "VALUES(?,?,?,?,?,?,?,?,0)", (now, now, "open", a["severity"], "", "[]", "[]", "[]"))
    else:
        iid = inc["id"]
    db.execute("UPDATE anomalies SET incident_id=? WHERE id=?", (iid, aid))
    refresh(db, iid)
    return iid


def _chain(rows: list[dict]) -> tuple[list[dict], dict | None]:
    """Chronological chain with roles. Root = highest priority among events in the first third of the incident's life
    (an early cause beats a later, more 'important'-looking consequence)."""
    if not rows:
        return [], None
    rows = sorted(rows, key=lambda r: r["ts"])
    t0, t1 = rows[0]["ts"], rows[-1]["ts"]
    early = [r for r in rows if r["ts"] <= t0 + max(300, (t1 - t0) / 3)]
    root = max(early, key=lambda r: (PRIORITY.get(r["kind"], 20), _sev_rank(r["severity"]), -r["ts"]))
    chain = []
    for r in rows:
        if r["id"] == root["id"]:
            role = "causa"
        elif r["ts"] >= root["ts"] and PRIORITY.get(r["kind"], 20) <= PRIORITY.get(root["kind"], 20) + 25:
            role = "conseguenza"
        else:
            role = "correlato"
        chain.append({"id": r["id"], "ts": r["ts"], "kind": r["kind"], "severity": r["severity"], "message": r["message"], "role": role})
    return chain, root


def fingerprint(root_kind: str, ents: set[str], kinds: set[str]) -> str:
    main = sorted(e for e in ents if e.startswith(("job:", "db:", "metric:", "pbi:")))[:2]
    return root_kind + "|" + ",".join(main) + "|" + ",".join(sorted(kinds))


def refresh(db: Storage, iid: int) -> None:
    rows = db.query("SELECT id, ts, kind, severity, message, details FROM anomalies WHERE incident_id=? ORDER BY ts", (iid,))
    if not rows:
        return
    chain, root = _chain(rows)
    ents: set[str] = set()
    for r in rows:
        ents |= entities(r["kind"], json.loads(r["details"] or "{}"))
    kinds = {r["kind"] for r in rows}
    sev = max((r["severity"] for r in rows), key=_sev_rank)
    main_ent = next((e.split(":", 1)[1] for e in sorted(ents) if e.startswith("job:")), None) or \
        next((e.split(":", 1)[1] for e in sorted(ents) if e.startswith("db:")), None)
    title = LABEL.get(root["kind"], root["kind"]) + (f" - {main_ent}" if main_ent else "")
    if len(kinds) > 1:
        title += f" (+{len(rows) - 1} eventi)"
    others = [c for c in chain if c["role"] != "causa"]
    cause = f"Probabile causa: {root['message']}"
    if others:
        cause += f" - da lì: {', '.join(sorted({LABEL.get(c['kind'], c['kind']) for c in others}))}."
    db.execute("UPDATE incidents SET last_ts=?, first_ts=?, severity=?, title=?, root_cause=?, root_anomaly_id=?, chain=?, kinds=?, "
               "entities=?, fingerprint=?, n_events=? WHERE id=?",
               (rows[-1]["ts"], rows[0]["ts"], sev, title, cause, root["id"], json.dumps(chain), json.dumps(sorted(kinds)),
                json.dumps(sorted(ents)), fingerprint(root["kind"], ents, kinds), len(rows), iid))


def relabel(db: Storage) -> int:
    """v9.3: incidents saved by older versions may have a raw kind as title (e.g. 'pbi_refresh_long'): give them the label."""
    n = 0
    for k, lab in LABEL.items():
        if "_" not in k:
            continue
        for r in db.query("SELECT id, title FROM incidents WHERE title = ? OR title LIKE ?", (k, k + " %")):
            if not r["title"].startswith(k):
                continue
            db.execute("UPDATE incidents SET title=? WHERE id=?", (lab + r["title"][len(k):], r["id"]))
            n += 1
    return n


def close_stale(db: Storage, now: float | None = None, window_min: int = 20) -> int:
    """Incidents quiet for 2 windows are closed (still open to notes: 'resolve' can be recorded afterwards)."""
    now = now or time.time()
    cur = db.query("SELECT id FROM incidents WHERE status='open' AND last_ts < ?", (now - 2 * window_min * 60,))
    for r in cur:
        db.execute("UPDATE incidents SET status='closed' WHERE id=?", (r["id"],))
    return len(cur)


# ------------------------------------------------------------------ memory
def _score(a: dict, b: dict) -> float:
    ka, kb = _kinds(a), _kinds(b)
    ea = {e for e in _ents(a) if e.startswith(("job:", "db:", "metric:", "pbi:"))}
    eb = {e for e in _ents(b) if e.startswith(("job:", "db:", "metric:", "pbi:"))}
    j = len(ka & kb) / max(len(ka | kb), 1)
    e = len(ea & eb) / max(len(ea | eb), 1) if (ea or eb) else 0.5
    root = 0.2 if (a.get("fingerprint") or "").split("|")[0] == (b.get("fingerprint") or "").split("|")[0] else 0.0
    return round(0.4 * j + 0.4 * e + root, 3)


def similar(db: Storage, inc: dict, limit: int = 3, min_score: float = 0.55) -> list[dict]:
    """Past incidents with recorded cause/action that look like `inc`, best first."""
    rows = db.query("SELECT * FROM incidents WHERE id<>? AND (cause_note<>'' OR action_note<>'') AND cause_note IS NOT NULL "
                    "ORDER BY first_ts DESC LIMIT 300", (inc["id"],))
    out = []
    for r in rows:
        s = _score(inc, r)
        if s >= min_score:
            out.append({"id": r["id"], "score": s, "ts": r["first_ts"], "title": r["title"], "outcome": r["outcome"],
                        "cause_note": r["cause_note"], "action_note": r["action_note"], "resolved_by": r["resolved_by"]})
    out.sort(key=lambda x: (-x["score"], -x["ts"]))
    return out[:limit]


def suggestion(sim: list[dict]) -> str | None:
    if not sim:
        return None
    ok = [s for s in sim if s.get("outcome") == "risolto" and s.get("action_note")]
    best = (ok or sim)[0]
    when = time.strftime("%d/%m/%Y", time.localtime(best["ts"]))
    txt = f"Già visto {len(sim)} volta/e. Il {when}: causa «{best['cause_note'] or 'n/d'}»"
    if best.get("action_note"):
        txt += f", azione «{best['action_note']}»" + (f" ({best['outcome']})" if best.get("outcome") else "")
    return txt + "."


def resolve(db: Storage, iid: int, outcome: str, cause: str, action: str, who: str = "dashboard") -> dict:
    if outcome not in ("risolto", "non risolto", "falso allarme"):
        raise ValueError("esito non valido")
    inc = db.query("SELECT id FROM incidents WHERE id=?", (iid,))
    if not inc:
        raise KeyError(iid)
    db.execute("UPDATE incidents SET outcome=?, cause_note=?, action_note=?, resolved_by=?, resolved_ts=?, status='closed' WHERE id=?",
               (outcome, (cause or "").strip()[:600], (action or "").strip()[:600], who, time.time(), iid))
    from . import noise
    noise.record(db, iid)       # v9.5: per proporre meno rumore dopo più falsi allarmi uguali
    db.audit(who, "incident_resolved", None, {"incident": iid, "outcome": outcome})
    return get(db, iid)


def _fmt(r: dict) -> dict:
    r = dict(r)
    for k in ("chain", "kinds", "entities"):
        r[k] = json.loads(r.get(k) or "[]")
    return r


def get(db: Storage, iid: int) -> dict | None:
    rows = db.query("SELECT * FROM incidents WHERE id=?", (iid,))
    if not rows:
        return None
    inc = _fmt(rows[0])
    sim = similar(db, rows[0])
    inc["similar"] = sim
    inc["suggestion"] = suggestion(sim)
    return inc


def listing(db: Storage, days: int = 14, limit: int = 100) -> list[dict]:
    rows = db.query("SELECT * FROM incidents WHERE last_ts >= ? ORDER BY last_ts DESC LIMIT ?", (time.time() - days * 86400, limit))
    out = []
    for r in rows:
        x = _fmt(r)
        x.pop("chain", None)
        x["seen_before"] = len(similar(db, r, limit=10)) if r["status"] == "open" or not r["outcome"] else None
        out.append(x)
    return out


def in_range(db: Storage, t0: float, t1: float) -> list[dict]:
    """Incident spans overlapping [t0, t1] (for the chart overlays)."""
    rows = db.query("SELECT id, first_ts, last_ts, status, severity, title, outcome FROM incidents WHERE last_ts >= ? AND first_ts <= ? ORDER BY first_ts", (t0, t1))
    return rows


def patterns(db: Storage, days: int = 60, min_count: int = 3) -> list[dict]:
    """Incidents with the same fingerprint that keep coming back, with the usual hour and the last recorded action."""
    from collections import Counter
    rows = db.query("SELECT * FROM incidents WHERE first_ts >= ? AND fingerprint IS NOT NULL", (time.time() - days * 86400,))
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["fingerprint"], []).append(r)
    out = []
    for fp, g in groups.items():
        if len(g) < min_count:
            continue
        hours = Counter(time.localtime(x["first_ts"]).tm_hour for x in g)
        h, n = hours.most_common(1)[0]
        noted = [x for x in g if x["action_note"]]
        last = max(g, key=lambda x: x["first_ts"])
        out.append({"title": last["title"], "count": len(g), "usual_hour": h, "usual_hour_share": n / len(g), "last_ts": last["first_ts"],
                    "last_incident": last["id"], "last_action": (max(noted, key=lambda x: x["first_ts"])["action_note"] if noted else None),
                    "hint": f"Si ripete {len(g)} volte in {days} g" + (f", di solito verso le {h:02d}:00" if n / len(g) >= 0.5 else "") +
                            ": conviene una correzione strutturale (orari, indice, statistiche) invece di intervenire ogni volta."})
    out.sort(key=lambda x: (-x["count"], -x["last_ts"]))
    return out[:15]


def summary_text(db: Storage, iid: int, server: str = "") -> str | None:
    """Plain-text summary of an incident, ready to paste in a chat or an email."""
    x = get(db, iid)
    if not x:
        return None
    t = lambda ts: time.strftime("%d/%m/%Y %H:%M", time.localtime(ts))  # noqa: E731
    lines = [f"Incidente #{x['id']}{' - ' + server if server else ''}: {x['title']}", f"Quando: {t(x['first_ts'])} - {t(x['last_ts'])} ({x['severity']}, {x['n_events']} eventi)",
             x["root_cause"] or "", "", "Catena:"]
    lines += [f"  {time.strftime('%H:%M', time.localtime(c['ts']))} [{c['role']}] {c['message']}" for c in x["chain"]]
    if x.get("outcome"):
        lines += ["", f"Esito: {x['outcome']}", f"Causa accertata: {x['cause_note'] or 'n/d'}", f"Azione: {x['action_note'] or 'n/d'}"]
    elif x.get("suggestion"):
        lines += ["", x["suggestion"]]
    return "\n".join(lines)
