"""v9.9 «Salute di QOA»: is the monitor itself working? Collection gaps with their reason, periodic checks, disk space,
alerts sent, and a diagnostics zip without secrets.

Everything works from the SQLite file alone (collector=None, as in the MCP process); the live objects only add detail."""
from __future__ import annotations

import io
import json
import logging
import re
import statistics
import time
import zipfile
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .config import ROOT
from .settings_schema import SECRETS

log = logging.getLogger("qoa.selfcheck")

NO_REASON = "motivo non registrato"
CLOSED = "QOA era chiuso"
OFF = "QOA era spento o il PC sospeso"
STALLED = "Lettura bloccata: connessione riaperta da sola"
UNKNOWN_NOW = "motivo non ancora noto"

PART_NAMES = {
    "resources": "Risorse del server (log, tempdb, disco)", "jobs": "Job: durate tipiche e falliti", "deadlocks": "Deadlock",
    "qstats": "Statistiche delle query", "jobhist": "Storico dei job", "jobdefs": "Pianificazioni dei job",
    "jobcheck": "Verifica dello storico job", "procstats": "Tempi delle procedure", "querystore": "Query Store (query peggiorate)",
    "ssis": "Pacchetti SSIS", "baselines": "Valori normali del server", "deps": "Mappa delle dipendenze", "indexes": "Indici",
    "maintenance": "Manutenzione e backup", "offline_qs": "Query lente mentre QOA era spento", "fetch_slow": "Controlli periodici",
}


def gap_threshold(poll: float) -> float:
    return max(60.0, 4 * float(poll or 5))


# ---- "the tray is closing QOA": the process is killed, so the one who kills it leaves a note
def write_stop_marker(data_dir: Path | str, why: str) -> None:
    try:
        d = Path(data_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / "stop.marker").write_text(json.dumps({"ts": time.time(), "why": why}), encoding="utf-8")
    except Exception:  # noqa: BLE001  (best effort: closing must not fail)
        log.warning("cannot write the stop marker", exc_info=True)


def take_stop_marker(db, now: float) -> tuple[float, str] | None:
    """(ts, why) of a closing not yet in the log. The file is not deleted: with several servers every instance reads it."""
    try:
        here = Path(db.path).resolve().parent
        found = []
        for d in (here, here.parent):     # data/ and data/<name>/ (one folder per server)
            f = d / "stop.marker"
            if f.exists():
                m = json.loads(f.read_text(encoding="utf-8"))
                found.append((float(m["ts"]), str(m.get("why") or "chiusura")))
        if not found:
            return None
        ts, why = max(found)
        last = db.query("SELECT MAX(ts) t FROM collector_events WHERE kind IN ('start','stop')")[0]["t"]
        if ts > now or (ts <= last if last else now - ts > 7 * 86400):
            return None
        return ts, why
    except Exception:  # noqa: BLE001
        log.warning("cannot read the stop marker", exc_info=True)
        return None


# ---- gaps
def _server_reason(detail: str) -> str:
    return f"Il server non rispondeva: {redact(detail)[:160]}"


def _reason(gap: dict, events: list[dict], first_event: float | None, thr: float, poll: float, live: bool, last_error: str | None) -> str:
    a, b = gap["t0"], gap["t1"]
    if first_event is None or first_event > b + 1:
        return NO_REASON
    inside = [e for e in events if a - 2 * poll - 5 <= e["ts"] <= b + 1]
    starts = [e for e in inside if e["kind"] == "start" and e["ts"] > a]
    stops = [e for e in inside if e["kind"] == "stop"]
    troubles = [e for e in inside if e["kind"] in ("error", "stall") and e["ts"] > a + 0.5]
    say = lambda e: STALLED if e["kind"] == "stall" else _server_reason(e["detail"])  # noqa: E731
    after = [e for e in troubles if starts and e["ts"] >= starts[-1]["ts"]]
    if gap["ongoing"] and after:          # what is stopping the collection now
        return say(after[0])
    causes = sorted(stops + troubles, key=lambda e: e["ts"])
    if causes:
        c = causes[0]
        if c["kind"] != "stop" and c["ts"] - a > thr:      # silence first, trouble afterwards: nothing was running
            return OFF
        if c["kind"] == "stop":
            why = CLOSED + (" per un aggiornamento" if c["detail"] == "aggiornamento" else "")
            if after and b - after[0]["ts"] > thr:
                why += ". Dopo il riavvio: " + say(after[0])
            return why
        return say(c)
    if starts:
        return NO_REASON if first_event > a else OFF       # first start ever (just updated): the old version logged nothing
    if first_event > a:
        return NO_REASON
    if gap["ongoing"] and live:
        return _server_reason(last_error) if last_error else UNKNOWN_NOW
    return OFF


