"""Slack notifications: incoming webhook or bot token (chat.postMessage), configurable from the dashboard settings.

* severity threshold and event kinds (empty list = all kinds)
* quiet hours: in the window only alerts at/above `slack_quiet_min_severity` are sent, the rest is held and posted as ONE digest
  when the window ends
* incident grouping: related alerts of the same incident go in one Slack thread (bot token) or are condensed into a
  periodic update with a counter (webhook, which cannot thread)
* the secret (webhook URL / token) is never shown in the UI, in logs or in error texts
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

from .config import Config

log = logging.getLogger("qoa.slack")
ORDER = {"info": 0, "warning": 1, "critical": 2}
EMOJI = {"info": ":information_source:", "warning": ":warning:", "critical": ":rotating_light:"}
API = "https://slack.com/api/"
WEBHOOK_RE = re.compile(r"^https://hooks\.slack(-gov)?\.com/(services|workflows|triggers)/\S+$")
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def validate_settings(m: dict) -> None:
    """Cross-field rules for the Slack settings (used when saving). Only enforced when Slack is enabled."""
    for k in ("slack_quiet_from", "slack_quiet_to"):
        v = (m.get(k) or "").strip()
        if v and not HHMM.match(v):
            raise ValueError("Slack: gli orari silenziosi vanno scritti HH:MM (es. 22:00).")
    if bool((m.get("slack_quiet_from") or "").strip()) != bool((m.get("slack_quiet_to") or "").strip()):
        raise ValueError("Slack: per gli orari silenziosi servono sia l'inizio sia la fine.")
    if not m.get("slack_enabled"):
        return
    if m.get("slack_mode") == "bot":
        if not str(m.get("slack_bot_token") or "").startswith("xoxb-"):
            raise ValueError("Slack: il token del bot deve iniziare con xoxb-.")
        if not (m.get("slack_channel") or "").strip():
            raise ValueError("Slack: con il bot indica il canale (es. #alert-sql o l'ID C0123456).")
    elif not WEBHOOK_RE.match(str(m.get("slack_webhook_url") or "")):
        raise ValueError("Slack: l'URL del webhook deve essere del tipo https://hooks.slack.com/services/…")


def is_workflow_url(url: str) -> bool:
    """Workflow Builder webhook (hooks.slack.com/triggers/… or /workflows/…): usable without creating a Slack app."""
    return bool(re.match(r"^https://hooks\.slack(-gov)?\.com/(triggers|workflows)/", url or ""))


def _accepted(r: str) -> bool:
    if r.strip() == "ok":
        return True
    try:
        return json.loads(r).get("ok") is True
    except Exception:  # noqa: BLE001
        return False


def _mrkdwn(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackNotifier:
    def __init__(self, cfg: Config, db=None):
        self.cfg, self.db = cfg, db
        self._lock = threading.Lock()
        self._threads: dict[str, str] = {}      # incident id -> ts of its first message (bot mode)
        self._group: dict[str, dict] = {}       # incident id -> state (webhook mode condensing)
        self._held: list[dict] = []             # alerts held back by the quiet hours
        self.history: list[dict] = []           # last deliveries, newest last (no secrets)
        if db is not None:
            try:
                self._threads = dict(db.get_kv("slack_threads") or {})
            except Exception:  # noqa: BLE001
                pass

    # ---- state
    def enabled(self) -> bool:
        c = self.cfg
        if not c.slack_enabled:
            return False
        return bool(c.slack_bot_token and c.slack_channel) if c.slack_mode == "bot" else bool(c.slack_webhook_url)

    def _secrets(self) -> list[str]:
        return [s for s in (self.cfg.slack_webhook_url, self.cfg.slack_bot_token) if s]

    def _clean(self, text: str) -> str:
        for s in self._secrets():
            text = text.replace(s, "•••")
        return re.sub(r"xox[a-z]-[A-Za-z0-9-]+", "•••", text)[:300]

    def _record(self, ok: bool, title: str, error: str = "", **extra) -> None:
        with self._lock:
            self.history.append({"ts": time.time(), "ok": ok, "title": title[:120], "error": self._clean(error) if error else "", **extra})
            del self.history[:-30]

    # ---- rules
    def in_quiet(self, now: float | None = None) -> bool:
        a, b = (self.cfg.slack_quiet_from or "").strip(), (self.cfg.slack_quiet_to or "").strip()
        if not (HHMM.match(a) and HHMM.match(b)):
            return False
        lt = time.localtime(now or time.time())
        cur = lt.tm_hour * 60 + lt.tm_min
        s = int(a.split(":")[0]) * 60 + int(a.split(":")[1])
        e = int(b.split(":")[0]) * 60 + int(b.split(":")[1])
        return (s <= cur < e) if s < e else (cur >= s or cur < e)

    def wants(self, a: dict) -> bool:
        c = self.cfg
        if ORDER.get(a["severity"], 0) < ORDER.get(c.slack_min_severity, 2):
            return False
        kinds = [k for k in (c.slack_kinds or []) if k]
        return not kinds or a.get("kind") in kinds

    # ---- message
    def _incident(self, a: dict) -> dict | None:
        iid = a.get("incident_id")
        if not iid or self.db is None:
            return None
        try:
            from . import incidents
            return incidents.get(self.db, iid)
        except Exception:  # noqa: BLE001
            return None

    def _link(self, aid: int | None) -> str:
        base = self.cfg.public_url.rstrip("/")
        return (f"{base}/#notif={aid}" if base and aid else base)

    def build(self, a: dict, aid: int | None, inc: dict | None, reminder: bool = False, extra: str = "") -> tuple[str, list[dict]]:
        sev = a["severity"]
        head = f"{'⏰ PROMEMORIA ' if reminder else ''}[{sev.upper()}] {self.cfg.server}"
        mention = f"{self.cfg.slack_mention} " if (self.cfg.slack_mention and sev == "critical" and not reminder) else ""
        body = f"{EMOJI.get(sev, '')} {mention}*{_mrkdwn(head)}*\n{_mrkdwn(a['message'])[:2500]}"
        if extra:
            body += f"\n_{_mrkdwn(extra)}_"
        blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": body}}]
        ctx = []
        if inc:
            ctx.append(f"Incidente #{inc['id']} · {_mrkdwn(inc['title'])}")
            if inc.get("root_cause"):
                ctx.append(_mrkdwn(inc["root_cause"])[:400])
            if inc.get("suggestion"):
                ctx.append(":bulb: " + _mrkdwn(inc["suggestion"])[:400])
        if ctx:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": t} for t in ctx[:3]]})
        link = self._link(aid)
        if link:
            blocks.append({"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Apri dashboard"}, "url": link}]})
        return f"{head}: {a['message']}"[:3000], blocks

    # ---- transport
    def _post(self, text: str, blocks: list[dict], thread_ts: str | None = None, broadcast: bool = False) -> str | None:
        """Send one message. Returns the message ts in bot mode. Raises with a secret-free message on failure."""
        c = self.cfg
        try:
            if c.slack_mode == "bot":
                payload = {"channel": c.slack_channel, "text": text, "blocks": blocks, "unfurl_links": False}
                if thread_ts:
                    payload.update(thread_ts=thread_ts, reply_broadcast=broadcast)
                req = urllib.request.Request(API + "chat.postMessage", data=json.dumps(payload).encode(),
                                             headers={"Content-Type": "application/json; charset=utf-8", "Authorization": f"Bearer {c.slack_bot_token}"})
                r = json.loads(urllib.request.urlopen(req, timeout=10).read())
                if not r.get("ok"):
                    hint = {"channel_not_found": " (canale sbagliato o bot non invitato: /invite @bot)", "not_in_channel": " (invita il bot nel canale: /invite @bot)",
                            "invalid_auth": " (token non valido)", "token_revoked": " (token revocato)", "missing_scope": " (serve lo scope chat:write)"}.get(r.get("error"), "")
                    raise RuntimeError(f"Slack: {r.get('error', 'errore')}{hint}")
                return r.get("ts")
            if is_workflow_url(c.slack_webhook_url):
                # Workflow Builder ("starts with a webhook"): no app needed, but only flat text variables, no blocks
                link = next((e.get("url", "") for b in blocks if b.get("type") == "actions" for e in b.get("elements", [])), "")
                body = {"text": text, "link": link or "-"}
            else:
                body = {"text": text, "blocks": blocks}
            req = urllib.request.Request(c.slack_webhook_url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            r = urllib.request.urlopen(req, timeout=10).read().decode(errors="replace")
            if not _accepted(r):
                raise RuntimeError(f"Slack: risposta inattesa «{r[:80]}»")
            return None
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Slack: HTTP {e.code} ({'webhook non valido o revocato' if e.code in (403, 404) else 'errore del servizio'})") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"Slack non raggiungibile: {self._clean(str(e.reason))}") from None

    def test(self) -> dict:
        """Used by the 'Prova' button: validates the credentials and posts a test message. Never raises."""
        if not self.enabled():
            return {"ok": False, "detail": "Slack non è attivo o mancano le credenziali (webhook, oppure token + canale)."}
        try:
            info = ""
            if self.cfg.slack_mode == "bot":
                req = urllib.request.Request(API + "auth.test", data=b"", headers={"Authorization": f"Bearer {self.cfg.slack_bot_token}"})
                r = json.loads(urllib.request.urlopen(req, timeout=10).read())
                if not r.get("ok"):
                    raise RuntimeError(f"Slack: {r.get('error', 'token non valido')}")
                info = f" (workspace {r.get('team')}, bot {r.get('user')})"
            a = {"kind": "test", "severity": "info", "message": f"Messaggio di prova da Query Optimizer ({self.cfg.server}). Se lo leggi, Slack è configurato correttamente."}
            text, blocks = self.build(a, None, None)
            self._post(text, blocks)
            self._record(True, "prova")
            return {"ok": True, "detail": f"Messaggio di prova inviato{info}."}
        except Exception as e:  # noqa: BLE001
            msg = self._clean(f"Slack non raggiungibile: {e.reason}" if isinstance(e, urllib.error.URLError) else str(e))
            self._record(False, "prova", msg)
            return {"ok": False, "detail": msg}

    # ---- public
    def notify_anomaly(self, a: dict, aid: int | None = None, reminder: bool = False, now: float | None = None) -> None:
        if not self.enabled() or not self.wants(a):
            return
        now = now or time.time()
        if self.in_quiet(now) and ORDER.get(a["severity"], 0) < ORDER.get(self.cfg.slack_quiet_min_severity, 2):
            with self._lock:
                self._held.append({"ts": now, "severity": a["severity"], "message": a["message"], "kind": a.get("kind")})
                del self._held[:-200]
            return
        threading.Thread(target=self._deliver, args=(a, aid, reminder, now), daemon=True).start()

    def _deliver(self, a: dict, aid: int | None, reminder: bool, now: float) -> None:
        try:
            inc = self._incident(a)
            key = str(inc["id"]) if inc else None
            thread_ts, broadcast, extra = None, False, ""
            if key and self.cfg.slack_group_incidents and not reminder:
                if self.cfg.slack_mode == "bot":
                    thread_ts = self._threads.get(key)
                    broadcast = bool(thread_ts) and ORDER.get(a["severity"], 0) >= 2
                else:   # webhook cannot thread: condense related alerts into one update per window
                    st = self._group.setdefault(key, {"last": 0.0, "pending": 0, "max": -1})
                    esc = ORDER.get(a["severity"], 0) > st["max"] >= 0
                    if st["last"] and now - st["last"] < self.cfg.slack_group_window_min * 60 and not esc:
                        st["pending"] += 1
                        return
                    if st["pending"]:
                        extra = f"+{st['pending']} eventi correlati dello stesso incidente nel frattempo"
                    st.update(last=now, pending=0, max=max(st["max"], ORDER.get(a["severity"], 0)))
            text, blocks = self.build(a, aid, inc, reminder, extra)
            ts = self._post(text, blocks, thread_ts, broadcast)
            if key and ts and self.cfg.slack_mode == "bot" and not thread_ts:
                self._threads[key] = ts
                if len(self._threads) > 200:
                    for k in list(self._threads)[:50]:
                        del self._threads[k]
                if self.db is not None:
                    self.db.set_kv("slack_threads", self._threads)
            self._record(True, a["message"], incident=key, threaded=bool(thread_ts))
        except Exception as e:  # noqa: BLE001
            log.warning("slack notification failed: %s", self._clean(str(e)))
            self._record(False, a.get("message", ""), str(e))

    def send_text(self, title: str, text: str, severity: str = "info") -> None:
        """Plain messages (scheduled reports): not subject to kind filters or the incident grouping."""
        if not self.enabled() or not self.cfg.slack_reports:
            return
        a = {"kind": "report", "severity": severity, "message": f"{title}\n{text}"[:2800]}

        def run():
            try:
                t, b = self.build(a, None, None)
                self._post(t, b)
                self._record(True, title)
            except Exception as e:  # noqa: BLE001
                self._record(False, title, str(e))
        threading.Thread(target=run, daemon=True).start()

    def flush_held(self, now: float | None = None) -> None:
        """Called every minute: when the quiet hours end, post what was held back as a single digest."""
        if not self._held or not self.enabled() or self.in_quiet(now):
            return
        with self._lock:
            held, self._held = self._held, []
        worst = max((ORDER.get(h["severity"], 0) for h in held), default=0)
        lines = [f"• [{h['severity']}] {h['message'][:140]}" for h in held[:10]]
        more = f"\n…e altri {len(held) - 10}" if len(held) > 10 else ""
        a = {"kind": "digest", "severity": ["info", "warning", "critical"][worst],
             "message": f"Durante le ore silenziose: {len(held)} avvisi trattenuti.\n" + "\n".join(lines) + more}
        try:
            t, b = self.build(a, None, None)
            self._post(t, b)
            self._record(True, f"riepilogo ore silenziose ({len(held)})")
        except Exception as e:  # noqa: BLE001
            self._record(False, "riepilogo ore silenziose", str(e))

    def status(self) -> dict:
        c = self.cfg
        with self._lock:
            return {"enabled": self.enabled(), "configured": bool(c.slack_enabled), "mode": c.slack_mode, "channel": c.slack_channel if c.slack_mode == "bot" else "(webhook)",
                    "min_severity": c.slack_min_severity, "kinds": list(c.slack_kinds or []) or ["tutti"], "quiet_now": self.in_quiet(),
                    "quiet": f"{c.slack_quiet_from}-{c.slack_quiet_to}" if c.slack_quiet_from else "", "held": len(self._held), "history": list(self.history[-10:])}
