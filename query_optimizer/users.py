"""Users and roles. Three ways in, all optional and combinable:

* local users (password stored as pbkdf2 hash in the working database),
* Windows / Active Directory: either an LDAP bind against the domain controller (optional `ldap3` package; role from AD group membership),
  or single sign-on through a trusted reverse proxy (e.g. IIS with Windows authentication) that sets a header such as X-Remote-User,
* the existing shared password (kept for compatibility: acts as administrator) and the script token (role `auth_token_role`).

Roles: viewer (look), operator (acknowledge, annotate, diagnose, guided actions with their confirmation), admin (settings, users, history,
update). Every audited action records who did it."""
from __future__ import annotations

import re
import time
from contextvars import ContextVar

from .storage import Storage

ROLES = ("viewer", "operator", "admin")
RANK = {r: i for i, r in enumerate(ROLES)}
CURRENT: ContextVar[str | None] = ContextVar("qoa_user", default=None)
_NAME = re.compile(r"^[\w.\-@\\ ]{1,64}$")

ADMIN_PREFIXES = ("/api/settings", "/api/servers", "/api/welcome", "/api/users", "/api/archive/", "/api/notify/", "/api/update", "/api/auto_analyze", "/api/analyzer",
                  "/api/jobanalysis/resync", "/api/push/test", "/api/pbi/auth", "/api/pbi/import-legacy")
VIEWER_POSTS = ("/api/whatif", "/api/me/password", "/api/push/subscribe", "/api/push/unsubscribe", "/api/push/prefs", "/api/mobile/sync", "/api/push/device-test", "/api/notifications/read_all")


def required_role(method: str, path: str) -> str:
    if path.startswith("/api/selfcheck/export"):      # v9.9: config e log del programma
        return "admin"
    if path.startswith("/api/users") or (method in ("PUT", "POST", "DELETE") and path.startswith(ADMIN_PREFIXES)):
        return "admin"
    if method in ("GET", "HEAD", "OPTIONS"):
        return "viewer"
    if path.startswith(VIEWER_POSTS):
        return "viewer"
    return "operator"


def allowed(role: str | None, method: str, path: str) -> bool:
    return RANK.get(role or "", -1) >= RANK[required_role(method, path)]


class UserStore:
    def __init__(self, db: Storage):
        self.db = db

    def count(self) -> int:
        return self.db.query("SELECT COUNT(*) c FROM users WHERE disabled=0")[0]["c"]

    def list(self) -> list[dict]:
        return self.db.query("SELECT username, role, source, created, last_login, disabled FROM users ORDER BY username")

    def get(self, username: str) -> dict | None:
        r = self.db.query("SELECT * FROM users WHERE username=? COLLATE NOCASE", (username,))
        return r[0] if r else None

    def add(self, username: str, role: str, password: str | None = None, source: str = "local") -> None:
        username = (username or "").strip()
        if not _NAME.match(username):
            raise ValueError("nome utente non valido (lettere, numeri, . _ - @ \\, max 64)")
        if role not in ROLES:
            raise ValueError("ruolo non valido")
        if source == "local" and (not password or len(password) < 8):
            raise ValueError("la password deve avere almeno 8 caratteri")
        if self.get(username):
            raise ValueError("utente già esistente")
        from .auth import hash_password
        self.db.execute("INSERT INTO users(username, pw_hash, role, source, created, disabled) VALUES(?,?,?,?,?,0)",
                        (username, hash_password(password) if password else "", role, source, time.time()))

    def update(self, username: str, role: str | None = None, disabled: bool | None = None, password: str | None = None) -> None:
        u = self.get(username)
        if not u:
            raise KeyError(username)
        if role is not None:
            if role not in ROLES:
                raise ValueError("ruolo non valido")
            self.db.execute("UPDATE users SET role=? WHERE username=?", (role, u["username"]))
        if disabled is not None:
            self.db.execute("UPDATE users SET disabled=? WHERE username=?", (1 if disabled else 0, u["username"]))
        if password:
            if len(password) < 8:
                raise ValueError("la password deve avere almeno 8 caratteri")
            from .auth import hash_password
            self.db.execute("UPDATE users SET pw_hash=? WHERE username=?", (hash_password(password), u["username"]))

    def delete(self, username: str) -> None:
        self.db.execute("DELETE FROM users WHERE username=? COLLATE NOCASE", (username,))

    def admins(self) -> int:
        return self.db.query("SELECT COUNT(*) c FROM users WHERE role='admin' AND disabled=0")[0]["c"]

    def verify(self, username: str, password: str) -> str | None:
        from .auth import _check_hash
        u = self.get(username)
        if not u or u["disabled"] or u["source"] != "local" or not u["pw_hash"] or not _check_hash(password, u["pw_hash"]):
            return None
        self.db.execute("UPDATE users SET last_login=? WHERE username=?", (time.time(), u["username"]))
        return u["role"]

    def touch_external(self, username: str, role: str, source: str) -> None:
        """Remember an AD/SSO user the first time (so the admin sees who logs in) and keep the last login."""
        u = self.get(username)
        if u:
            self.db.execute("UPDATE users SET last_login=? WHERE username=?", (time.time(), u["username"]))
        else:
            self.db.execute("INSERT INTO users(username, pw_hash, role, source, created, last_login, disabled) VALUES(?,?,?,?,?,?,0)",
                            (username, "", role, source, time.time(), time.time()))