def gaps(db, t0: float, t1: float, poll: float, live: bool = False, last_error: str | None = None) -> list[dict]:
    """Periods without samples between t0 and t1 (distance over max(60 s, 4 x poll)), oldest first, with the reason."""
    thr = gap_threshold(poll)
    prev = db.query("SELECT MAX(ts) t FROM metrics WHERE ts < ?", (t0,))[0]["t"]
    lo = prev if prev is not None else t0
    rows = db.query("SELECT prev, ts FROM (SELECT ts, LAG(ts) OVER (ORDER BY ts) AS prev FROM metrics WHERE ts >= ? AND ts <= ?) "
                    "WHERE ts - prev > ? ORDER BY ts", (lo, t1, thr))
    out = [{"t0": r["prev"], "t1": r["ts"], "ongoing": False} for r in rows if r["ts"] > t0]
    last = db.query("SELECT MAX(ts) t FROM metrics WHERE ts <= ?", (t1,))[0]["t"]
    if last is not None and t1 - last > thr:
        out.append({"t0": last, "t1": t1, "ongoing": True})
    if not out:
        return []
    first = db.query("SELECT MIN(ts) t FROM collector_events")[0]["t"]
    events = db.query("SELECT ts, kind, detail FROM collector_events WHERE ts >= ? AND ts <= ? AND kind IN ('start','stop','error','stall') "
                      "ORDER BY ts, id", (out[0]["t0"] - 2 * poll - 5, t1 + 1))
    for g in out:
        g["dur_s"] = g["t1"] - g["t0"]
        g["reason"] = _reason(g, events, first, thr, poll, live, last_error)
    return out


def coverage(found: list[dict], first_sample: float | None, start: float, now: float) -> dict | None:
    """% of the time with data, counted from the first sample when the history is shorter than the window."""
    if first_sample is None:
        return None
    since = max(start, first_sample)
    if now - since < 1:
        return None
    missing = sum(max(0.0, min(g["t1"], now) - max(g["t0"], since)) for g in found)
    pct = 100 * (1 - min(missing, now - since) / (now - since))
    return {"pct": round(pct, 1) if pct >= 99.95 or pct < 99.9 else 99.9, "since": since, "partial": first_sample > start}


def ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 120:
        return f"{s} secondi"
    if s < 2 * 3600:
        return f"{s // 60} minuti"
    if s < 48 * 3600:
        return f"{s // 3600} ore"
    return f"{s // 86400} giorni"


# ---- sections
def _collection(db, cfg, collector, now: float) -> dict:
    poll = cfg.poll_interval_sec
    bounds = db.query("SELECT (SELECT MIN(ts) FROM metrics) a, (SELECT MAX(ts) FROM metrics) b")[0]
    err = getattr(collector, "last_error", None)
    found = gaps(db, now - 7 * 86400, now, poll, live=collector is not None, last_error=err)
    times = list(getattr(collector, "fetch_times", []) or [])
    return {"first_sample": bounds["a"], "last_sample": bounds["b"], "age_s": now - bounds["b"] if bounds["b"] else None,
            "poll_s": poll, "stale_after_s": gap_threshold(poll), "last_error": redact(err) if err else None,
            "coverage_24h": coverage(found, bounds["a"], now - 86400, now), "coverage_7d": coverage(found, bounds["a"], now - 7 * 86400, now),
            "gaps": found[::-1],
            "fetch": {"n": len(times), "median_s": statistics.median(times), "max_s": max(times)} if times else None}


