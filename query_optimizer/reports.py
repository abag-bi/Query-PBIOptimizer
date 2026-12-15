"""Markdown reports (incident / period) for sharing with colleagues. Plain text, no AI involved."""
from __future__ import annotations

import csv
import io
import json
import time
from datetime import datetime

from . import analytics
from .blocking import flatten
from .storage import Storage


def _t(ts) -> str:
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M:%S") if ts else "-"


def _dur(s: float) -> str:
    s = s or 0
    return f"{s:.0f}s" if s < 60 else f"{s / 60:.1f} min" if s < 3600 else f"{s / 3600:.1f} h"


def incident_md(db: Storage, event_id: int, server: str = "") -> str | None:
    rows = db.query("SELECT * FROM blocking_events WHERE id=?", (event_id,))
    if not rows:
        return None
    e = rows[0]
    worst = json.loads(e["worst_chain"] or "{}")
    end = e["resolved_at"] or e["last_seen"]
    out = [f"# Incidente di blocco #{e['id']} {('- ' + server) if server else ''}", "",
           f"- **Inizio**: {_t(e['first_seen'])}", f"- **Fine**: {_t(e['resolved_at']) if e['resolved_at'] else 'ancora in corso'}",
           f"- **Durata**: {_dur(end - e['first_seen'])}",
           f"- **Sessione in testa**: {e['head_session']} ({e['head_login'] or '?'}, {e['head_program'] or '?'})",
           f"- **Sessioni bloccate (max)**: {e['max_blocked']}  ·  **attesa massima**: {_dur((e['max_wait_ms'] or 0) / 1000)}", ""]
    if worst:
        out += ["## Catena peggiore", "", "| livello | sid | utente | programma/job | stato | attesa | statement |", "|---|---|---|---|---|---|---|"]
        for n in flatten(worst.get("head", worst)):
            out.append(f"| {n['level']} | {n['session_id']} | {n.get('login_name') or ''} | {n.get('job_name') or n.get('program_name') or ''} | "
                       f"{n.get('status') or ''} | {_dur((n.get('wait_time_ms') or 0) / 1000)} | "
                       f"`{(n.get('stmt') or '')[:120].replace('|', '/').replace(chr(10), ' ')}` |")
        out.append("")
    if e.get("analysis"):
        out += ["## Analisi di Claude", "", e["analysis"], ""]
        if e.get("root_cause"):
            out += [f"**Causa**: {e['root_cause']}", ""]
        if e.get("resolution"):
            out += [f"**Risoluzione**: {e['resolution']}", ""]
    sim = db.query("SELECT id, first_seen, max_blocked, root_cause FROM blocking_events WHERE id<>? AND (signature=? OR head_program=?) "
                   "ORDER BY first_seen DESC LIMIT 10", (event_id, e["signature"], e["head_program"]))
    if sim:
        out += ["## Episodi simili", ""] + [f"- #{x['id']} {_t(x['first_seen'])} - {x['max_blocked']} bloccate" + (f" - {x['root_cause']}" if x['root_cause'] else "") for x in sim] + [""]
    return "\n".join(out)


