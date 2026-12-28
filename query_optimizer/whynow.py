"""v9.9: «Perché il server è lento adesso?»  Solo regole, solo dati già raccolti dal monitor.

`explain()` legge l'ultima istantanea (kv «live»), le richieste degli ultimi 5 minuti, le attese e le baseline, e dice
in poche righe chi pesa sul server. Niente Claude e niente interrogazioni a SQL Server.

La CPU per sessione è calcolata dai campioni (aumento di cpu_time tra un campione e l'altro): è quindi la quota tra le
sessioni viste, non di tutto il server. Le query più brevi dell'intervallo di lettura non si vedono.

Le parole delle attese sono un piccolo dizionario qui (copia di qoaFmt in rtpanes.js): la stessa frase serve alla
dashboard, all'app telefono (che non ha rtpanes.js) e al server MCP."""
from __future__ import annotations

import re
import time

from . import baselines, forecast
from .storage import Storage

WINDOW_S = 300
BLOCK_MIN_MS = 5000          # attese più brevi capitano di continuo: non sono «il server è bloccato»
CPU_ALWAYS = 90              # sopra questa è carico anche se per quella fascia è «normale»
CPU_NO_BASELINE = 80         # senza il solito con cui confrontarsi
SEEN_CORES_MIN = 2.0         # sessioni viste che usano meno di 2 processori non spiegano una CPU alta
SHARE_MIN_MS = 1000          # sotto un secondo di CPU in tutto le percentuali non dicono niente
GIORNI = ["il lunedì", "il martedì", "il mercoledì", "il giovedì", "il venerdì", "il sabato", "la domenica"]
WAITS = [(r"^LCK_", "aspettano che un'altra sessione liberi una tabella o delle righe"), (r"^PAGEIOLATCH", "aspettano la lettura dei dati dal disco"),
         (r"^(CXPACKET|CXCONSUMER|CXSYNC)", "i thread paralleli si aspettano tra loro: normale nelle query grandi"),
         (r"^ASYNC_NETWORK_IO", "aspettano che il programma client legga i risultati"), (r"^(WRITELOG|LOGBUFFER)", "aspettano la scrittura del log delle transazioni"),
         (r"^RESOURCE_SEMAPHORE", "aspettano memoria per partire"), (r"^SOS_SCHEDULER_YIELD", "aspettano il turno sulla CPU"),
         (r"^PAGELATCH", "aspettano una pagina in memoria usata da altri"), (r"^(OLEDB|PREEMPTIVE)", "aspettano un server collegato o il sistema operativo"),
         (r"^WAITFOR", "sono ferme per scelta (WAITFOR)"), (r"^THREADPOOL", "aspettano un thread libero")]


def wait_text(code: str) -> str:
    return next((t for p, t in WAITS if re.search(p, code or "")), "")


def _dur(s: float) -> str:
    s = max(0, int(s))
    return f"{s} s" if s < 90 else f"{s // 60} min" if s < 5400 else f"{s // 3600} h {s % 3600 // 60:02d} min"


