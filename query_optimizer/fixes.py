"""v9.5 «Verifica delle correzioni»: l'utente segna cosa ha cambiato (indice, procedura, orario…) e su quale job o procedura si deve
vedere l'effetto. QOA confronta i tempi prima e dopo e, passati i giorni scelti, dice se è migliorato.

Job: durata delle esecuzioni riuscite (storico msdb copiato da QOA). Procedura: tempo medio per esecuzione da
sys.dm_exec_procedure_stats, letto ogni mezz'ora (tabella procstats, dalla 9.5)."""
from __future__ import annotations

import json
import statistics
import time

from .offline import dur
from .storage import Storage

BEFORE_DAYS = 14
DAYS = (3, 7, 14, 30)
MIN_RUNS = 3
BAND = 0.10              # sotto il 10% è «invariato»: la durata di un job oscilla da sola


def fmt_ms(ms: float) -> str:
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.1f} s".replace(".", ",") if ms < 90_000 else dur(ms / 1000)


def _job(db: Storage, job: str, a: float, b: float) -> dict:
    rows = db.query("SELECT dur_s, status FROM job_runs WHERE job=? AND run_start >= ? AND run_start < ? AND run_start IS NOT NULL", (job, a, b))
    ok = [r["dur_s"] for r in rows if r["status"] == 1 and r["dur_s"] is not None]
    return {"n": len(ok), "failed": sum(1 for r in rows if r["status"] == 0), "ms": statistics.median(ok) * 1000 if ok else None}


def _proc(db: Storage, target: str, a: float, b: float) -> dict:
    name, obj = target.rsplit(".", 1) if "." in target else ("", target)
    rows = db.query("SELECT execs, elapsed FROM procstats WHERE db=? AND obj=? AND ts >= ? AND ts < ? ORDER BY ts", (name, obj, a, b))
    ex = el = 0
    for p, r in zip(rows, rows[1:]):
        if r["execs"] < p["execs"] or r["elapsed"] < p["elapsed"]:      # piano ricreato: i contatori sono ripartiti da zero
            ex, el = ex + r["execs"], el + r["elapsed"]
        else:
            ex, el = ex + r["execs"] - p["execs"], el + r["elapsed"] - p["elapsed"]
    return {"n": ex, "failed": 0, "ms": el / ex / 1000 if ex else None}


def measure(db: Storage, a: dict, now: float | None = None) -> dict:
    """a: riga di annotations con target_kind, target, check_days."""
    now = now or time.time()
    f = _job if a["target_kind"] == "job" else _proc
    ts, end = a["ts"], a["ts"] + a["check_days"] * 86400
    before, after = f(db, a["target"], ts - BEFORE_DAYS * 86400, ts), f(db, a["target"], ts, min(now, end))
    unit = "esecuzioni" if a["target_kind"] == "job" else "chiamate"
    out = {"before": before, "after": after, "done": now >= end, "until": end, "change": None, "saved_min_week": None, "ts": now}
    if before["n"] < MIN_RUNS or not before["ms"]:
        out.update(verdict="senza confronto", text=f"Prima della modifica ci sono solo {before['n']} {unit} registrate: non ho un «prima» con cui confrontare.")
        return out
    if after["n"] < MIN_RUNS or not after["ms"]:
        out.update(verdict="dati insufficienti" if out["done"] else "in corso",
                   text=f"Dopo la modifica ci sono {after['n']} {unit}: ne servono almeno {MIN_RUNS}." + ("" if out["done"] else " Continuo a misurare."))
        return out
    ch = after["ms"] / before["ms"] - 1
    worse_fail = after["failed"] / (after["n"] + after["failed"]) > before["failed"] / (before["n"] + before["failed"]) + 0.2
    v = "peggiorato" if ch >= BAND or worse_fail else "migliorato" if ch <= -BAND else "invariato"
    days = max((min(now, end) - ts) / 86400, 0.5)
    saved = (before["ms"] - after["ms"]) * after["n"] / days * 7 / 60_000
    out.update(verdict=v, change=round(ch, 3), saved_min_week=round(saved, 1),
               text=f"Da {fmt_ms(before['ms'])} a {fmt_ms(after['ms'])} ({ch * 100:+.0f}%), {before['n']} {unit} prima e {after['n']} dopo."
                    + (f" Dopo la modifica fallisce più spesso ({after['failed']} volte)." if worse_fail else "")
                    + (f" Circa {dur(saved * 60)} risparmiati a settimana." if v == "migliorato" and saved >= 1 else "")
                    + ("" if out["done"] else " Risultato provvisorio."))
    return out