def _parts(collector) -> list[dict] | None:
    if collector is None:
        return None
    every, state, due = dict(collector.slow_next), dict(collector.slow_parts), dict(collector._slow_due)
    out = []
    for p in list(every) + [p for p in state if p not in every]:
        st = state.get(p) or {}
        out.append({"id": p, "name": PART_NAMES.get(p, p), "every_s": every.get(p), "last_run": st.get("ts"), "last_ok": st.get("ok_ts"),
                    "next": due.get(p), "error": redact(st["error"]) if st.get("error") else None})
    out.sort(key=lambda x: (not x["error"], x["name"]))
    return out


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _log_files(db_path: str) -> list[tuple[str, Path]]:
    """(name in the zip, file) of the monitor's logs: data/ and, with several servers, the folder of the database."""
    out, seen = [], set()
    for d in (ROOT / "data", Path(db_path).parent):
        for pat in ("monitor.out.log", "monitor-*.out.log", "tray.log", "updates/update.log"):
            for f in sorted(d.glob(pat)):
                r = f.resolve()
                if r not in seen:
                    seen.add(r)
                    name = f.relative_to(d).as_posix()
                    out.append((name if all(n != name for n, _ in out) else f"{d.name}/{name}", f))
    return out


def _space(db, cfg, now: float) -> dict:
    path = Path(cfg.db_path)
    db_bytes, wal = _size(path), _size(Path(str(path) + "-wal"))
    out: dict = {"db_path": str(path), "db_bytes": db_bytes, "wal_bytes": wal, "history": None,
                 "log_bytes": sum(_size(f) for d in {ROOT / "data", path.parent} for f in d.rglob("*.log*") if f.is_file()),
                 "retention_days": cfg.retention_days, "job_days": cfg.job_history_keep_days}
    if cfg.history_backend == "file":
        h = Path(cfg.history_file or path.with_name("history.sqlite"))
        out["history"] = {"kind": "file", "bytes": _size(h) + _size(Path(str(h) + "-wal")), "path": str(h)}
    elif cfg.history_backend == "sqlserver":
        out["history"] = {"kind": "sqlserver", "bytes": None, "path": None}
    out["rows"] = {t: db.query(f"SELECT COUNT(*) c FROM {t}")[0]["c"] for t in ("metrics", "requests", "waits")}
    first = db.query("SELECT MIN(ts) t FROM metrics")[0]["t"]
    days = (now - first) / 86400 if first else 0
    out["days_held"] = round(days, 1)
    out["per_day_bytes"] = out["full_bytes"] = None
    if days >= 1 and db.path != ":memory:":
        used = (db.query("PRAGMA page_count")[0]["page_count"] - db.query("PRAGMA freelist_count")[0]["freelist_count"]) \
            * db.query("PRAGMA page_size")[0]["page_size"]
        out["per_day_bytes"] = int(used / min(days, cfg.retention_days or days))
        if days < cfg.retention_days - 0.5:      # not full yet: where it is going
            out["full_bytes"] = out["per_day_bytes"] * cfg.retention_days
    return out


def _alerts(db, cfg, collector, push) -> dict:
    n = getattr(collector, "notifier", None)
    configured = {"slack": bool(cfg.slack_enabled and (cfg.slack_webhook_url or cfg.slack_bot_token)),
                  "webhook": bool(cfg.notify_webhook_url), "email": bool(cfg.smtp_host and cfg.mail_to)}
    history = {"slack": n.slack.status()["history"] if n else [], "webhook": [], "email": []}
    for s in (n.sent if n else []):
        history.setdefault(s["channel"], []).append({**s, "ok": not s.get("error")})
    channels = []
    for cid, name in (("slack", "Slack"), ("webhook", "Teams / webhook"), ("email", "Email")):
        h = history[cid]
        last = h[-1] if h else None
        channels.append({"id": cid, "name": name, "configured": configured[cid], "last_ts": last and last["ts"], "ok": last and bool(last["ok"]),
                         "error": redact(last["error"], cfg) if last and last.get("error") else None,
                         "failed": sum(1 for x in h[-10:] if not x["ok"]), "recent": len(h[-10:])})
    return {"channels": channels, "since_start": n is not None,
            "push": {"devices": db.query("SELECT COUNT(*) c FROM push_subscriptions")[0]["c"],
                     "available": push.available if push is not None else None, "enabled": bool(cfg.push_enabled)}}