def _hhmm(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def cpu_by_session(rows: list[dict], t0: float) -> list[dict]:
    """Per ogni sessione vista dopo t0: CPU usata (ms) nel periodo e gli ultimi dati. `rows` in ordine di ts.
    Un numero di sessione può essere riusato (altro utente o programma = altro attore) e una sessione può avviare
    una nuova richiesta, con cpu_time che riparte da zero."""
    seen: dict[tuple, dict] = {}
    for r in rows:
        key = (r["session_id"], r.get("login_name"), r.get("job_name") or r.get("program_name"))
        cpu, start = r.get("cpu_time") or 0, r["ts"] - (r.get("elapsed_ms") or 0) / 1000
        a = seen.get(key)
        if a is None:
            a = seen[key] = {"cpu_ms": 0}
            if start >= t0:                  # richiesta nata nel periodo: tutta la sua CPU è di adesso
                a["cpu_ms"] = cpu
        else:
            last = a["row"]
            new_request = cpu < a["cpu"] or start - a["start"] > 10
            if not new_request:
                a["cpu_ms"] += cpu - a["cpu"]
            elif start >= last["ts"] - 10:
                a["cpu_ms"] += cpu
        a.update(row=r, cpu=cpu, start=start)
    return list(seen.values())


def _actors(rows: list[dict], t0: float, live_sids: set[int]) -> list[dict]:
    """Un attore = un job (anche con più sessioni) oppure una sessione."""
    out: dict[object, dict] = {}
    for s in cpu_by_session(rows, t0):
        r = s["row"]
        key = r.get("job_name") or r["session_id"]
        a = out.get(key)
        if a is None:
            a = out[key] = {"cpu_ms": 0, "best": -1}
        a["cpu_ms"] += s["cpu_ms"]
        running = r["session_id"] in live_sids
        rank = (running, s["cpu_ms"])
        if a["best"] == -1 or rank > a["best"]:
            a.update(best=rank, row=r, running=running)
    return list(out.values())


def _who(row: dict) -> str:
    return row.get("job_name") or row.get("obj") or row.get("program_name") or row.get("login_name") or f"sessione {row.get('session_id')}"


def _culprit(a: dict, total: float, jobs: dict, role: str) -> dict:
    r = a["row"]
    name = r.get("job_name")
    j = jobs.get(name) if name else None
    out = {"role": role, "kind": "job" if name else "sessione", "session_id": r.get("session_id"), "label": _who(r), "job": name,
           "program": r.get("program_name"), "login": r.get("login_name"), "db": r.get("db"), "obj": r.get("obj"),
           "cpu_share": round(100 * a["cpu_ms"] / total) if total >= SHARE_MIN_MS and a.get("cpu_ms") else None, "reads": r.get("logical_reads"),
           "elapsed_s": (r.get("elapsed_ms") or 0) / 1000, "running": a["running"], "usual_s": None, "longer": False, "eta": None}
    if j:       # per i job conta la durata dell'intera esecuzione, non della singola istruzione
        out["elapsed_s"] = j["elapsed_s"]
        out["usual_s"] = j.get("median_s")
        out["longer"] = bool(j.get("median_s") and (j["elapsed_s"] > max(j.get("p90_s") or 0, 1.3 * j["median_s"])))
        if j.get("reliability") in ("alta", "media"):
            out["eta"] = j.get("eta")
    return out


def _dominant_wait(db: Storage, cfg, t0: float, now: float, seconds: float) -> dict | None:
    """Il tipo di attesa che pesa di più: `tasks` = quante attività in media stanno ferme per quel motivo."""
    benign = set(cfg.benign_waits)
    for w in db.query("SELECT wait_type, SUM(delta_ms) ms FROM waits WHERE ts BETWEEN ? AND ? GROUP BY wait_type ORDER BY ms DESC LIMIT 40", (t0, now)):
        if w["wait_type"] in benign or w["wait_type"].startswith(("CX", "SLEEP")) or not w["ms"]:
            continue
        return {"wait": w["wait_type"], "text": wait_text(w["wait_type"]), "tasks": w["ms"] / 1000 / seconds}
    return None


def explain(db: Storage, cfg, now: float | None = None) -> dict:
    now = now or time.time()
    live = db.get_kv("live") or {}
    out = {"state": "calmo", "headline": "Il server è tranquillo.", "facts": [], "top": [], "next": None, "ts": live.get("ts")}
    age = now - live["ts"] if live.get("ts") else None
    if age is None or age > max(30, 6 * cfg.poll_interval_sec):
        out.update(state="dati_vecchi", headline="Non ci sono ancora dati dal server." if age is None else
                   f"I dati sono fermi da {_dur(age)}: non posso dire cosa succede adesso.")
        return out
    m = live.get("metrics") or {}
    requests = live.get("requests") or []
    blocked = [r for r in requests if (r.get("blocking_session_id") or 0) > 0 and (r.get("wait_time") or 0) >= BLOCK_MIN_MS]
    chains = [c for c in (live.get("chains") or []) if (c.get("max_wait_ms") or 0) >= BLOCK_MIN_MS]

    cpu, usual = m.get("cpu_sql"), None
    bl = baselines.load_metric_baselines(db)
    if cpu is not None and (bl.get("span_days") or 0) >= baselines.MIN_DAYS:
        usual = baselines.expected(bl, "cpu_sql", now)
    cpu_high = cpu is not None and (cpu >= CPU_ALWAYS or (cpu >= cfg.cpu_floor_pct and cpu > baselines.threshold(usual, cfg.baseline_sigma)
                                                          if usual else cpu >= CPU_NO_BASELINE))
    grants = m.get("grants_pending") or 0
    if not (blocked and chains) and not cpu_high and not grants:
        return out

    t0 = now - WINDOW_S
    rows = db.query("SELECT ts, session_id, cpu_time, elapsed_ms, logical_reads, login_name, program_name, job_name, db, obj "
                    "FROM requests WHERE ts BETWEEN ? AND ? ORDER BY ts", (t0, now))
    seconds = max(cfg.poll_interval_sec, now - rows[0]["ts"]) if rows else WINDOW_S
    actors = _actors(rows, t0, {r.get("session_id") for r in requests})
    total = sum(a["cpu_ms"] for a in actors)
    try:
        jobs = {j["job"]: j for j in forecast.forecast(db, cfg, now)["jobs"]}
    except Exception:  # noqa: BLE001 - senza previsione si spiega lo stesso
        jobs = {}
    wait = _dominant_wait(db, cfg, t0, now, seconds)
    unexplained = cpu_high and total / 1000 / seconds < SEEN_CORES_MIN

    # ---- i fatti
    facts = []
    if cpu is not None and (cpu_high or usual):
        text = f"CPU di SQL Server al {cpu:.0f}%."
        if usual:
            lt = time.localtime(now)
            when = GIORNI[lt.tm_wday] if usual["source"] == "giorno e ora" else "nei giorni festivi" if lt.tm_wday >= 5 else "nei giorni feriali"
            text += f" Di solito {when} alle {lt.tm_hour} è intorno al {usual['median']:.0f}%."
        facts.append({"kind": "cpu", "text": text})
    head = None
    if blocked and chains:
        ch = max(chains, key=lambda c: c.get("max_wait_ms") or 0)
        head = ch["head"]
        n = ch.get("blocked_count") or len(blocked)
        facts.insert(0, {"kind": "blocco", "text": f"{_who(head)} (sessione {head['session_id']}) tiene ferm"
                         f"{'a una sessione' if n == 1 else f'e {n} sessioni'} da {_dur((ch.get('max_wait_ms') or 0) / 1000)}."})
    if grants:
        facts.append({"kind": "memoria", "text": f"{int(grants)} query aspettano memoria per partire." if grants > 1 else "Una query aspetta memoria per partire."})
    elif m.get("ple") is not None and m["ple"] < cfg.ple_critical:
        facts.append({"kind": "memoria", "text": f"La memoria è sotto pressione: i dati restano in cache solo {int(m['ple'])} secondi."})
    if wait and wait["text"] and wait["tasks"] >= 0.5 and not (head and wait["wait"].startswith("LCK_")):
        facts.append({"kind": "attesa", "wait": wait["wait"], "text": f"Attesa più frequente: {wait['text']}."})
    if unexplained:
        facts.append({"kind": "cpu_non_spiegata", "text": "Le sessioni viste spiegano poco di questa CPU: molte query brevi, vedi «Piani e indici»."})

    # ---- i colpevoli: prima chi blocca, poi chi ha usato più CPU
    top = []
    if head:
        a = next((x for x in actors if x["row"]["session_id"] == head["session_id"]), None)
        if a is None:       # la testa è ferma con una transazione aperta: non ha una richiesta in corso
            a = {"cpu_ms": 0, "running": False, "row": {**head, "elapsed_ms": head.get("elapsed_ms")}}
        top.append(_culprit(a, total, jobs, "blocca"))
    victims = {r["session_id"] for r in blocked}       # chi è fermo in coda non è un colpevole
    for a in sorted(actors, key=lambda x: x["cpu_ms"], reverse=True):
        if len(top) >= 3 or total < SHARE_MIN_MS or a["cpu_ms"] <= 0 or a["cpu_ms"] < 0.05 * total:
            break
        if a["row"]["session_id"] in victims:
            continue
        if not any(c["session_id"] == a["row"]["session_id"] or (c["job"] and c["job"] == a["row"].get("job_name")) for c in top):
            top.append(_culprit(a, total, jobs, "cpu"))

    # ---- frase e cosa fare (prudente: mai «termina la sessione» come prima cosa)
    first = top[0] if top else None
    name = (f"il job «{first['job']}»" if first["job"] else f"{first['label']} (sessione {first['session_id']})") if first else ""
    if head:
        state = "bloccato"
        n = sum(c.get("blocked_count") or 0 for c in chains)
        headline = f"Il server ha un blocco: {name} ferma {'una sessione' if n == 1 else f'{n} sessioni'}."
    elif cpu_high:
        state = "carico"
        headline = (f"La CPU è alta ({cpu:.0f}%) per molte query brevi." if unexplained else
                    f"La CPU è alta ({cpu:.0f}%): il grosso lo fa {name}." if first else f"La CPU è alta ({cpu:.0f}%).")
    else:
        state = "carico"
        headline = "Il server è a corto di memoria: alcune query aspettano per partire."
    if first and first["eta"] and first["eta"] > now and not unexplained:
        nxt = f"Puoi aspettare: {name} dovrebbe finire verso le {_hhmm(first['eta'])}."
    elif head and not first["running"]:
        nxt = f"Apri la sessione {first['session_id']}: non sta lavorando ma tiene una transazione aperta. Chiedi a chi la usa di chiuderla."
    elif unexplained:
        nxt = "Apri «Piani e indici» per trovare le query che girano più spesso."
    elif first and first["longer"]:
        nxt = f"Apri {name}: sta durando più del solito."
    elif first:
        nxt = f"Apri {name} per vedere cosa sta facendo."
    else:
        nxt = "Apri il Tempo reale per vedere le query in corso."
    out.update(state=state, headline=headline, facts=facts[:4], top=top, next=nxt)
    return out
