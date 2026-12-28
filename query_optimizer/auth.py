"""Optional login for the dashboard/API. Without a password the server must listen on localhost only.

* auth_password / auth_password_hash (pbkdf2$iterations$salt$hash, made by QOA.exe password) / env QOA_PASSWORD
* auth_token: static bearer token for scripts (Authorization: Bearer ...) - the browser uses the login cookie.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .config import Config
from .users import CURRENT, RANK, UserStore, allowed, ldap_authenticate

PUBLIC = ("/login", "/logout", "/api/health",
          # phone app shell: static, no data (browsers fetch the manifest and icons without the login cookie)
          "/m/manifest.webmanifest", "/m/icon.svg", "/m/icon-192.png", "/m/icon-512.png", "/m/sw.js", "/m/ca.crt")
LOGIN_HTML = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Accesso - Query Optimizer</title><style>body{font-family:system-ui,sans-serif;background:#0f1419;color:#e6e9ee;display:grid;place-items:center;height:100vh;margin:0}
form{background:#1a212b;padding:28px 32px;border-radius:10px;min-width:280px;box-shadow:0 4px 24px #0006}h1{font-size:18px;margin:0 0 16px}
input,button{width:100%;padding:9px;border-radius:6px;border:1px solid #334;background:#0f1419;color:inherit;box-sizing:border-box;margin-top:8px}
button{background:#3b82f6;border:0;color:#fff;cursor:pointer}.e{color:#f87171;font-size:13px;margin-top:8px}</style>
<meta name=theme-color content="#0f1419"><link rel=manifest href="/m/manifest.webmanifest">
<form method=post action=/login onsubmit="this.action='/login'+location.hash"><input type=hidden name=next value="__NEXT__"><h1>Query Optimizer &amp; Analyzer</h1><input name=username placeholder="Utente (vuoto = password condivisa)" autocomplete=username><input type=password name=password placeholder=Password autofocus required>
<button>Accedi</button>__ERR__</form>"""


def hash_password(pw: str, iterations: int = 200_000) -> str:
    salt = os.urandom(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, iterations)
    return f"pbkdf2${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def _check_hash(pw: str, stored: str) -> bool:
    try:
        _, it, salt, h = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt), int(it))
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:  # noqa: BLE001
        return False


class Auth:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.reload()
        self._fails: dict[str, list[float]] = {}
        f = Path(cfg.db_path).parent / "auth_secret"
        f.parent.mkdir(parents=True, exist_ok=True)
        if not f.exists():
            f.write_text(secrets.token_hex(32))
            try:
                f.chmod(0o600)
            except OSError:
                pass
        self.secret = f.read_text().strip().encode()

    def reload(self) -> None:
        """Re-read credentials from the (live) config: used after the settings window changes them."""
        cfg = self.cfg
        self.password = cfg.auth_password or os.environ.get("QOA_PASSWORD", "")
        self.hash = cfg.auth_password_hash
        self.token = cfg.auth_token or os.environ.get("QOA_TOKEN", "")
        self._extra = bool(cfg.auth_ldap_server or cfg.auth_trusted_header)
        try:
            self._extra = self._extra or (self.users is not None and self.users.count() > 0)
        except Exception:  # noqa: BLE001
            pass
        self.enabled = bool(self.password or self.hash or self.token or self._extra)

    users = None   # UserStore, attached by install()

    @staticmethod
    def is_loopback(host: str) -> bool:
        return host in ("127.0.0.1", "localhost", "::1")

    def verify_password(self, pw: str) -> bool:
        ok = False
        if self.password:
            ok = hmac.compare_digest(pw.encode(), self.password.encode())
        if not ok and self.hash:
            ok = _check_hash(pw, self.hash)
        return ok

    def session_seconds(self, mobile: bool = False) -> int:
        if mobile:
            return max(1, int(self.cfg.auth_mobile_session_days or 30)) * 86400
        return int(self.cfg.auth_session_hours * 3600)

    def make_cookie(self, user: str | None = None, role: str = "admin", mobile: bool = False) -> str:
        exp = str(int(time.time() + self.session_seconds(mobile)))
        if user is None:      # shared password: legacy format, administrator
            return f"{exp}.{hmac.new(self.secret, exp.encode(), hashlib.sha256).hexdigest()}"
        body = f"{exp}|{user}|{role}"
        return f"{body}.{hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()}"

    def session(self, c: str | None) -> tuple[str, str] | None:
        """(user, role) of a valid cookie. Legacy cookies are the shared password (administrator)."""
        try:
            body, sig = (c or "").rsplit(".", 1)
            if not hmac.compare_digest(sig, hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()):
                return None
            if "|" not in body:
                return ("shared", "admin") if int(body) > time.time() else None
            exp, user, role = body.split("|")
            if int(exp) <= time.time() or role not in RANK:
                return None
            if self.users is not None:      # a user removed/disabled loses access at once, and a role change applies at once
                u = self.users.get(user)
                if u is not None and (u["disabled"] or u["role"] != role):
                    return None if u["disabled"] else (user, u["role"])
                if u is None and user not in ("token",) and not user.startswith("sso:"):
                    return None
            return user, role
        except Exception:  # noqa: BLE001
            return None

    def valid_cookie(self, c: str | None) -> bool:
        try:
            exp, sig = (c or "").split(".")
            return int(exp) > time.time() and hmac.compare_digest(sig, hmac.new(self.secret, exp.encode(), hashlib.sha256).hexdigest())
        except Exception:  # noqa: BLE001
            return False

    def locked(self, ip: str) -> bool:
        now = time.time()
        self._fails[ip] = [t for t in self._fails.get(ip, []) if now - t < 60]
        return len(self._fails[ip]) >= 5

    def request_ok(self, req: Request) -> bool:
        return self.identify(req) is not None

    def identify(self, req: Request) -> tuple[str, str] | None:
        """(user, role) of the request: session cookie, script token, or the trusted SSO header of a trusted proxy."""
        s = self.session(req.cookies.get("qoa_session"))
        if s:
            return s
        h = req.headers.get("authorization", "")
        if self.token and h.startswith("Bearer ") and hmac.compare_digest(h[7:], self.token):
            return "token", (self.cfg.auth_token_role if self.cfg.auth_token_role in RANK else "operator")
        from . import users as U
        name = U.trusted_user(self.cfg, req.headers, req.client.host if req.client else None)
        if name:
            u = self.users.get(name) if self.users is not None else None
            if u and u["disabled"]:
                return None
            role = u["role"] if u else (self.cfg.auth_trusted_default_role if self.cfg.auth_trusted_default_role in RANK else "viewer")
            if self.users is not None and not u:
                try:
                    self.users.touch_external(name, role, "windows")
                except Exception:  # noqa: BLE001
                    pass
            return name, role
        return None


