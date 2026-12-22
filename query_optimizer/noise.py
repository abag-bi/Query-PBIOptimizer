"""v9.5 «Meno rumore»: quando lo stesso avviso è stato segnato «falso allarme» più volte, QOA propone di silenziare quel
caso o di alzare la soglia. Non cambia mai niente da solo: propone, e l'utente sceglie.

Caso = tipo di avviso + a cosa si riferisce (job, dataset, metrica o database). Se lo stesso caso è stato anche un problema
vero almeno tante volte quante un falso allarme, non viene proposto niente."""
from __future__ import annotations

import json
import math
import time

from . import incidents
from .notifications import TITLES
from .settings_schema import FIELDS
from .storage import Storage

MIN_FALSE = 2            # falsi allarmi uguali prima di proporre qualcosa
WINDOW_DAYS = 60
SILENCE_DAYS = 30        # il silenzio proposto scade: dopo un mese l'avviso torna e si può confermare di nuovo
ENT_ORDER = ("job", "pbi", "metric", "db")
METRIC = {"cpu_sql": "CPU SQL", "batch_per_sec": "batch al secondo", "blocked_processes": "sessioni bloccate", "active_requests": "richieste attive",
          "ple": "page life expectancy"}


def _entity(kind: str, details: dict) -> str:
    ents = incidents.entities(kind, details)
    for p in ENT_ORDER:
        hit = sorted(e for e in ents if e.startswith(p + ":"))
        if hit:
            return hit[0]
    return ""


def _value(db: Storage, kind: str, a: dict, d: dict) -> float | None:
    """Il valore che ha fatto scattare l'avviso, nell'unità della soglia."""
    try:
        if kind == "blocking":
            ev = db.query("SELECT max_wait_ms FROM blocking_events WHERE id=?", (a.get("blocking_event_id"),)) if a.get("blocking_event_id") else []
            return max((ev[0]["max_wait_ms"] or 0) / 1000 if ev else 0, d.get("max_wait_s") or 0) or None
        if kind == "job_slow":
            return d["elapsed_min"] / d["p90_min"] if d.get("p90_min") else None
        if kind == "job_regression":
            return d["pct"] * 100
        if kind == "open_transaction":
            return d["age_s"] / 60
        if kind == "io_latency":
            return d["avg_read_ms"] if str(a.get("key") or "").startswith("ior:") else d["avg_write_ms"]
        k = {"long_running": "elapsed_min", "log_space": "pct", "tempdb": "tempdb_mb", "spike": "z", "memory_pressure": "ple"}.get(kind)
        return float(d[k]) if k and d.get(k) is not None else None
    except (KeyError, TypeError, ZeroDivisionError):
        return None


def describe_root(db: Storage, inc: dict) -> tuple[str, float | None]:
    """(caso, valore) dell'avviso che ha aperto l'incidente. Se l'avviso non c'è più (oltre i giorni di dettaglio) usa l'impronta."""
    rows = db.query("SELECT * FROM anomalies WHERE id=?", (inc.get("root_anomaly_id"),))
    if rows:
        a = rows[0]
        d = json.loads(a["details"] or "{}")
        ent = _entity(a["kind"], d)
        kind = a["kind"]
        if kind == "io_latency":
            kind += ":read" if str(a["key"] or "").startswith("ior:") else ":write"
        return f"{kind}|{ent}", _value(db, a["kind"], a, d)
    parts = (inc.get("fingerprint") or "").split("|")
    if len(parts) < 2 or not parts[0]:
        return "", None
    ents = parts[1].split(",")
    ent = next((e for p in ENT_ORDER for e in ents if e.startswith(p + ":")), "")
    return f"{parts[0]}|{ent}", None


def record(db: Storage, iid: int) -> str:
    """Chiamato quando si registra l'esito di un incidente: ricorda il caso anche dopo che l'avviso originale è stato cancellato."""
    r = db.query("SELECT * FROM incidents WHERE id=?", (iid,))
    if not r:
        return ""
    case, val = describe_root(db, r[0])
    db.execute("UPDATE incidents SET case_key=?, case_value=? WHERE id=?", (case, val, iid))
    return case


# tipo -> (impostazione, fattore minimo sulla soglia attuale, margine sul valore visto)
THRESHOLDS = {"blocking": ("blocking_warn_sec", 1.5, 1.1), "long_running": ("long_request_min", 1.5, 1.2), "open_transaction": ("open_tx_warn_min", 1.5, 1.2),
              "tempdb": ("tempdb_warn_mb", 1.25, 1.2), "log_space": ("log_warn_pct", 1.0, 1.0), "io_latency:write": ("io_write_warn_ms", 1.25, 1.2),
              "io_latency:read": ("io_read_warn_ms", 1.25, 1.2), "job_slow": ("job_slow_factor", 1.25, 1.1), "job_regression": ("job_alert_pct", 1.25, 1.1),
              "spike": ("spike_zscore", 1.2, 1.1), "memory_pressure": ("ple_critical", 1.0, 0.9)}