def period_md(db: Storage, hours: int = 24, server: str = "") -> str:
    minutes = hours * 60
    t0 = time.time() - hours * 3600
    m = db.query("SELECT AVG(cpu_sql) AS a, MAX(cpu_sql) AS mx, MAX(blocked_processes) AS b, MIN(ple) AS ple FROM metrics WHERE ts>=?", (t0,))[0]
    out = [f"# Report ultime {hours} ore {('- ' + server) if server else ''}", "", f"Generato il {_t(time.time())}", "",
           "## Sintesi", "", f"- CPU SQL: media {m['a'] or 0:.0f}%, massimo {m['mx'] or 0:.0f}%",
           f"- Sessioni bloccate: massimo {m['b'] or 0}", f"- PLE minimo: {m['ple'] if m['ple'] is not None else '-'} s", ""]
    ev = db.query("SELECT * FROM blocking_events WHERE COALESCE(resolved_at,last_seen)>=? ORDER BY first_seen", (t0,))
    out += ["## Blocchi", ""]
    out += ([f"- #{e['id']} {_t(e['first_seen'])} · sessione {e['head_session']} ({e['head_program'] or e['head_login'] or '?'}) · "
             f"{_dur((e['resolved_at'] or e['last_seen']) - e['first_seen'])} · {e['max_blocked']} bloccate" for e in ev] or ["Nessun blocco."]) + [""]
    an = db.query("SELECT kind, severity, COUNT(*) AS n FROM anomalies WHERE ts>=? GROUP BY kind, severity ORDER BY n DESC", (t0,))
    out += ["## Anomalie per tipo", ""] + ([f"- {a['kind']} ({a['severity']}): {a['n']}" for a in an] or ["Nessuna."]) + [""]
    crit = db.query("SELECT ts, kind, message FROM anomalies WHERE ts>=? AND severity='critical' ORDER BY ts DESC LIMIT 15", (t0,))
    if crit:
        out += ["## Anomalie gravi", ""] + [f"- {_t(c['ts'])} [{c['kind']}] {c['message']}" for c in crit] + [""]
    incs = db.query("SELECT * FROM incidents WHERE last_ts>=? ORDER BY first_ts", (t0,))
    if incs:
        out += ["## Incidenti", ""]
        for i in incs[:15]:
            line = f"- #{i['id']} {_t(i['first_ts'])} · **{i['title']}** ({i['severity']}, {i['n_events']} eventi)"
            if i["root_cause"]:
                line += f"\n  - {i['root_cause']}"
            if i["outcome"]:
                line += f"\n  - Esito: {i['outcome']}. Causa: {i['cause_note'] or 'n/d'}. Azione: {i['action_note'] or 'n/d'}"
            out.append(line)
        out.append("")
    acts = db.query("SELECT ts, actor, action, detail FROM audit WHERE ts>=? AND (action LIKE '%_executed') ORDER BY ts", (t0,))
    if acts:
        out += ["## Azioni eseguite (con conferma)", ""] + [f"- {_t(a['ts'])} {a['actor']}: {a['action'].replace('_executed', '')}" for a in acts[:20]] + [""]
    fails = db.query("SELECT job, run_start FROM job_failures ORDER BY run_start DESC LIMIT 10")
    if fails:
        out += ["## Job falliti (recenti)", ""] + [f"- {f['job']} - {f['run_start']}" for f in fails] + [""]
    if hours >= 24:
        from . import job_analysis
        try:
            out += job_section(db, max(7, min(30, hours // 24)))
        except Exception:  # noqa: BLE001
            pass
    users = analytics.by_user(db, minutes)[:8]
    if users:
        out += ["## Consumo per utente (CPU)", "", "| utente | CPU s | letture | sessioni |", "|---|---|---|---|"]
        out += [f"| {u['who']} | {(u['cpu_ms'] or 0) / 1000:.0f} | {u['reads'] or 0:,} | {u['sessions']} |" for u in users] + [""]
    tq = analytics.window_top_queries(db, min(minutes, 1440), "cpu", 5)
    if tq:
        out += ["## Query più costose (CPU)", ""] + [f"- {q['db']}.{q['obj'] or ''} - {q['cpu_ms'] / 1000:.0f}s CPU, {q['executions']} esecuzioni" for q in tq] + [""]
    return "\n".join(out)


def job_section(db: Storage, days: int) -> list[str]:
    """Jobs part of the daily/weekly report: slowest by total time, worsening ones, failures, top proposals."""
    from . import job_analysis as ja
    rk = ja.ranking(db, days)
    jobs = [j for j in rk["jobs"] if j.get("runs")]
    if not jobs:
        return []
    out = [f"## Job (ultimi {days} giorni)", "", "| job | esecuzioni | tempo totale | mediana | p95 | ultimi 7 gg | fallimenti |", "|---|---|---|---|---|---|---|"]
    for j in jobs[:8]:
        tr = j.get("trend_pct")
        out.append(f"| {j['job']} | {j['runs']} | {ja.fmt_s(j['total_s'])} | {ja.fmt_s(j['median_s'])} | {ja.fmt_s(j['p95_s'])} | "
                   f"{'-' if tr is None else f'{tr:+.0%}'} | {j['failed']} |")
    out.append("")
    worse = [j for j in jobs if (j.get("trend_pct") or 0) >= 0.25]
    if worse:
        out += ["**Job che peggiorano**: " + ", ".join(f"{j['job']} ({j['trend_pct']:+.0%})" for j in worse[:6]), ""]
    recs = ja.recommendations(db, days)["items"][:6]
    if recs:
        out += ["### Cosa si può migliorare", ""] + [
            f"- **{r['job']}** - {r['title']}" + (f" (risparmio atteso ≈ {r['saving_min_week']:.0f} min/settimana)" if (r.get('saving_min_week') or 0) >= 1 else "") +
            f"\n  - {r['action']}" for r in recs] + [""]
    return out


def requests_csv(db: Storage, minutes: int) -> str:
    rows = db.query("SELECT ts, session_id, login_name, host_name, program_name, job_name, db, status, command, elapsed_ms, cpu_time, "
                    "logical_reads, writes, blocking_session_id, wait_type, wait_time, obj, stmt FROM requests WHERE ts >= ? ORDER BY ts",
                    (time.time() - minutes * 60,))
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["time", "session_id", "login", "host", "program", "job", "db", "status", "command", "elapsed_ms", "cpu_ms",
                "logical_reads", "writes", "blocked_by", "wait_type", "wait_ms", "object", "statement"])
    for r in rows:
        w.writerow([datetime.fromtimestamp(r["ts"]).isoformat(sep=" ", timespec="seconds"), r["session_id"], r["login_name"], r["host_name"],
                    r["program_name"], r["job_name"], r["db"], r["status"], r["command"], r["elapsed_ms"], r["cpu_time"], r["logical_reads"],
                    r["writes"], r["blocking_session_id"], r["wait_type"], r["wait_time"], r["obj"], (r["stmt"] or "").replace("\n", " ")])
    return buf.getvalue()
