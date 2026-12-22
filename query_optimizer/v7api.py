"""v7 API: timeline, heatmap, calendar, compare, changes/deploys, costs, cases (triage), brief, SLO, saved views, free questions to Claude.
Everything is computed from the monitor's own history; Claude is only called by POST /api/v7/ask (a click of the user)."""
from __future__ import annotations

import json
import time
from datetime import datetime

from fastapi import FastAPI, HTTPException, Query, Request

from . import analytics, incidents as _inc, slo as _slo
from .storage import Storage

TRIAGE = ("nuovo", "in_analisi", "risolto", "ignorato")
CHANGE_KINDS = ("manual", "deploy", "schedule", "index", "release", "stats", "config")


def _dow_hour(ts: float) -> tuple[int, int]:
    lt = time.localtime(ts)
    return lt.tm_wday, lt.tm_hour


def timeline(db: Storage, t0: float, t1: float) -> dict:
    jobs = analytics.jobs_timeline(db, (t1 - t0) / 60, t0, t1)
    procs = db.query("SELECT db, obj, session_id, MIN(ts - elapsed_ms/1000.0) AS start, MAX(ts) AS end FROM requests "
                     "WHERE ts BETWEEN ? AND ? AND job_name IS NULL AND obj IS NOT NULL AND obj <> '' GROUP BY db, obj, session_id", (t0, t1))
    procs = [p for p in procs if p["end"] - p["start"] >= 20]
    procs.sort(key=lambda p: p["start"] - p["end"])
    blocks = db.query("SELECT id, head_session, head_login, head_program, first_seen, COALESCE(resolved_at, last_seen) AS end, resolved_at, "
                      "max_blocked, max_wait_ms, root_cause FROM blocking_events WHERE COALESCE(resolved_at, last_seen) >= ? AND first_seen <= ? ORDER BY first_seen", (t0, t1))
    inc = _inc.in_range(db, t0, t1)
    m = analytics.metrics_window(db, (t1 - t0) / 60, t0, t1, points=240)
    return {"t0": t0, "t1": t1, "jobs": jobs, "procs": procs[:40], "blocks": blocks, "incidents": inc,
            "cpu": [{"ts": r["ts"], "cpu": r.get("cpu_sql"), "blocked": r.get("blocked_processes")} for r in m]}


def heatmap(db: Storage, days: int) -> dict:
    since = time.time() - days * 86400
    rows = db.query("SELECT CAST(strftime('%w', ts, 'unixepoch', 'localtime') AS INTEGER) AS w, CAST(strftime('%H', ts, 'unixepoch', 'localtime') AS INTEGER) AS h, "
                    "AVG(cpu_sql) AS a, MAX(cpu_sql) AS m, COUNT(*) AS n FROM metrics WHERE ts >= ? GROUP BY w, h", (since,))
    base = {(r["dow"], r["hour"]): r for r in db.query("SELECT dow, hour, median, mad, p95, n FROM metric_baselines WHERE metric='cpu_sql'")}
    cells = []
    for r in rows:
        dow = (r["w"] + 6) % 7
        b = base.get((dow, r["h"])) or base.get((7 if dow < 5 else 8, r["h"]))
        cells.append({"dow": dow, "hour": r["h"], "avg": round(r["a"] or 0, 1), "max": round(r["m"] or 0, 1), "n": r["n"],
                      "p95": round(b["p95"], 1) if b else None, "median": round(b["median"], 1) if b else None,
                      "anomaly": bool(b and b["n"] >= 40 and (r["a"] or 0) > b["p95"] + 5)})
    first = db.query("SELECT MIN(ts) t FROM metrics")[0]["t"]
    return {"days": days, "cells": cells, "since": first}