def _nice(v: float) -> int:
    step = 5 if v < 200 else 10 if v < 1000 else 100 if v < 10_000 else 1024
    return int(math.ceil(v / step) * step)


def _threshold(kind: str, values: list[float], cfg) -> dict | None:
    spec = THRESHOLDS.get(kind)
    if not spec:
        return None
    key, grow, margin = spec
    f, cur = FIELDS[key], getattr(cfg, key)
    if kind == "memory_pressure":      # qui un valore più basso significa meno avvisi
        if not values:
            return None
        new = max(f.get("min", 10), int(min(values) * margin))
        if new >= cur:
            return None
    elif kind == "log_space":
        if not values:
            return None
        new = int(max(values)) + 2
        if new >= cfg.log_crit_pct:
            return None
    else:
        new = max([cur * grow] + [v * margin for v in values])
        new = round(new, 1) if f["type"] == "float" else _nice(new)
        if new > 5 * max(cur, 1):      # una soglia così alta nasconderebbe anche i problemi veri: meglio silenziare solo il caso
            return None
    if f.get("max") is not None:
        new = min(new, f["max"])
    if kind == "blocking" and new >= cfg.blocking_critical_sec:
        return None
    if new == cur:
        return None
    label = f["label"]
    return {"key": key, "label": label, "current": cur, "value": new, "group": f["group"]}


def _entity_label(db: Storage, ent: str) -> str:
    if not ent:
        return ""
    p, v = ent.split(":", 1)
    if p == "job":
        return f"il job «{v}»"
    if p == "metric":
        return f"la metrica «{METRIC.get(v, v)}»"
    if p == "pbi":
        try:
            r = db.query("SELECT dataset_name FROM pbi_datasets WHERE dataset_id=?", (v,))
        except Exception:  # noqa: BLE001  (sezione Power BI mai usata)
            r = []
        return f"il dataset «{r[0]['dataset_name'] if r else v}»"
    return f"il database «{v}»"


def proposals(db: Storage, cfg, now: float | None = None, case: str | None = None) -> list[dict]:
    now = now or time.time()
    rows = db.query("SELECT * FROM incidents WHERE outcome IS NOT NULL AND outcome<>'' AND COALESCE(resolved_ts,last_ts) >= ? ORDER BY last_ts DESC",
                    (now - WINDOW_DAYS * 86400,))
    decided = db.get_kv("noise_decisions") or {}
    groups: dict[str, dict] = {}
    for r in rows:
        c, v = (r["case_key"], r["case_value"]) if r.get("case_key") else describe_root(db, r)
        if not c or (case and c != case):
            continue
        g = groups.setdefault(c, {"false": [], "real": 0})
        if r["outcome"] == "falso allarme":
            if (r["resolved_ts"] or r["last_ts"]) > (decided.get(c) or {}).get("ts", 0):
                g["false"].append((r, v))
        else:
            g["real"] += 1
    out = []
    for c, g in groups.items():
        n = len(g["false"])
        if n < MIN_FALSE or g["real"] >= n:
            continue
        kind, ent = c.split("|", 1)
        base = kind.split(":")[0]
        match = ent.split(":", 1)[1] if ent else ""
        if match and db.is_silenced(base, match, {}):
            continue
        thr = _threshold(kind, [v for _, v in g["false"] if v is not None], cfg)
        sil = {"kind": base, "match": match, "days": SILENCE_DAYS} if ent else None     # senza un caso preciso zittirebbe tutto il tipo
        if not thr and not sil:
            continue
        last = g["false"][0][0]
        lab = TITLES.get(base, incidents.LABEL.get(base, base))
        where = _entity_label(db, ent)
        out.append({"case": c, "kind": base, "title": lab, "where": where, "count": n, "real": g["real"], "last_ts": last["last_ts"], "last_incident": last["id"],
                    "text": f"«{lab}»" + (f" per {where}" if where else "") + f" è stato un falso allarme {n} volte."
                            + (f" Una volta però era un problema vero." if g["real"] == 1 else f" {g['real']} volte però era un problema vero." if g["real"] else ""),
                    "silence": sil, "threshold": thr, "recommended": "silence" if sil else "threshold"})
    out.sort(key=lambda x: (-x["count"], -x["last_ts"]))
    return out


def decide(db: Storage, case: str, what: str, now: float | None = None) -> None:
    """Ricorda la scelta: la proposta torna solo se arrivano altri falsi allarmi dopo."""
    d = db.get_kv("noise_decisions") or {}
    d[case] = {"ts": now or time.time(), "what": what}
    db.set_kv("noise_decisions", d)
