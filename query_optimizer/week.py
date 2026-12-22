"""v9.5 «Tre cose da fare questa settimana»: unisce le proposte sui job, i piani peggiorati (Query Store) e gli indici mancanti in un elenco
corto, ordinato per minuti risparmiati a settimana. Quello che non si può stimare viene dopo e lo dice: nessun numero inventato."""
from __future__ import annotations

import time

from .storage import Storage

HIDE_DAYS = 30
_cache: dict[str, tuple[float, list[dict]]] = {}
SEV = {"critical": 0, "warning": 1, "info": 2}


def _job_items(db: Storage) -> list[dict]:
    from . import job_analysis
    best: dict[str, dict] = {}
    for r in job_analysis.recommendations(db, 30)["items"]:       # già ordinate per risparmio: una sola per job
        if r["kind"] == "wait" or (r["severity"] == "info" and not r["saving_min_week"] and r["kind"] != "missing_index"):
            continue
        if r["job"] not in best:
            best[r["job"]] = {"key": f"job:{r['job']}:{r['kind']}", "title": f"{r['job']}: {r['title'][0].lower() + r['title'][1:]}", "why": r["why"], "action": r["action"],
                              "min_week": r["saving_min_week"], "severity": r["severity"], "sql": r["sql"], "target_kind": "job", "target": r["job"],
                              "tab": "ja", "source": "Analisi job"}
    return list(best.values())


def _plan_items(db: Storage) -> list[dict]:
    out = []
    for r in (db.get_kv("querystore") or {}).get("regressions") or []:
        name = r.get("obj") or f"query {r['query_id']}"
        gain = (r["slow_ms"] - r["best_ms"]) * r["slow_execs"] / 60_000 / 2      # esecuzioni lente contate su 14 giorni
        out.append({"key": f"plan:{r['db']}:{r['query_id']}", "title": f"{name}: usa un piano {r['slow_ms'] / max(r['best_ms'], 1):.0f} volte più lento del migliore",
                    "why": f"In media {r['slow_ms'] / 1000:.0f} s contro {r['best_ms'] / 1000:.0f} s con il piano migliore, {r['slow_execs']} esecuzioni negli ultimi 14 giorni ({r['db']}).",
                    "action": "Aggiorna le statistiche delle tabelle che usa; se non basta, forza in Query Store il piano migliore.",
                    "min_week": round(gain, 1), "severity": "warning", "target_kind": "proc" if r.get("obj") else None, "target": f"{r['db']}.{r['obj']}" if r.get("obj") else None,
                    "sql": f"USE [{r['db'].replace(']', ']]')}];\nEXEC sp_query_store_force_plan @query_id = {int(r['query_id'])}, @plan_id = {int(r['best_plan'])};\n"
                           f"-- per annullare: EXEC sp_query_store_unforce_plan @query_id = {int(r['query_id'])}, @plan_id = {int(r['best_plan'])};",
                    "tab": "pln", "source": "Query Store"})
    return out


def _index_items(db: Storage) -> list[dict]:
    out = []
    for m in (db.get_kv("maintenance") or {}).get("missing_indexes") or []:
        if (m.get("impact_pct") or 0) < 80 or (m.get("uses") or 0) < 100:
            continue
        cols = ", ".join(x for x in (m.get("equality_columns"), m.get("inequality_columns")) if x)
        out.append({"key": f"idx:{m.get('db')}:{m.get('tbl')}:{cols}", "title": f"{m['tbl']}: manca un indice che SQL Server chiede spesso",
                    "why": f"Richiesto {m['uses']} volte, impatto stimato da SQL Server {m['impact_pct']:.0f}% sulle query che lo userebbero.",
                    "action": "Controlla che non ci sia già un indice simile, poi crealo fuori orario.", "min_week": None, "severity": "info", "target_kind": None, "target": None,
                    "sql": f"CREATE NONCLUSTERED INDEX IX_qoa_{str(m['tbl']).split('.')[-1].strip('[]')} ON {m['tbl']} ({cols})"
                           + (f" INCLUDE ({m['included_columns']})" if m.get("included_columns") else "") + ";", "tab": "pln", "source": "Indici mancanti", "_uses": m["uses"]})
    return sorted(out, key=lambda x: -x.pop("_uses"))


def candidates(db: Storage, now: float | None = None) -> list[dict]:
    now = now or time.time()
    hit = _cache.get(db.path)
    if hit and 0 <= now - hit[0] < 600:
        return hit[1]
    items = _job_items(db) + _plan_items(db) + _index_items(db)
    items.sort(key=lambda i: (-(i["min_week"] or 0), SEV.get(i["severity"], 3)))
    _cache[db.path] = (now, items)
    return items


def top(db: Storage, n: int = 3, now: float | None = None) -> dict:
    now = now or time.time()
    hidden = {k: v for k, v in (db.get_kv("week_hidden") or {}).items() if v["until"] > now}
    items = [i for i in candidates(db, now) if i["key"] not in hidden]
    return {"items": items[:n], "more": max(0, len(items) - n), "hidden": len(hidden), "min_week": round(sum(i["min_week"] or 0 for i in items[:n]), 1)}


def hide(db: Storage, key: str, why: str, now: float | None = None) -> None:
    now = now or time.time()
    d = {k: v for k, v in (db.get_kv("week_hidden") or {}).items() if v["until"] > now}
    d[key[:400]] = {"until": now + HIDE_DAYS * 86400, "why": why}
    db.set_kv("week_hidden", d)


def restore(db: Storage) -> None:
    db.set_kv("week_hidden", {})