def calendar(db: Storage, cfg, days: int) -> dict:
    since = time.time() - days * 86400
    runs = db.query("SELECT job, run_start, run_end FROM job_runs WHERE run_end >= ? AND run_start <= ? AND run_end > run_start", (since, time.time()))
    slots: dict[tuple, dict] = {}
    seen_days: dict[int, set] = {}
    for r in runs:
        a, b = r["run_start"], r["run_end"]
        t = a - (a % 3600)
        while t < b:
            lt = time.localtime(t)
            k = (lt.tm_wday, lt.tm_hour)
            day = time.strftime("%Y-%m-%d", lt)
            slots.setdefault(k, {}).setdefault(day, set()).add(r["job"])
            seen_days.setdefault(lt.tm_wday, set()).add(day)
            t += 3600
    cells = []
    for (w, h), perday in slots.items():
        names: dict[str, int] = {}
        for js in perday.values():
            for j in js:
                names[j] = names.get(j, 0) + 1
        nd = max(1, len(seen_days.get(w, ())))
        avg = sum(len(js) for js in perday.values()) / nd
        top = sorted(names, key=lambda x: -names[x])[:4]
        cells.append({"dow": w, "hour": h, "avg": round(avg, 2), "max": max(len(js) for js in perday.values()), "jobs": top})
    # pairs of jobs that overlap on many days, and whether they touch the same tables
    by_job: dict[str, list] = {}
    for r in runs:
        by_job.setdefault(r["job"], []).append((r["run_start"], r["run_end"]))
    pairs: dict[tuple, dict] = {}
    names = sorted(by_job)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            n, tot = 0, 0.0
            for s1, e1 in by_job[a]:
                for s2, e2 in by_job[b]:
                    ov = min(e1, e2) - max(s1, s2)
                    if ov > 60:
                        n += 1
                        tot += ov
            if n >= 3:
                pairs[(a, b)] = {"a": a, "b": b, "days": n, "avg_min": round(tot / n / 60, 1)}
    shared: dict[tuple, list] = {}
    try:
        from . import deps
        g = deps.graph_from_db(db, cfg)
        tabs = {}
        for nid, n in g.nodes.items():
            pass
        for (a, b), p in pairs.items():
            ia, ib = deps.impact(g, "job:" + a), deps.impact(g, "job:" + b)
            ta = {x.get("label") for x in ((ia or {}).get("uses") or []) if x.get("kind") == "table"}
            tb = {x.get("label") for x in ((ib or {}).get("uses") or []) if x.get("kind") == "table"}
            if ta & tb:
                shared[(a, b)] = sorted(ta & tb)[:3]
    except Exception:  # noqa: BLE001
        pass
    out = sorted(pairs.values(), key=lambda p: -p["days"] * p["avg_min"])[:12]
    for p in out:
        p["shared_tables"] = shared.get((p["a"], p["b"]), [])
    return {"days": days, "cells": cells, "pairs": out}


def _window_stats(db: Storage, a: float, b: float) -> dict:
    m = db.query("SELECT AVG(cpu_sql) cpu, MAX(cpu_sql) cpu_max, AVG(batch_per_sec) batch, MAX(blocked_processes) blocked, COUNT(*) n FROM metrics WHERE ts BETWEEN ? AND ?", (a, b))[0]
    w = db.query("SELECT wait_type, SUM(delta_ms) ms FROM waits WHERE ts BETWEEN ? AND ? GROUP BY wait_type ORDER BY ms DESC LIMIT 8", (a, b))
    secs = max(1.0, b - a)
    jr = db.query("SELECT job, AVG(dur_s) d, COUNT(*) n, SUM(status=0) f FROM job_runs WHERE run_start BETWEEN ? AND ? GROUP BY job", (a, b))
    nb = db.query("SELECT COUNT(*) c FROM blocking_events WHERE first_seen BETWEEN ? AND ?", (a, b))[0]["c"]
    ni = db.query("SELECT COUNT(*) c FROM incidents WHERE first_ts BETWEEN ? AND ?", (a, b))[0]["c"]
    nd = db.query("SELECT COUNT(*) c FROM deadlocks WHERE seen_ts BETWEEN ? AND ?", (a, b))[0]["c"]
    return {"cpu": m["cpu"], "cpu_max": m["cpu_max"], "batch": m["batch"], "blocked_max": m["blocked"], "samples": m["n"],
            "waits": {r["wait_type"]: r["ms"] / secs for r in w}, "jobs": {r["job"]: {"dur": r["d"], "n": r["n"], "failed": r["f"] or 0} for r in jr},
            "blocks": nb, "incidents": ni, "deadlocks": nd}


