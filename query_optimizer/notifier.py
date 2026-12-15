"""Off-browser alerts: Teams (Workflows webhook, Adaptive Card) / generic JSON webhook, and email (SMTP).
Runs in background threads, never raises into the collector."""
from __future__ import annotations

import json
import logging
import smtplib
import threading
import time
import urllib.request
from email.message import EmailMessage

from .config import Config
from .slack import SlackNotifier

log = logging.getLogger("qoa.notifier")
ORDER = {"info": 0, "warning": 1, "critical": 2}
COLOR = {"info": "Accent", "warning": "Warning", "critical": "Attention"}


class Notifier:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.sent: list[dict] = []   # last deliveries (also used by tests / the status endpoint)
        self.slack = SlackNotifier(cfg)   # the app attaches the database (incident details, thread memory)

    # ---- channels
    def channels(self) -> dict:
        c = self.cfg
        return {"webhook": bool(c.notify_webhook_url), "email": bool(c.smtp_host and c.mail_to), "slack": self.slack.enabled()}

    def _link(self, anomaly_id: int | None) -> str:
        base = self.cfg.public_url.rstrip("/")
        return f"{base}/#notif={anomaly_id}" if base and anomaly_id else base

    def _webhook_body(self, title: str, text: str, severity: str, link: str) -> dict:
        if self.cfg.notify_format == "teams":
            body = [{"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "color": COLOR.get(severity, "Default")},
                    {"type": "TextBlock", "text": text, "wrap": True}]
            card = {"type": "AdaptiveCard", "version": "1.4", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "body": body}
            if link:
                card["actions"] = [{"type": "Action.OpenUrl", "title": "Apri dashboard", "url": link}]
            return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}
        return {"text": f"{title}\n{text}" + (f"\n{link}" if link else "")}

    def _send_webhook(self, title, text, severity, link):
        body = json.dumps(self._webhook_body(title, text, severity, link)).encode()
        req = urllib.request.Request(self.cfg.notify_webhook_url, data=body, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()

    def _send_email(self, subject, text, link, attachment: tuple[str, str] | None = None):
        c = self.cfg
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, c.mail_from or c.smtp_user, ", ".join(c.mail_to)
        msg.set_content(text + (f"\n\n{link}" if link else ""))
        if attachment:
            msg.add_attachment(attachment[1].encode("utf-8"), maintype="text", subtype="markdown", filename=attachment[0])
        cls = smtplib.SMTP_SSL if c.smtp_security == "ssl" else smtplib.SMTP
        with cls(c.smtp_host, c.smtp_port, timeout=15) as s:
            if c.smtp_security == "starttls":
                s.starttls()
            if c.smtp_user:
                s.login(c.smtp_user, c.smtp_password)
            s.send_message(msg)

    # ---- public API
    def send(self, title: str, text: str, severity: str = "info", anomaly_id: int | None = None, *,
             min_webhook: str | None = None, min_email: str | None = None, attachment=None, blocking: bool = False, slack: bool = False) -> None:
        if slack:
            self.slack.send_text(title, text, severity)
        link = self._link(anomaly_id)
        use_wh = bool(self.cfg.notify_webhook_url) and ORDER[severity] >= ORDER.get(min_webhook or self.cfg.notify_min_severity, 2)
        use_em = bool(self.cfg.smtp_host and self.cfg.mail_to) and ORDER[severity] >= ORDER.get(min_email or self.cfg.mail_min_severity, 2)
        if not (use_wh or use_em):
            return

        def run():
            for ok, name, fn in ((use_wh, "webhook", lambda: self._send_webhook(title, text, severity, link)),
                                 (use_em, "email", lambda: self._send_email(title, text, link, attachment))):
                if not ok:
                    continue
                try:
                    fn()
                    self.sent.append({"ts": time.time(), "channel": name, "title": title})
                except Exception as e:  # noqa: BLE001
                    log.warning("%s notification failed: %s", name, e)
                    self.sent.append({"ts": time.time(), "channel": name, "title": title, "error": str(e)[:200]})
        if blocking:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def anomaly(self, a: dict, anomaly_id: int | None = None, reminder: bool = False) -> None:
        sev = a["severity"]
        title = f"{'⏰ PROMEMORIA ' if reminder else ''}[{sev.upper()}] {self.cfg.server}"
        self.send(title, a["message"], sev, anomaly_id)
        if not a.get("_quiet"):
            self.slack.notify_anomaly(a, anomaly_id, reminder)
