"""Analisi della sezione Power BI aggiunte nella v8.1: scadenze (SLA) per dataset, previsione di fine dei refresh in corso,
errori raggruppati per causa, mappa oraria dei refresh, dataset toccati da un job, contesto SQL Server di un refresh.
Funzioni pure sul file SQLite locale: nessuna chiamata a Power BI."""
from __future__ import annotations

import re
import time

# ---------------------------------------------------------------- scadenze

def _day_start(now: float) -> float:
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def deadline_ts(hhmm: str, now: float) -> float:
    h, m = (int(x) for x in hhmm.split(":"))
    return _day_start(now) + h * 3600 + m * 60


def sla_state(meta: dict | None, hist: list[dict], median_min: float | None, now: float) -> dict | None:
    """Stato della scadenza di oggi. hist = refresh del dataset (dict con start_ts, end_ts, status) in ordine qualsiasi.
    state: ok (aggiornato in tempo) · wait (non ancora, ma c'è tempo) · risk (rischia di non farcela) ·
    late (aggiornato ma dopo la scadenza) · miss (scadenza passata senza refresh riuscito) · off (oggi non previsto)."""
    if not meta or not meta.get("deadline"):
        return None
    dl = deadline_ts(meta["deadline"], now)
    out = {"deadline": meta["deadline"], "days": meta.get("days") or "weekdays", "deadline_ts": dl}
    if (meta.get("days") or "weekdays") == "weekdays" and time.localtime(now).tm_wday >= 5:
        return {**out, "state": "off", "why": "oggi non previsto (solo giorni feriali)"}
    d0 = _day_start(now)
    done = sorted([h for h in hist if h["status"] == "Completed" and h.get("end_ts") and h["end_ts"] >= d0], key=lambda h: h["end_ts"])
    running = [h for h in hist if h["status"] == "Unknown" and not h.get("end_ts") and h["start_ts"] > now - 86400]
    hm = lambda ts: time.strftime("%H:%M", time.localtime(ts))  # noqa: E731
    if done and done[0]["end_ts"] <= dl:
        return {**out, "state": "ok", "why": f"aggiornato alle {hm(done[0]['end_ts'])}, entro le {meta['deadline']}"}
    if now < dl:
        if running:
            eta = running[0]["start_ts"] + (median_min or 0) * 60
            if median_min and eta > dl:
                return {**out, "state": "risk", "eta_ts": eta, "why": f"in corso: fine prevista alle {hm(eta)}, dopo la scadenza delle {meta['deadline']}"}
            return {**out, "state": "wait", "eta_ts": eta if median_min else None,
                    "why": "in corso" + (f": fine prevista alle {hm(eta)}" if median_min else "")}
        if median_min and now + median_min * 60 > dl:
            return {**out, "state": "risk", "why": f"non ancora partito e ne servono circa {round(median_min)} min: scadenza alle {meta['deadline']}"}
        return {**out, "state": "wait", "why": f"atteso entro le {meta['deadline']}"}
    if done:
        return {**out, "state": "late", "why": f"aggiornato alle {hm(done[0]['end_ts'])}, dopo la scadenza delle {meta['deadline']}"}
    if running:
        return {**out, "state": "miss", "why": f"scadenza delle {meta['deadline']} passata, refresh ancora in corso"}
    return {**out, "state": "miss", "why": f"scadenza delle {meta['deadline']} passata senza un refresh riuscito oggi"}


# ---------------------------------------------------------------- errori raggruppati

_GUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_QUOTED = re.compile(r"(['\"«])[^'\"»]{1,120}(['\"»])")
_NUM = re.compile(r"\b\d+([.,:]\d+)*\b")