def install(app: FastAPI, cfg: Config) -> Auth:
    auth = Auth(cfg)
    auth.users = UserStore(app.state.db) if getattr(app.state, "db", None) is not None else None
    auth.reload()
    if not auth.enabled and not Auth.is_loopback(cfg.host):
        raise RuntimeError(f"host={cfg.host} exposes the dashboard (including KILL) on the network: set auth_password "
                           f"(or auth_password_hash via QOA.exe password) or use host 127.0.0.1")
    app.state.auth = auth

    @app.get("/api/health", include_in_schema=False)
    def health():
        c = app.state.collector
        from . import __version__
        from .config import ROOT
        import hashlib as _h
        return {"ok": True, "version": __version__, "instance": _h.sha1(str(ROOT).encode()).hexdigest()[:8],
                "collector_age_sec": (time.time() - c.last_ok) if c.last_ok else None,
                "browser_seen_sec": round(time.time() - app.state.browser_seen, 1) if getattr(app.state, "browser_seen", None) else None}

    def _safe_next(n: str | None) -> str:
        """Only local paths: never redirect to another site after the login."""
        n = (n or "").strip()
        return n if n.startswith("/") and not n.startswith("//") and "\\" not in n and len(n) < 300 else "/"

    def _page(err: str = "", nxt: str = "/") -> str:
        import html as _html
        return LOGIN_HTML.replace("__ERR__", err).replace("__NEXT__", _html.escape(_safe_next(nxt), quote=True))

    @app.get("/login", include_in_schema=False)
    def login_page(next: str = "/"):
        return HTMLResponse(_page("", next))

    @app.post("/login", include_in_schema=False)
    async def login(request: Request):
        ip = request.client.host if request.client else "?"
        form = (await request.body()).decode()
        from urllib.parse import parse_qs
        q = parse_qs(form)
        nxt = _safe_next(q.get("next", ["/"])[0])
        if auth.locked(ip):
            return HTMLResponse(_page('<div class=e>Troppi tentativi, riprova tra un minuto.</div>', nxt), status_code=429)
        pw = q.get("password", [""])[0]
        uname = q.get("username", [""])[0].strip()
        who, role = None, None
        if not uname:
            if auth.verify_password(pw):
                who, role = None, "admin"
        else:
            role = auth.users.verify(uname, pw) if auth.users is not None else None
            if role:
                who = auth.users.get(uname)["username"]
            elif cfg.auth_ldap_server:
                role, why = ldap_authenticate(cfg, uname, pw)
                if role:
                    who = uname.split("\\")[-1].split("@")[0].lower()
                    ex = auth.users.get(who) if auth.users is not None else None
                    if ex and ex["disabled"]:
                        role = None
                    elif ex and ex["source"] != "windows":
                        role = None       # a local user with the same name must not be taken over by a domain account
                    elif auth.users is not None and role:
                        role = ex["role"] if ex else role
                        auth.users.touch_external(who, role, "windows")
        if not role:
            auth._fails.setdefault(ip, []).append(time.time())
            app.state.db.audit("dashboard", "login_failed", None, {"ip": ip, "user": uname or None})
            return HTMLResponse(_page('<div class=e>Credenziali errate.</div>', nxt), status_code=401)
        if who:
            app.state.db.audit(who, "login", None, {"ip": ip})
        mobile = nxt == "/m" or nxt.startswith("/m/")
        r = RedirectResponse(nxt, status_code=303)
        r.set_cookie("qoa_session", auth.make_cookie(who, role, mobile=mobile) if who else auth.make_cookie(mobile=mobile),
                     max_age=auth.session_seconds(mobile), httponly=True, samesite="strict", secure=request.url.scheme == "https")
        return r

    @app.get("/logout", include_in_schema=False)
    def logout():
        r = RedirectResponse("/login", status_code=303)
        r.delete_cookie("qoa_session")
        return r

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and "Mozilla" in request.headers.get("user-agent", "") and "/m/" not in request.headers.get("referer", ""):
            app.state.browser_seen = time.time()     # v9.3: una scheda della dashboard è aperta (la tray non ne apre un'altra)
        if not auth.enabled:
            request.state.user, request.state.role = None, "admin"
            return await call_next(request)
        if path in PUBLIC:
            return await call_next(request)
        who = auth.identify(request)
        if who is None:
            if path.startswith("/api/") or path == "/sw.js":
                return JSONResponse({"detail": "authentication required"}, status_code=401)
            from urllib.parse import quote
            return RedirectResponse("/login" + (f"?next={quote(path)}" if path not in ("/", "/login") else ""), status_code=303)
        if not allowed(who[1], request.method, path):
            return JSONResponse({"detail": f"Operazione non consentita al ruolo «{who[1]}» (serve {__import__('query_optimizer.users', fromlist=['x']).required_role(request.method, path)})."}, status_code=403)
        request.state.user, request.state.role = who
        tok = CURRENT.set(who[0] if who[0] not in ("shared",) else "dashboard")
        try:
            return await call_next(request)
        finally:
            CURRENT.reset(tok)

    @app.get("/api/me")
    def me(request: Request):
        return {"user": getattr(request.state, "user", None), "role": getattr(request.state, "role", "admin"), "auth": auth.enabled,
                "ldap": bool(cfg.auth_ldap_server), "sso": bool(cfg.auth_trusted_header)}

    @app.get("/api/users")
    def users_list():
        return {"users": auth.users.list(), "roles": list(RANK), "ldap": bool(cfg.auth_ldap_server), "sso": bool(cfg.auth_trusted_header)}

    @app.post("/api/users")
    async def users_add(request: Request):
        b = await request.json()
        try:
            auth.users.add(str(b.get("username") or ""), str(b.get("role") or "viewer"), b.get("password"), "local" if b.get("password") else "windows")
        except ValueError as e:
            from fastapi import HTTPException
            raise HTTPException(400, str(e))
        auth.reload()
        app.state.db.audit("dashboard", "user_added", None, {"user": b.get("username"), "role": b.get("role")})
        return {"ok": True}

    @app.put("/api/users/{username}")
    async def users_update(username: str, request: Request):
        from fastapi import HTTPException
        b = await request.json()
        me_ = getattr(request.state, "user", None)
        if (username.lower() == (me_ or "").lower()) and (b.get("disabled") or (b.get("role") and b["role"] != "admin")):
            raise HTTPException(400, "Non puoi togliere a te stesso l'accesso o il ruolo di amministratore.")
        try:
            auth.users.update(username, b.get("role"), b.get("disabled"), b.get("password"))
        except KeyError:
            raise HTTPException(404, "utente non trovato")
        except ValueError as e:
            raise HTTPException(400, str(e))
        auth.reload()
        app.state.db.audit("dashboard", "user_updated", None, {"user": username, **{k: v for k, v in b.items() if k != "password"}, "password": bool(b.get("password"))})
        return {"ok": True}

    @app.delete("/api/users/{username}")
    def users_delete(username: str, request: Request):
        from fastapi import HTTPException
        if username.lower() == (getattr(request.state, "user", None) or "").lower():
            raise HTTPException(400, "Non puoi eliminare te stesso.")
        auth.users.delete(username)
        auth.reload()
        app.state.db.audit("dashboard", "user_deleted", None, {"user": username})
        return {"ok": True}

    @app.post("/api/me/password")
    async def me_password(request: Request):
        from fastapi import HTTPException
        b = await request.json()
        u = getattr(request.state, "user", None)
        row = auth.users.get(u) if (u and auth.users is not None) else None
        if not row or row["source"] != "local":
            raise HTTPException(400, "La password si cambia solo per gli utenti locali.")
        if not auth.users.verify(u, str(b.get("current") or "")):
            raise HTTPException(403, "Password attuale errata.")
        try:
            auth.users.update(u, password=str(b.get("new") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e))
        app.state.db.audit("dashboard", "password_changed", None, {"user": u})
        return {"ok": True}

    return auth