def compare(db: Storage, a0: float, a1: float, b0: float, b1: float) -> dict:
    A, B = _window_stats(db, a0, a1), _window_stats(db, b0, b1)
    diffs = []
    for job in set(A["jobs"]) | set(B["jobs"]):
        x, y = A["jobs"].get(job), B["jobs"].get(job)
        if x and y and x["dur"] and y["dur"]:
            ch = y["dur"] / x["dur"] - 1
            if abs(ch) >= 0.10 and abs(y["dur"] - x["dur"]) >= 60:
                diffs.append({"type": "Durata job", "what": job, "before": round(x["dur"]), "after": round(y["dur"]), "change": round(ch, 3)})
        if (y or {}).get("failed", 0) > (x or {}).get("failed", 0):
            diffs.append({"type": "Fallimenti job", "what": job, "before": (x or {}).get("failed", 0), "after": y["failed"], "change": None})
    for wt in set(A["waits"]) | set(B["waits"]):
        x, y = A["waits"].get(wt, 0), B["waits"].get(wt, 0)
        if max(x, y) >= 20 and (y > 1.5 * x + 10 or x > 1.5 * y + 10):
            diffs.append({"type": "Wait (ms/s)", "what": wt, "before": round(x, 1), "after": round(y, 1), "change": round(y / x - 1, 2) if x else None})
    diffs.sort(key=lambda d: -abs(d["change"] or 1))
    return {"a": A, "b": B, "diffs": diffs[:40]}