def register(db: Storage, text: str, kind: str, target_kind: str, target: str, days: int = 7, ts: float | None = None, author: str = "dashboard") -> int:
    text, target = (text or "").strip()[:200], (target or "").strip()[:260]
    if not text:
        raise ValueError("Scrivi cosa hai cambiato.")
    if target_kind not in ("job", "proc") or not target:
        raise ValueError("Scegli il job o la procedura su cui vedere l'effetto.")
    now = time.time()
    ts = float(ts or now)
    if ts > now + 60:
        raise ValueError("La data della modifica è nel futuro.")
    known = db.query("SELECT 1 FROM job_runs WHERE job=? LIMIT 1", (target,)) if target_kind == "job" else \
        db.query("SELECT 1 FROM procstats WHERE db=? AND obj=? LIMIT 1", tuple(target.rsplit(".", 1))) if "." in target else []
    if not known:
        raise ValueError(f"Non conosco «{target}»: sceglilo dall'elenco (le procedure vanno scritte come Database.Procedura).")
    days = int(days) if int(days) in DAYS else 7
    aid = db.execute("INSERT INTO annotations(ts,text,kind,author,target_kind,target,check_days) VALUES(?,?,?,?,?,?,?)",
                     (ts, text, kind, author, target_kind, target, days))
    db.audit(author, "fix_registered", None, {"id": aid, "kind": kind, "text": text, "target": target, "days": days})
    return aid


def with_result(db: Storage, a: dict, now: float | None = None) -> dict:
    """Aggiunge ad a il risultato: quello finale salvato, oppure la misura di adesso."""
    r = json.loads(a["result"]) if a.get("result") else measure(db, a, now)
    return {**a, "result": r}


def listing(db: Storage, days: int = 60, now: float | None = None) -> list[dict]:
    now = now or time.time()
    return [with_result(db, a, now) for a in
            db.query("SELECT * FROM annotations WHERE target IS NOT NULL AND ts >= ? ORDER BY ts DESC", (now - days * 86400,))]


def finish_due(db: Storage, now: float | None = None) -> list[dict]:
    """Chiude le verifiche arrivate alla fine: salva il risultato definitivo. Restituisce quelle appena chiuse."""
    now = now or time.time()
    out = []
    for a in db.query("SELECT * FROM annotations WHERE target IS NOT NULL AND result IS NULL AND ts + check_days*86400 <= ?", (now,)):
        r = measure(db, a, now)
        db.execute("UPDATE annotations SET result=?, result_seen=0 WHERE id=?", (json.dumps(r), a["id"]))
        out.append({**a, "result": r})
    return out


def ready(db: Storage) -> list[dict]:
    """Verifiche concluse che l'utente non ha ancora visto (per la pagina iniziale)."""
    return [{**a, "result": json.loads(a["result"])} for a in
            db.query("SELECT * FROM annotations WHERE result IS NOT NULL AND result_seen=0 ORDER BY ts DESC LIMIT 5")]


def push_payload(a: dict, server: str) -> dict:
    return {"title": f"{server}: verifica conclusa, {a['result']['verdict']}", "body": f"{a['text']} ({a['target']}). {a['result']['text']}"[:240],
            "tag": f"qoa-fix-{a['id']}", "kind": "fix_result", "severity": "info", "url": "/sql#deploy", "murl": "/m/"}


def targets(db: Storage) -> dict:
    jobs = [r["job"] for r in db.query("SELECT job, MAX(run_start) m FROM job_runs GROUP BY job ORDER BY job")]
    procs = [f"{r['db']}.{r['obj']}" for r in db.query("SELECT DISTINCT db, obj FROM procstats ORDER BY db, obj")]
    return {"jobs": jobs, "procs": procs}
