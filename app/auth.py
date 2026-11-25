"""Users, roles and sessions. Standard library only (hashlib.scrypt, secrets, hmac).

Roles: editor (is_senior = editor-in-chief, for escalations), reviewer (linked to their author record), author
(reserved; no author screens yet). Sessions are random tokens in an HttpOnly, SameSite=Strict cookie; only their
SHA-256 is stored. Authorization is enforced server-side for every /api request (see AuthMiddleware):

    /api/health, /api/auth/login                public
    /api/auth/*                                  any signed-in user
    /api/reviewer/*                              reviewers only (and only their own data, checked per endpoint)
    every other /api/*                           editors only
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.db import Store

ROLES = ("editor", "reviewer", "author")
COOKIE = "rg_session"
SESSION_HOURS = 12
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
# /me answers {"user": null} when signed out. The demo endpoints answer 404 unless RG_DEMO_MODE=1 (one-click demo
# sign-in on the login page); they never exist in a normal deployment.
PUBLIC = {"/api/health", "/api/auth/login", "/api/auth/me", "/api/auth/demo-users", "/api/auth/demo-switch"}


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(bytes.fromhex(digest)))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


_DUMMY = hash_password("not-a-real-password")  # keeps login timing similar for unknown usernames


def create_user(store: Store, username: str, password: str, role: str, name: str, author_id: str | None = None,
                is_senior: bool = False, email: str | None = None) -> str:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    if role == "reviewer" and not author_id:
        raise ValueError("a reviewer account must be linked to their author record")
    if len(password) < 8:
        raise ValueError("password must have at least 8 characters")
    uid = f"U-{secrets.token_hex(5)}"
    store.execute("INSERT INTO users(id, username, name, email, role, is_senior, author_id, password_hash, created_at) "
                  "VALUES (?,?,?,?,?,?,?,?,?)", (uid, username.lower(), name, email, role, int(is_senior),
                                                 author_id, hash_password(password), time.time()))
    return uid


def public_user(row) -> dict:
    return {"id": row["id"], "username": row["username"], "name": row["name"], "role": row["role"],
            "is_senior": bool(row["is_senior"]), "author_id": row["author_id"]}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(store: Store, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    store.execute("INSERT INTO sessions(token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                  (_token_hash(token), user_id, now, now + SESSION_HOURS * 3600))
    return token


def login(store: Store, username: str, password: str) -> tuple[str, dict]:
    row = store.one("SELECT * FROM users WHERE username = ?", ((username or "").lower(),))
    ok = verify_password(password or "", row["password_hash"] if row else _DUMMY)
    if not row or not ok:
        raise AuthError("Wrong username or password")
    return start_session(store, row["id"]), public_user(row)


def user_for_token(store: Store, token: str | None) -> dict | None:
    if not token:
        return None
    row = store.one("SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
                    "WHERE s.token_hash = ? AND s.expires_at > ?", (_token_hash(token), time.time()))
    return public_user(row) if row else None


def logout(store: Store, token: str | None) -> None:
    if token:
        store.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def set_cookie(resp, token: str, secure: bool) -> None:
    resp.set_cookie(COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True, samesite="strict", secure=secure,
                    path="/")


def required_role(path: str) -> str | None:
    """None = any signed-in user; else the role the path needs."""
    if path.startswith("/api/auth/"):
        return None
    if path.startswith("/api/reviewer/"):
        return "reviewer"
    return "editor"


class AuthMiddleware:
    """Checks the session for every /api request and enforces the role. Static files and the page are public."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/") or scope["path"] in PUBLIC:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        store: Store = request.app.state.store
        user = user_for_token(store, request.cookies.get(COOKIE))
        if user is None:
            await JSONResponse({"error": "Sign in to continue"}, status_code=401)(scope, receive, send)
            return
        need = required_role(scope["path"])
        if need and user["role"] != need:
            await JSONResponse({"error": f"This needs the {need} role"}, status_code=403)(scope, receive, send)
            return
        scope.setdefault("state", {})["user"] = user
        await self.app(scope, receive, send)


def current_user(request: Request) -> dict:
    user = request.scope.get("state", {}).get("user")
    if user is None:  # never reached behind the middleware; defensive
        raise AuthError("Sign in to continue")
    return user


def audit_actor(user: dict) -> str:
    return f"{user['username']} ({user['role']})"


__all__ = ["AuthMiddleware", "AuthError", "COOKIE", "create_user", "current_user", "login", "logout"]