def changes(db: Storage, days: int) -> list[dict]:
    now = time.time()
    out = []
    from . import fixes
    for a in db.query("SELECT * FROM annotations WHERE ts >= ? ORDER BY ts DESC", (now - days * 86400,)):
        if a.get("target"):       # v9.5: effetto misurato sul job o sulla procedura indicati, non su tutto il server
            r = fixes.with_result(db, a, now)["result"]
            out.append({**{k: a[k] for k in ("id", "ts", "text", "kind", "author", "target", "target_kind", "check_days")},
                        "verdict": r["verdict"], "detail": r["text"], "done": r["done"], "until": r["until"], "before": r["before"], "after": r["after"]})
            continue
        a = {k: a[k] for k in ("id", "ts", "text", "kind", "author")}
        ts = a["ts"]
        before = _window_stats(db, ts - 86400, ts)
        after_end = min(now, ts + 86400)
        after = _window_stats(db, ts, after_end)
        a["verdict"], a["detail"] = "dati insufficienti", ""
        if after_end - ts >= 6 * 3600 and before["samples"] > 100 and after["samples"] > 100:
            ratios = [after["jobs"][j]["dur"] / before["jobs"][j]["dur"] for j in set(before["jobs"]) & set(after["jobs"])
                      if before["jobs"][j]["dur"] and after["jobs"][j]["dur"] and before["jobs"][j]["dur"] > 60]
            ratios.sort()
            med = ratios[len(ratios) // 2] if ratios else 1.0
            dcpu = (after["cpu"] or 0) - (before["cpu"] or 0)
            dbl = after["blocks"] - before["blocks"]
            score = (med - 1) * 100 + dcpu * 0.5 + dbl * 8
            a["verdict"] = "peggiorato" if score > 8 else "migliorato" if score < -8 else "neutro"
            a["detail"] = f"durata job {((med - 1) * 100):+.0f}%, CPU {dcpu:+.0f} punti, blocchi {dbl:+d}"
        a["before"] = {k: before[k] for k in ("cpu", "blocks", "deadlocks")}
        a["after"] = {k: after[k] for k in ("cpu", "blocks", "deadlocks")}
        out.append(a)
    return out


def costs(db: Storage, days: int, by: str) -> dict:
    mins = days * 1440
    tot = analytics.by_user(db, mins, by)
    half = {r["who"]: r for r in analytics.by_user(db, max(1, mins // 2), by)}
    rows = []
    sum_cpu = sum((r.get("cpu_ms") or 0) for r in tot) or 1
    for r in tot[:25]:
        rec = half.get(r["who"])
        c_all, c_rec = r.get("cpu_ms") or 0, (rec or {}).get("cpu_ms") or 0
        prev = c_all - c_rec
        trend = (c_rec / prev - 1) if prev > 0 and c_rec else None
        rows.append({"who": r["who"], "program": r.get("program"), "cpu_h": round(c_all / 3.6e6, 2), "reads": r.get("reads"), "share": round(100 * c_all / sum_cpu, 1), "trend": round(trend, 2) if trend is not None else None})
    first = db.query("SELECT MIN(ts) t FROM requests")[0]["t"]
    return {"days": days, "by": by, "rows": rows, "since": first}


def cases(db: Storage, days: int) -> list[dict]:
    out = []
    for x in _inc.listing(db, days, 200):
        r = db.query("SELECT triage, assignee, triage_note, ticket FROM incidents WHERE id=?", (x["id"],))
        t = r[0] if r else {}
        x["triage"] = t.get("triage") or ("risolto" if x.get("status") == "closed" else "nuovo")
        x["assignee"], x["triage_note"], x["ticket"] = t.get("assignee"), t.get("triage_note"), t.get("ticket")
        out.append(x)
    return out


def _pbi_brief(db: Storage, since: float, now: float) -> dict | None:
    """Riga Power BI del riepilogo (v8.1): refresh falliti nel periodo e scadenze di oggi."""
    try:
        from .pbi import insights
        from .pbi.store import PbiStore
        st = PbiStore(db)
        mon = {d["dataset_id"]: d for d in st.monitored()}
        if not mon:
            return None
        rows = db.query("SELECT dataset_id, status FROM pbi_refreshes WHERE start_ts >= ?", (since,))
        rows = [r for r in rows if r["dataset_id"] in mon]
        failed = sorted({mon[r["dataset_id"]]["dataset_name"] for r in rows if r["status"] in ("Failed", "Disabled")})
        ok = sum(1 for r in rows if r["status"] == "Completed")
        miss = []
        for did, m in st.meta_all().items():
            if did in mon and m.get("deadline"):
                hist = db.query("SELECT start_ts, end_ts, status FROM pbi_refreshes WHERE dataset_id=? AND start_ts >= ?", (did, now - 2 * 86400))
                s = insights.sla_state(m, hist, st.median_minutes(did), now)
                if s and s["state"] in ("miss", "late", "risk"):
                    miss.append(f"{mon[did]['dataset_name']} ({s['deadline']})")
        parts = []
        if failed:
            parts.append(f"{len(failed)} dataset con refresh fallito ({', '.join(failed[:4])})")
        if miss:
            parts.append(f"scadenze non rispettate o a rischio: {', '.join(miss[:4])}")
        line = ("Power BI: " + "; ".join(parts) + ".") if parts else (f"Power BI: {ok} refresh riusciti, nessun fallimento." if ok else "")
        return {"ok": ok, "failed": len(failed), "sla_issues": miss, "line": line}
    except Exception:  # noqa: BLE001  (il riepilogo non deve mai rompersi per la parte Power BI)
        return None


def brief(db: Storage, cfg, hours: int) -> dict:
    now = time.time()
    since = now - hours * 3600
    jr = db.query("SELECT job, dur_s, status FROM job_runs WHERE run_start >= ?", (since,))
    base = {r["job"]: r for r in db.query("SELECT job, median_s FROM job_baselines")}
    late = [r for r in jr if r["status"] == 1 and base.get(r["job"]) and base[r["job"]]["median_s"] and r["dur_s"] > 1.5 * base[r["job"]]["median_s"]]
    failed = [r["job"] for r in jr if r["status"] == 0]
    blocks = db.query("SELECT id, first_seen, max_blocked, max_wait_ms, head_program, root_cause FROM blocking_events WHERE first_seen >= ? ORDER BY max_wait_ms DESC", (since,))
    dl = db.query("SELECT COUNT(*) c FROM deadlocks WHERE seen_ts >= ?", (since,))[0]["c"]
    inc = db.query("SELECT id, title, severity, status FROM incidents WHERE last_ts >= ? ORDER BY last_ts DESC", (since,))
    an = db.query("SELECT COUNT(*) c FROM anomalies WHERE ts >= ?", (since,))[0]["c"]
    ev = _slo.evaluate(db, now)
    bullets = []
    if blocks:
        b = blocks[0]
        bullets.append(f"{len(blocks)} {'blocco' if len(blocks) == 1 else 'blocchi'}, il più lungo di {b['max_wait_ms'] / 60000:.1f} min con {b['max_blocked']} sessioni coinvolte" + (f" (causa: {b['root_cause']})" if b.get("root_cause") else "") + ".")
    else:
        bullets.append("Nessun blocco.")
    if late:
        names = sorted({r["job"] for r in late})
        bullets.append(f"{len(names)} job più lenti del solito: {', '.join(names[:4])}.")
    if failed:
        bullets.append(f"{len(failed)} {'esecuzione fallita' if len(failed) == 1 else 'esecuzioni fallite'}: {', '.join(sorted(set(failed))[:4])}.")
    if dl:
        bullets.append(f"{dl} deadlock.")
    miss = [i for i in ev["items"] if i["state"] == "miss"]
    for i in miss[:3]:
        bullets.append(f"Obiettivo non rispettato: {i['name']} ({i['note']}).")
    pbi = _pbi_brief(db, since, now)
    if not (blocks or late or failed or dl or miss):
        bullets = ["Notte regolare: nessun blocco, nessun job lento o fallito, obiettivi rispettati."]
    if pbi and pbi["line"]:
        bullets.append(pbi["line"])
    return {"hours": hours, "since": since, "now": now,
            "kpi": {"jobs": len(jr), "failed": len(failed), "late": len(late), "blocks": len(blocks), "deadlocks": dl, "anomalies": an, "incidents": len(inc)},
            "incidents": inc[:8], "bullets": bullets, "slo": ev["items"], "pbi": pbi}


def register(app: FastAPI, db: Storage, cfg, collector, analyzer) -> None:
    @app.get("/api/v7/timeline")
    def v7_timeline(t0: float, t1: float):
        if t1 - t0 > 8 * 86400 or t1 <= t0:
            raise HTTPException(400, "intervallo non valido")
        return timeline(db, t0, t1)

    @app.get("/api/v7/heatmap")
    def v7_heatmap(days: int = Query(28, ge=1, le=90)):
        return heatmap(db, days)

    @app.get("/api/v7/calendar")
    def v7_calendar(days: int = Query(28, ge=7, le=90)):
        return calendar(db, cfg, days)

    @app.get("/api/v7/compare")
    def v7_compare(a0: float, a1: float, b0: float, b1: float):
        return compare(db, a0, a1, b0, b1)

    @app.get("/api/v7/changes")
    def v7_changes(days: int = Query(21, ge=1, le=120)):
        return changes(db, days)

    @app.post("/api/v7/changes")
    async def v7_change_add(request: Request):
        b = await request.json()
        text = str(b.get("text") or "").strip()[:200]
        kind = str(b.get("kind") or "manual")
        if not text or kind not in CHANGE_KINDS:
            raise HTTPException(400, "testo o tipo non validi")
        ts = float(b.get("ts") or time.time())
        aid = db.execute("INSERT INTO annotations(ts,text,kind,author) VALUES(?,?,?,?)", (ts, text, kind, "dashboard"))
        db.audit("dashboard", "change_registered", None, {"id": aid, "kind": kind, "text": text})
        return {"ok": True, "id": aid}

    @app.get("/api/v7/costs")
    def v7_costs(days: int = Query(7, ge=1, le=60), by: str = "program"):
        return costs(db, days, by if by in ("user", "program", "db") else "program")

    @app.get("/api/v7/cases")
    def v7_cases(days: int = Query(30, ge=1, le=365)):
        return cases(db, days)

    @app.post("/api/v7/cases/{iid}")
    async def v7_case_update(iid: int, request: Request):
        b = await request.json()
        if not db.query("SELECT 1 FROM incidents WHERE id=?", (iid,)):
            raise HTTPException(404, "caso non trovato")
        sets, vals = [], []
        if "triage" in b:
            if b["triage"] not in TRIAGE:
                raise HTTPException(400, "stato non valido")
            sets.append("triage=?"); vals.append(b["triage"])
        for k in ("assignee", "triage_note", "ticket"):
            if k in b:
                sets.append(f"{k}=?"); vals.append(str(b[k] or "")[:300])
        if sets:
            db.execute(f"UPDATE incidents SET {', '.join(sets)} WHERE id=?", (*vals, iid))
            db.audit("dashboard", "case_triage", None, {"incident": iid, **{k: b[k] for k in b if k in ("triage", "assignee", "ticket")}})
        return {"ok": True}

    @app.get("/api/v7/brief")
    def v7_brief(hours: int = Query(14, ge=1, le=336)):
        return brief(db, cfg, hours)

    @app.post("/api/v7/brief/send")
    def v7_brief_send(hours: int = Query(14, ge=1, le=336)):
        b = brief(db, cfg, hours)
        text = "\n".join("• " + x for x in b["bullets"])
        collector.notifier.send(f"Riepilogo di stanotte · {cfg.server}", text, "info", min_webhook="info", min_email="info", slack=True)
        db.audit("dashboard", "brief_sent", None, {"hours": hours})
        return {"ok": True, "channels": collector.notifier.channels()}

    @app.get("/api/v7/slo")
    def v7_slo_get():
        return _slo.evaluate(db)

    @app.post("/api/v7/slo")
    async def v7_slo_set(request: Request):
        b = await request.json()
        items = _slo.save(db, b.get("items") or [])
        db.audit("dashboard", "slo_saved", None, {"n": len(items)})
        return _slo.evaluate(db)

    @app.get("/api/v7/views")
    def v7_views():
        return db.get_kv("saved_views") or []

    @app.post("/api/v7/views")
    async def v7_views_save(request: Request):
        b = await request.json()
        cur = [v for v in (db.get_kv("saved_views") or []) if v.get("name") != b.get("name")]
        if b.get("delete"):
            db.set_kv("saved_views", cur)
            return cur
        name = str(b.get("name") or "").strip()[:60]
        if not name:
            raise HTTPException(400, "nome mancante")
        cur.append({"name": name, "hash": str(b.get("hash") or "")[:400], "tab": str(b.get("tab") or "")[:20], "note": str(b.get("note") or "")[:200], "ts": time.time()})
        db.set_kv("saved_views", cur[-40:])
        return cur[-40:]

    @app.post("/api/v7/ask")
    async def v7_ask(request: Request):
        """Free question from the side panel. Starts Claude only because the user pressed Send."""
        b = await request.json()
        q = str(b.get("question") or "").strip()[:1200]
        if not q:
            raise HTTPException(400, "domanda mancante")
        ctx = str(b.get("context") or "")[:2500]
        view = str(b.get("view") or "")[:60]
        aid = str(int(time.time() * 1000))
        reason = (f"L'utente sta guardando la schermata «{view}» della dashboard di monitoraggio. Contesto visibile:\n{ctx}\n\n"
                  f"Domanda dell'utente: {q}\nRispondi in modo concreto usando gli strumenti di sola lettura quando servono.")
        res = analyzer.enqueue("ask", aid, reason=reason, source="panel")
        if not res["ok"]:
            raise HTTPException(503, res["error"])
        db.audit("dashboard", "claude_panel_ask", None, {"view": view, "question": q[:200]})
        return {"ok": True, "id": aid}

    @app.get("/api/v7/ask/{aid}")
    def v7_ask_get(aid: str):
        job = analyzer.jobs.get(f"ask:{aid}")
        if not job:
            raise HTTPException(404, "richiesta sconosciuta")
        return {"status": job["status"], "error": job.get("error"), "result": db.get_kv(f"ask:{aid}") if job["status"] == "done" else None}

    @app.get("/api/v7/audit/claude")
    def v7_audit_claude(limit: int = Query(80, ge=1, le=300)):
        rows = db.query("SELECT ts, actor, action, session_id, detail FROM audit WHERE actor LIKE 'claude%' OR action LIKE '%analysis%' OR action LIKE 'claude%' OR action LIKE '%ask%' "
                        "ORDER BY ts DESC LIMIT ?", (limit,))
        return {"rows": rows, "backend": analyzer.status()}