HINTS = [
    (r"limite di \d+ or|capacit[àa] condivisa|shared capacity|exceeded the .*(limit|hours)", "Superato il limite di durata della capacità condivisa",
     "Sulla capacità condivisa un refresh non può durare più di 2 ore: riduci i dati o usa il refresh incrementale, oppure sposta il workspace su una capacità dedicata (Premium/Fabric)."),
    (r"impossibile connettersi|cannot connect|unable to connect|could not open a connection|server was not found|network-related", "Origine dati non raggiungibile",
     "Il server o il database sorgente non risponde: controlla che SQL Server sia acceso e raggiungibile dal gateway, e che il nome del server nel dataset sia corretto."),
    (r"credential|password|login failed|accesso non riuscito|authentication|oauth|token", "Credenziali dell'origine dati scadute o errate",
     "Aggiorna le credenziali della sorgente nelle impostazioni del dataset (o del gateway) in Power BI."),
    (r"gateway|on-premises data gateway|dm_gwpipeline", "Gateway non raggiungibile o sovraccarico",
     "Controlla che il gateway sia online e non saturo; guarda se più refresh partono insieme sullo stesso gateway."),
    (r"timeout|timed out|tempo scaduto|exceeded the time", "Tempo massimo superato",
     "Il refresh dura troppo: riduci i dati (refresh incrementale), sposta l'orario o controlla blocchi e carico su SQL Server in quel momento."),
    (r"memory|memoria|out of memory|exceeds the maximum|capacity", "Memoria o capacità insufficiente",
     "Il modello supera la memoria disponibile: riduci colonne e righe, usa refresh incrementale o una capacità più grande."),
    (r"deadlock|was chosen as the deadlock victim", "Deadlock su SQL Server",
     "Il refresh ha letto mentre un job scriveva: sposta l'orario del refresh dopo la fine del job che carica le tabelle."),
    (r"invalid object name|column .* not found|could not find|non trovat|does not exist|the column", "Oggetto o colonna mancante nella sorgente",
     "Una tabella o colonna usata dal modello è stata rinominata o rimossa: allinea il modello o la vista SQL."),
    (r"conversion|convert|type mismatch|cannot convert|formato", "Errore di conversione dei dati",
     "Un valore nella sorgente non è del tipo atteso: cerca righe nuove con dati sporchi."),
    (r"duplicate|duplicat|relationship|non univoc|unique", "Valori duplicati in una relazione",
     "Una tabella dimensione ha chiavi duplicate: controlla l'ultimo caricamento della tabella."),
    (r"disabled|disattivat|too many failures", "Refresh disattivato da Power BI",
     "Power BI ha sospeso la pianificazione dopo troppi errori: risolvi la causa e riattivala nel dataset."),
]


def signature(msg: str | None, code: str | None) -> str:
    s = (msg or code or "errore senza messaggio").strip()
    s = _GUID.sub("<id>", s)
    s = _QUOTED.sub(r"\1…\2", s)
    s = _NUM.sub("#", s)
    s = re.sub(r"\s+", " ", s)
    return s[:180]


def hint(text: str) -> dict | None:
    low = (text or "").lower()
    for pat, title, todo in HINTS:
        if re.search(pat, low):
            return {"title": title, "todo": todo}
    return None


def error_groups(db, days: int = 14) -> list[dict]:
    since = time.time() - days * 86400
    rows = db.query("SELECT r.dataset_id, r.start_ts, r.error_code, r.error_message, d.dataset_name, d.workspace_name FROM pbi_refreshes r "
                    "JOIN pbi_datasets d ON d.dataset_id=r.dataset_id WHERE r.status IN ('Failed','Disabled') AND r.start_ts >= ? "
                    "ORDER BY r.start_ts DESC", (since,))
    g: dict[str, dict] = {}
    for r in rows:
        sig = signature(r["error_message"], r["error_code"])
        x = g.setdefault(sig, {"signature": sig, "n": 0, "datasets": {}, "first_ts": r["start_ts"], "last_ts": r["start_ts"],
                               "sample": r["error_message"] or r["error_code"] or "", "code": r["error_code"]})
        x["n"] += 1
        x["first_ts"] = min(x["first_ts"], r["start_ts"])
        x["datasets"].setdefault(r["dataset_id"], {"dataset_id": r["dataset_id"], "name": r["dataset_name"], "ws": r["workspace_name"], "n": 0})["n"] += 1
    out = []
    for x in g.values():
        x["datasets"] = sorted(x["datasets"].values(), key=lambda d: -d["n"])
        x["hint"] = hint(x["sample"] + " " + (x["code"] or ""))
        out.append(x)
    return sorted(out, key=lambda x: (-x["n"], -x["last_ts"]))


# ---------------------------------------------------------------- mappa oraria

