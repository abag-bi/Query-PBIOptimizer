"""v9.5: API di «meno rumore», riepilogo dopo una pausa, verifica delle correzioni, tre cose della settimana e guida."""
from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request

from . import fixes, guide, noise, offline, week
from .notifications import TITLES
from .storage import Storage

FIX_KINDS = ("index", "proc", "schedule", "stats", "deploy", "config", "manual")


def register(app: FastAPI, db: Storage, cfg, settings_apply) -> None:
    """settings_apply(dict) salva le impostazioni come fa la finestra Impostazioni."""

    @app.get("/api/today")
    def today():
        """Le novità 9.5 della pagina iniziale in una sola chiamata."""
        return {"recap": offline.current(db), "week": week.top(db), "noise": noise.proposals(db, cfg)[:3], "fixes": fixes.ready(db)}

    # ---- riepilogo dopo una pausa
    @app.get("/api/offline")
    def offline_get():
        return {"recap": db.get_kv("offline_recap")}

    @app.post("/api/offline/seen")
    def offline_seen():
        return {"ok": offline.ack(db)}

    # ---- meno rumore
    @app.get("/api/noise")
    def noise_get():
        return noise.proposals(db, cfg)

    @app.post("/api/noise")
    async def noise_apply(request: Request):
        b = await request.json()
        case, action = str(b.get("case") or ""), str(b.get("action") or "")
        p = next(iter(noise.proposals(db, cfg, case=case)), None) if case else None
        if p is None:
            raise HTTPException(404, "La proposta non c'è più.")
        if action == "silence" and p["silence"]:
            s = p["silence"]
            sid, _ = db.silence_now(s["kind"], s["match"], s["days"] * 24, "dopo più falsi allarmi")
            detail = f"Silenziato per {s['days']} giorni. Lo riattivi dal campanello, in «Avvisi silenziati»."
        elif action == "threshold" and p["threshold"]:
            if getattr(request.state, "role", "admin") != "admin":
                raise HTTPException(403, "Per cambiare una soglia serve il ruolo amministratore.")
            t, sid = p["threshold"], None
            try:
                settings_apply({t["key"]: t["value"]})
            except ValueError as e:
                raise HTTPException(400, str(e))
            detail = f"Fatto: {t['label']}, da {t['current']} a {t['value']}. La trovi in Impostazioni, Soglie degli avvisi." if t["group"] == "alerts" \
                else f"Fatto: {t['label']}, da {t['current']} a {t['value']}. La trovi in Impostazioni, Job SQL Agent."
        elif action == "dismiss":
            sid, detail = None, "Va bene, l'avviso resta com'è."
        else:
            raise HTTPException(400, "azione non valida")
        noise.decide(db, case, action)
        db.audit("dashboard", "noise_" + action, None, {"case": case, "threshold": p["threshold"] if action == "threshold" else None})
        return {"ok": True, "detail": detail, "silence_id": sid}

    # ---- verifica delle correzioni
    @app.get("/api/fixes")
    def fixes_list(days: int = 60):
        return fixes.listing(db, min(max(days, 1), 365))

    @app.get("/api/fixes/targets")
    def fixes_targets():
        return fixes.targets(db)

    @app.post("/api/fixes")
    async def fixes_add(request: Request):
        b = await request.json()
        kind = str(b.get("kind") or "manual")
        if kind not in FIX_KINDS:
            raise HTTPException(400, "tipo non valido")
        try:
            aid = fixes.register(db, str(b.get("text") or ""), kind, str(b.get("target_kind") or ""), str(b.get("target") or ""), int(b.get("days") or 7),
                                 float(b["ts"]) if b.get("ts") else None, getattr(request.state, "user", None) or "dashboard")
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e))
        if b.get("week_key"):
            week.hide(db, str(b["week_key"]), "fatto")
        return {"ok": True, "id": aid}

    @app.post("/api/fixes/{aid}/seen")
    def fixes_seen(aid: int):
        db.execute("UPDATE annotations SET result_seen=1 WHERE id=?", (aid,))
        return {"ok": True}

    # ---- tre cose della settimana
    @app.get("/api/week")
    def week_get(n: int = 3):
        return week.top(db, min(max(n, 1), 30))

    @app.post("/api/week/hide")
    async def week_hide(request: Request):
        b = await request.json()
        if not b.get("key"):
            raise HTTPException(400, "key required")
        week.hide(db, str(b["key"]), str(b.get("why") or "non interessa")[:40])
        return {"ok": True}

    @app.post("/api/week/restore")
    def week_restore():
        week.restore(db)
        return {"ok": True}

    # ---- guida
    @app.get("/api/guide")
    def guide_get():
        return {"items": guide.items(cfg, db), "groups": guide.GROUPS, "kinds": TITLES}