def _pbi_line(db, cfg, now: float) -> str:
    if not cfg.pbi_enabled:
        return "Spento nelle impostazioni."
    st = db.get_kv("pbi_status")
    if not st or not st.get("ts"):
        return "Non ancora disponibile: nessun controllo fatto."
    err = st.get("errors") or []
    return f"Ultimo controllo {ago(now - st['ts'])} fa" + (f", con {len(err)} errori: {redact(err[0], cfg)[:140]}" if err else ", senza errori.")


def _claude_line(cfg, analyzer) -> str:
    if analyzer is None:
        return "Non ancora disponibile."
    backend, _why = analyzer.backend()
    if not backend:
        return "Spento nelle impostazioni." if cfg.claude_backend == "off" else "Non disponibile: manca Claude Code o la chiave API."
    mcp = analyzer.mcp_state
    tail = "" if not mcp else (" I dati del server sono raggiungibili." if mcp.get("ok") else f" I dati del server non sono raggiungibili: {redact(mcp.get('error'), cfg)[:140]}")
    return ("Pronto, con Claude Code." if backend == "cli" else "Pronto, con la chiave API.") + tail


def _update(cfg) -> dict:
    from . import selfupdate
    st = selfupdate.cached_state()       # only what the periodic check already saved: no network here
    return {"version": __version__, "enabled": bool(cfg.update_check and cfg.update_repo), "last_check": st.get("last_check"),
            "latest": (st.get("latest") or {}).get("version"), "error": redact(st["error"], cfg)[:160] if st.get("error") else None,
            "newer": bool((st.get("latest") or {}).get("version") and selfupdate._vkey(st["latest"]["version"]) > selfupdate._vkey(__version__))}


def _verdict(col: dict | None, parts: list | None, alerts: dict | None, collector, now: float) -> tuple[str, str]:
    if not col or col.get("unavailable"):
        return "warn", "Non riesco a leggere lo stato della raccolta."
    err = col["last_error"]
    if col["last_sample"] is None:
        if err:
            return "crit", f"La raccolta non è partita: {err[:200]}"
        return "warn", "Non è ancora arrivato nessun dato."
    if col["age_s"] > col["stale_after_s"]:
        ongoing = next((g for g in col["gaps"] if g["ongoing"]), None)
        why = err or (ongoing or {}).get("reason") or UNKNOWN_NOW
        return "crit", f"La raccolta è ferma da {ago(col['age_s'])}: {why[:200]}"
    if err:
        return "warn", f"L'ultima lettura non è riuscita: {err[:200]}"
    bad = [p for p in parts or [] if isinstance(p, dict) and p["error"]]
    if bad:
        return "warn", f"QOA raccoglie dati, ma {'un controllo periodico è' if len(bad) == 1 else f'{len(bad)} controlli periodici sono'} in errore."
    failed = [c["name"] for c in (alerts or {}).get("channels", []) if c["configured"] and c["ok"] is False]
    if failed:
        return "warn", f"QOA raccoglie dati, ma l'ultimo avviso su {', '.join(failed)} non è partito."
    return "ok", "QOA raccoglie dati regolarmente"


def report(db, cfg, collector=None, push=None, analyzer=None, now: float | None = None) -> dict:
    """The whole page. Every section is isolated: a broken one says «non disponibile», the others stay."""
    now = now or time.time()

    def section(fn, *a):
        try:
            return fn(*a)
        except Exception:  # noqa: BLE001
            log.exception("selfcheck section %s failed", fn.__name__)
            return {"unavailable": True}

    col = section(_collection, db, cfg, collector, now)
    parts = section(_parts, collector)
    alerts = section(_alerts, db, cfg, collector, push)
    level, headline = _verdict(col, parts if isinstance(parts, list) else None, None if alerts.get("unavailable") else alerts, collector, now)
    return {"now": now, "version": __version__, "level": level, "headline": headline, "demo": cfg.demo, "collection": col, "parts": parts,
            "space": section(_space, db, cfg, now), "alerts": alerts,
            "services": {"pbi": section(_pbi_line, db, cfg, now), "claude": section(_claude_line, cfg, analyzer), "update": section(_update, cfg)}}


