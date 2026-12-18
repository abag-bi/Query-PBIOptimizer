"""Web Push (browser notifications even with the tab closed, while the browser is running).

VAPID keys are generated on first use and kept in the data folder. Requires `pip install pywebpush`.
Browsers allow service workers on http://127.0.0.1 and http://localhost (secure-context exception)."""
from __future__ import annotations

import base64
import json
import logging
import os
import threading
from pathlib import Path

from .config import Config
from .notifications import SEV_ORDER, TITLES
from .storage import Storage

log = logging.getLogger("qoa.push")


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class PushManager:
    def __init__(self, cfg: Config, db: Storage):
        self.cfg, self.db = cfg, db
        self.dir = Path(cfg.db_path).parent
        self.pem = self.dir / "vapid_private.pem"
        self._webpush = None
        self.reason = ""
        if not cfg.push_enabled:
            self.reason = "disabled in config (push_enabled = false)"
            return
        try:
            from pywebpush import webpush  # optional dependency
            self._webpush = webpush
            self._ensure_keys()
        except ImportError:
            self.reason = "pywebpush not installed (pip install pywebpush): only in-page notifications are available"
        except Exception as e:  # noqa: BLE001
            self._webpush, self.reason = None, f"push unavailable: {type(e).__name__}: {e}"

    # ---- keys
    def _ensure_keys(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        self.dir.mkdir(parents=True, exist_ok=True)
        if not self.pem.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            self.pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
            try:
                os.chmod(self.pem, 0o600)
            except OSError:
                pass
        key = serialization.load_pem_private_key(self.pem.read_bytes(), password=None)
        self._public = _b64url(key.public_key().public_bytes(serialization.Encoding.X962,
                                                             serialization.PublicFormat.UncompressedPoint))

    @property
    def available(self) -> bool:
        return self._webpush is not None

    def public_key(self) -> str | None:
        return getattr(self, "_public", None) if self.available else None

    def status(self) -> dict:
        return {"available": self.available, "reason": self.reason, "public_key": self.public_key(),
                "subscriptions": self.count(), "min_severity": self.cfg.push_min_severity}

    # ---- subscriptions
    def subscribe(self, sub: dict, ua: str = "") -> None:
        keys = sub.get("keys") or {}
        if not sub.get("endpoint") or not keys.get("p256dh") or not keys.get("auth"):
            raise ValueError("invalid subscription")
        self.db.execute("INSERT OR REPLACE INTO push_subscriptions VALUES(?,?,?,?,strftime('%s','now'))",
                        (sub["endpoint"], keys["p256dh"], keys["auth"], ua[:200]))

    def unsubscribe(self, endpoint: str) -> None:
        self.db.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))
        self.db.execute("DELETE FROM push_prefs WHERE endpoint=?", (endpoint,))

    # ---- per-device preferences (v8.2: the phone app can ask for more or fewer notifications than the desktop)
    def set_prefs(self, endpoint: str, device: str = "phone", min_severity: str | None = None, kinds: list | None = None) -> dict:
        if not endpoint:
            raise ValueError("endpoint required")
        if min_severity is not None and min_severity not in SEV_ORDER:
            raise ValueError("min_severity must be info, warning or critical")
        kinds_s = ",".join(sorted({str(k).strip() for k in (kinds or []) if str(k).strip()}))
        self.db.execute("INSERT OR REPLACE INTO push_prefs VALUES(?,?,?,?,strftime('%s','now'))",
                        (endpoint, (device or "phone")[:20], min_severity or "", kinds_s))
        return self.get_prefs(endpoint)

    def get_prefs(self, endpoint: str) -> dict:
        r = self.db.query("SELECT * FROM push_prefs WHERE endpoint=?", (endpoint,))
        sub = bool(self.db.query("SELECT 1 FROM push_subscriptions WHERE endpoint=?", (endpoint,)))
        if not r:
            return {"subscribed": sub, "device": "", "min_severity": self.cfg.push_min_severity, "kinds": [], "own": False}
        r = r[0]
        return {"subscribed": sub, "device": r["device"], "min_severity": r["min_severity"] or self.cfg.push_min_severity,
                "kinds": [k for k in (r["kinds"] or "").split(",") if k], "own": bool(r["min_severity"])}

    def _wants(self, s: dict, severity: str, kind: str) -> bool:
        """Global threshold, unless the device set its own; a device can also mute some kinds of event."""
        thr = s.get("min_severity") or self.cfg.push_min_severity
        if SEV_ORDER.get(severity, 0) < SEV_ORDER.get(thr, 2):
            return False
        return kind not in [k for k in (s.get("kinds") or "").split(",") if k]

    def _muted(self, s: dict, kind: str) -> bool:
        return kind in [k for k in (s.get("kinds") or "").split(",") if k]

    def count(self) -> int:
        return self.db.query("SELECT COUNT(*) c FROM push_subscriptions")[0]["c"]

    # ---- sending
    def send(self, payload: dict, only=None) -> dict:
        """only(sub_row) -> bool filters the devices (None = all)."""
        res = {"sent": 0, "removed": 0, "failed": 0}
        if not self.available:
            return res
        for s in self.db.query("SELECT s.*, p.device, p.min_severity, p.kinds FROM push_subscriptions s "
                               "LEFT JOIN push_prefs p ON p.endpoint = s.endpoint"):
            if only is not None and not only(s):
                continue
            data = dict(payload)
            if s.get("device") == "phone" and payload.get("murl"):
                data["url"] = payload["murl"]      # the phone opens its own app, not the desktop dashboard
            try:
                self._webpush(subscription_info={"endpoint": s["endpoint"], "keys": {"p256dh": s["p256dh"], "auth": s["auth"]}},
                              data=json.dumps(data), vapid_private_key=str(self.pem),
                              vapid_claims={"sub": self.cfg.push_contact}, ttl=3600)
                res["sent"] += 1
            except Exception as e:  # noqa: BLE001
                code = getattr(getattr(e, "response", None), "status_code", None)
                if code in (404, 410):  # subscription expired / revoked by the browser
                    self.unsubscribe(s["endpoint"])
                    res["removed"] += 1
                else:
                    res["failed"] += 1
                    log.warning("push failed (%s): %s", code, e)
        return res

    def notify_anomaly(self, a: dict, anomaly_id: int, event_id: int | None) -> None:
        if not self.available:
            return
        sev, kind = a["severity"], a["kind"]
        # quick exit when no device at all wants this severity (global threshold and per-device thresholds)
        lowest = min([SEV_ORDER.get(self.cfg.push_min_severity, 2)] +
                     [SEV_ORDER.get(r["min_severity"], 2) for r in self.db.query("SELECT min_severity FROM push_prefs WHERE min_severity <> ''")])
        if SEV_ORDER.get(sev, 0) < lowest:
            return
        payload = {"title": f"⚠ {self.cfg.server}: {TITLES.get(kind, kind)}", "body": a["message"][:240],
                   "tag": a["key"], "severity": sev, "kind": kind, "anomaly_id": anomaly_id, "event_id": event_id,
                   "url": f"/#notif={anomaly_id}", "murl": f"/m/#ev={anomaly_id}"}
        threading.Thread(target=self.send, args=(payload, lambda s: self._wants(s, sev, kind)), daemon=True).start()
