"""One-glance health summary for the top of the dashboard: what needs attention right now (rules only)."""
from __future__ import annotations

import json
import time

from . import forecast, incidents
from .storage import Storage


def summary(db: Storage, cfg, collector=None, now: float | None = None) -> dict:
    now = now or time.time()
    items: list[dict] = []

    snoozed = db.health_snoozes()
    hidden: list[dict] = []

    def add(level: str, text: str, target: str = "rt", key: str = "", marker: float = 0, kinds: tuple = ()) -> None:
        """key: what the user can hide. marker: the item reappears if something newer than the hidden one happens."""
        key = key or "t:" + text[:60]
        it = {"level": level, "text": text, "target": target, "key": key, "marker": marker}
        sn = snoozed.get(key)
        if sn and marker <= (sn["marker"] or 0) + 1e-6:
            hidden.append({**it, "until": sn["until"]})
            return
        # already covered by a silence the user created for these kinds of alert
        if kinds and all(db.is_silenced(k, text, {}) for k in kinds):
            hidden.append({**it, "until": None, "silenced": True})
            return
        items.append(it)

    if collector is not None and not cfg.demo:
        age = (now - collector.last_ok) if collector.last_ok else None
        if collector.last_error or (age is not None and age > max(30, cfg.poll_interval_sec * 6)):
            add("crit", "Il monitor non riesce a leggere dal server" + (f": {collector.last_error[:120]}" if collector.last_error else ""))
    open_inc = db.query("SELECT id, title, severity, last_ts, kinds FROM incidents WHERE status='open' AND last_ts >= ? ORDER BY last_ts DESC", (now - 2 * 3600,))
    for i in open_inc:
        try:
            ks = tuple(json.loads(i.get("kinds") or "[]"))
        except Exception:  # noqa: BLE001
            ks = ()
        add("crit" if i["severity"] == "critical" else "warn", f"Incidente in corso: {i['title']}", "inc", key=f"inc:{i['id']}",
            marker=i["last_ts"], kinds=ks)
    try:
        for it in forecast.forecast(db, cfg, now)["jobs"]:
            if it.get("deadline_risk") == "probabile":
                add("warn", f"{it['job']} è previsto finire dopo la scadenza", "inc", key=f"fc:{it['job']}", kinds=("job_forecast",))
            elif it.get("status") == "oltre il normale" and it.get("conflicts"):
                add("warn", f"{it['job']} è oltre il normale e altri job stanno per partire", "inc", key=f"fc:{it['job']}", kinds=("job_forecast",))
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import slo
        for r in slo.evaluate(db, now)["items"]:
            if r["state"] == "miss":
                add("warn", f"Obiettivo non rispettato: {r['name']}" + (f" ({r['note']})" if r["note"] else ""), "slo", key=f"slo:{r['name']}")
    except Exception:  # noqa: BLE001
        pass
    # one item per failed job (so each can be hidden on its own, or silenced like the «Job fallito» alert)
    for f in db.query("SELECT job, COUNT(*) n, MAX(seen_ts) last FROM job_failures WHERE seen_ts >= ? GROUP BY job ORDER BY last DESC", (now - 24 * 3600,)):
        add("warn", f"Job «{f['job']}» fallito {f['n']} volta/e nelle ultime 24 h" if f["n"] > 1 else f"Job «{f['job']}» fallito nelle ultime 24 h",
            "ja", key=f"jobfail:{f['job']}", marker=f["last"], kinds=("job_failed",))
    todo = db.query("SELECT COUNT(*) c, MAX(last_ts) m FROM incidents WHERE status='closed' AND outcome IS NULL AND last_ts >= ? AND n_events >= 2", (now - 7 * 86400,))[0]
    if todo["c"]:
        add("info", ("1 incidente chiuso" if todo["c"] == 1 else f"{todo['c']} incidenti chiusi") + " da annotare (così il monitor impara)", "inc", key="inc-todo", marker=todo["m"] or 0)
    rank = {"crit": 2, "warn": 1, "info": 0}
    level = max((i["level"] for i in items), key=lambda l: rank[l], default="ok")
    nw = sum(1 for i in items if i["level"] in ("warn", "crit"))
    nc = sum(1 for i in items if i["level"] == "crit")
    look = "1 cosa da guardare" if nw == 1 else f"{nw} cose da guardare"
    headline = {"ok": "Tutto nella norma", "info": "Nessun problema, qualche nota", "warn": look,
                "crit": look + (" (grave)" if nc == 1 and nw == 1 else f", {nc} gravi" if nc > 1 else ", 1 grave")}[level]
    return {"level": level, "headline": headline, "items": items, "hidden": hidden, "ts": now}