def heatmap(db, days: int = 28) -> dict:
    """Refresh per giorno della settimana × ora (inizio) e minuti di refresh attivi per fascia: dove si affollano e dove c'è spazio."""
    now = time.time()
    rows = db.query("SELECT r.start_ts, r.end_ts, r.status FROM pbi_refreshes r JOIN pbi_datasets d ON d.dataset_id=r.dataset_id "
                    "WHERE d.monitored=1 AND r.start_ts >= ?", (now - days * 86400,))
    starts = [[0] * 24 for _ in range(7)]
    busy = [[0.0] * 24 for _ in range(7)]
    fails = [[0] * 24 for _ in range(7)]
    for r in rows:
        lt = time.localtime(r["start_ts"])
        starts[lt.tm_wday][lt.tm_hour] += 1
        if r["status"] in ("Failed", "Disabled"):
            fails[lt.tm_wday][lt.tm_hour] += 1
        a = r["start_ts"]
        b = min(r["end_ts"] or a + 60, a + 12 * 3600)
        t = a
        while t < b:                       # minuti attivi in ogni ora toccata
            l2 = time.localtime(t)
            nxt = t - (l2.tm_min * 60 + l2.tm_sec) + 3600
            busy[l2.tm_wday][l2.tm_hour] += (min(nxt, b) - t) / 60
            t = nxt
    weeks = max(1.0, days / 7)
    busy = [[round(v / weeks, 1) for v in row] for row in busy]           # minuti medi per settimana
    hours = [sum(busy[d][h] for d in range(5)) / 5 for h in range(24)]    # media dei feriali
    quiet = sorted(range(24), key=lambda h: (hours[h], h))
    peak = sorted(range(24), key=lambda h: -hours[h])[:3]
    return {"days": days, "starts": starts, "busy": busy, "fails": fails, "n": len(rows),
            "quiet_hours": sorted(quiet[:4]), "peak_hours": peak, "weekday_busy": [round(x, 1) for x in hours]}


# ---------------------------------------------------------------- dipendenze

def impact(db, job: str) -> list[dict]:
    """Dataset che leggono tabelle caricate da questo job (dall'ultima lettura «Tabelle e job» di ogni dataset)."""
    out = {}
    j = (job or "").lower()
    for r in db.query("SELECT k, v FROM kv WHERE k LIKE 'pbi_tj:%'"):
        import json
        try:
            tj = json.loads(r["v"])
        except Exception:  # noqa: BLE001
            continue
        rows = [x for x in tj.get("rows", []) if (x.get("job") or "").lower() == j]
        if rows:
            did = r["k"].split(":", 1)[1]
            out[did] = [f"{x['schema']}.{x['table']}" for x in rows]
    if not out:
        return []
    ph = ",".join("?" * len(out))
    names = {d["dataset_id"]: d for d in db.query(f"SELECT dataset_id, dataset_name, workspace_name FROM pbi_datasets WHERE dataset_id IN ({ph})", tuple(out))}
    return [{"dataset_id": k, "name": (names.get(k) or {}).get("dataset_name") or k, "ws": (names.get(k) or {}).get("workspace_name"), "tables": v}
            for k, v in out.items()]


# ---------------------------------------------------------------- contesto SQL Server

def sql_context(db, t0: float, t1: float) -> dict:
    """Cosa succedeva su SQL Server mentre il refresh girava: blocchi, job falliti o lenti, incidenti, CPU massima."""
    def q(sql, p):
        try:
            return db.query(sql, p)
        except Exception:  # noqa: BLE001  (tabelle del monitor SQL assenti: sezione PBI usata da sola)
            return []
    blocks = q("SELECT id, first_seen, max_wait_ms, max_blocked, head_program, head_login, root_cause FROM blocking_events "
               "WHERE first_seen <= ? AND COALESCE(resolved_at, last_seen) >= ? ORDER BY max_wait_ms DESC LIMIT 8", (t1, t0))
    jobs = q("SELECT job, run_start, run_end, dur_s, status, message FROM job_runs WHERE run_start <= ? AND COALESCE(run_end, run_start + dur_s) >= ? "
             "ORDER BY status, dur_s DESC LIMIT 20", (t1, t0))
    inc = q("SELECT id, title, severity, first_ts, status FROM incidents WHERE first_ts <= ? AND last_ts >= ? ORDER BY first_ts LIMIT 8", (t1, t0))
    cpu = q("SELECT MAX(cpu_sql) c FROM metrics WHERE ts BETWEEN ? AND ?", (t0, t1))
    dl = q("SELECT COUNT(*) c FROM deadlocks WHERE seen_ts BETWEEN ? AND ?", (t0, t1 + 600))
    return {"t0": t0, "t1": t1, "blocks": blocks, "jobs_failed": [j for j in jobs if j["status"] == 0], "jobs": jobs[:12],
            "incidents": inc, "cpu_max": cpu[0]["c"] if cpu else None, "deadlocks": dl[0]["c"] if dl else 0}