# ---- diagnostics zip
HIDDEN = "•••"
_SECRET_KEY = re.compile(r"passw|pwd|secret|token|webhook|connection|api_?key", re.I)
_REDACT = [
    (re.compile(r"https?://[^\s\"'<>]*(?:hooks\.slack\.com|webhook|logic\.azure\.com|powerplatform\.com|powerautomate)[^\s\"'<>]*", re.I), HIDDEN),
    (re.compile(r"https?://[^\s\"'<>]*[?&](?:sig|token|key|code|secret)=[^\s\"'<>]*", re.I), HIDDEN),
    (re.compile(r"(?<=://)[^/\s:@\"']+:[^/\s@\"']+(?=@)"), HIDDEN),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + HIDDEN),
    (re.compile(r"xox[a-z]-[A-Za-z0-9-]+|gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]+|sk-ant-[A-Za-z0-9_-]+|dpapi:[A-Za-z0-9+/=]+"), HIDDEN),
    # password=..., PWD={...}, "client_secret": "..." (connection strings, URLs, JSON, Python reprs)
    (re.compile(r"""(?i)((?:password|passwd|pwd|secret|token|api[_-]?key)["']?\s*[=:]\s*)(\{[^}]*\}|"[^"]*"|'[^']*'|[^\s;,&"'}\)]+)"""), r"\1" + HIDDEN),
]


def _secret_values(cfg) -> list[str]:
    """The secrets as configured: removed wherever they appear, whatever the shape of the line."""
    found: list[str] = []

    def walk(v, secret: bool):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, secret or k in SECRETS or bool(_SECRET_KEY.search(str(k))))
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x, secret)
        elif secret and isinstance(v, str) and len(v) >= 6 and v.lower() not in ("webhook", "admin", "operator", "viewer"):
            found.append(v)

    walk(asdict(cfg), False)
    return sorted(set(found), key=len, reverse=True)


def redact(text, cfg=None) -> str:
    text = "" if text is None else str(text)
    if cfg is not None:
        for s in _secret_values(cfg):
            text = text.replace(s, HIDDEN)
    for rx, repl in _REDACT:
        text = rx.sub(repl, text)
    return text


def safe_config(cfg) -> dict:
    def clean(v, key: str = ""):
        if key and (key in SECRETS or _SECRET_KEY.search(key)) and not isinstance(v, (bool, int, float)):
            return "" if not isinstance(v, (list, dict)) else type(v)()
        if isinstance(v, dict):
            return {k: clean(x, str(k)) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [clean(x) for x in v]
        return redact(v, cfg) if isinstance(v, str) else v

    return {k: clean(v, k) for k, v in asdict(cfg).items()}


def _tail(path: Path, lines: int = 2000, max_bytes: int = 2_000_000) -> str:
    with open(path, "rb") as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - max_bytes))
        data = f.read()
    return "\n".join(data.decode("utf-8", "replace").splitlines()[-lines:]) + "\n"


def export_zip(db, cfg, collector=None, push=None, analyzer=None) -> bytes:
    """Diagnostics to send to whoever helps: no secrets, and no query texts on purpose."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        dump = lambda name, obj: z.writestr(name, redact(json.dumps(obj, indent=2, ensure_ascii=False, default=str), cfg))  # noqa: E731
        dump("selfcheck.json", report(db, cfg, collector, push, analyzer))
        z.writestr("config.json", json.dumps(safe_config(cfg), indent=2, ensure_ascii=False, default=str))
        events = db.query("SELECT ts, kind, detail FROM collector_events ORDER BY ts DESC, id DESC LIMIT 5000")
        z.writestr("raccolta.txt", redact("".join(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(e['ts']))}  {e['kind']:<11} {e['detail']}\n"
                                                  for e in reversed(events)), cfg))
        for name, f in _log_files(cfg.db_path):
            try:
                z.writestr("log/" + name, redact(_tail(f), cfg))
            except OSError as e:
                z.writestr("log/" + name, f"non leggibile: {type(e).__name__}\n")
    return buf.getvalue()