# ---------------------------------------------------------------- Active Directory (LDAP) and trusted header
def _ldap_escape(s: str) -> str:
    return "".join(f"\\{ord(c):02x}" if c in "\\*()\0" else c for c in s)


def default_connector(server: str, bind_user: str, password: str, tls: bool):
    from ldap3 import Connection, Server  # optional dependency
    return Connection(Server(server, use_ssl=server.lower().startswith("ldaps"), connect_timeout=6), user=bind_user, password=password, auto_bind=True,
                      receive_timeout=8)


def ldap_authenticate(cfg, username: str, password: str, connector=None) -> tuple[str | None, str]:
    """Bind to the domain controller as the user; role from group membership (cfg.auth_ldap_groups). Returns (role | None, reason)."""
    if not (cfg.auth_ldap_server and password):
        return None, "ldap non configurato"
    short = username.split("\\")[-1].split("@")[0]
    domain = cfg.auth_ldap_domain
    bind = f"{domain}\\{short}" if domain and "." not in domain else (f"{short}@{domain}" if domain else username)
    try:
        conn = (connector or default_connector)(cfg.auth_ldap_server, bind, password, True)
    except ImportError:
        return None, "manca il pacchetto ldap3 (pip install ldap3)"
    except Exception:  # noqa: BLE001
        return None, "credenziali non valide o server di dominio non raggiungibile"
    try:
        base = cfg.auth_ldap_base_dn or ",".join(f"DC={p}" for p in (domain if "." in (domain or "") else "").split(".") if p)
        conn.search(base, f"(sAMAccountName={_ldap_escape(short)})", attributes=["memberOf"])
        groups: list[str] = []
        for e in conn.entries if hasattr(conn, "entries") else []:
            groups += [str(g) for g in (e.memberOf.values if hasattr(e, "memberOf") else [])]
    finally:
        try:
            conn.unbind()
        except Exception:  # noqa: BLE001
            pass
    cn = {g.split(",")[0][3:].lower() for g in groups if g[:3].upper() == "CN="}
    best = None
    for role, names in (cfg.auth_ldap_groups or {}).items():
        if role in RANK and cn & {n.lower() for n in names}:
            best = role if best is None or RANK[role] > RANK[best] else best
    best = best or (cfg.auth_ldap_default_role or None)
    return (best, "ok") if best else (None, "utente di dominio non autorizzato (nessun gruppo mappato)")


def trusted_user(cfg, headers, client_ip: str | None) -> str | None:
    h = (cfg.auth_trusted_header or "").strip()
    if not h or client_ip not in (cfg.auth_trusted_proxies or []):
        return None
    v = (headers.get(h) or "").strip()
    return v if v and _NAME.match(v) else None
