"""
Authentication and authorisation. Every API route is closed unless RULES says who may call it.

Who calls
  * a person: username and password (scrypt), then a session cookie (HttpOnly, SameSite=Strict). State-changing requests must also carry
    the session's CSRF token in X-CSRF-Token.
  * an integration client: `Authorization: Bearer <API key>`, limited to the key's scopes and to the documents that client uploaded.

Accounts and keys are made on the server with scripts/manage_access.py; there is no HTTP endpoint that creates them.

One organisation: administrators, operators and reviewers see every document. Separating several customers' documents from each other's
staff is not modelled; only integration clients are isolated.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import delete, select

from app import config
from app.db import SessionLocal
from app.models.auth import ApiKeyRecord, SessionRecord, UserRecord
from app.modules import audit

log = logging.getLogger(__name__)
router = APIRouter()

SESSION_COOKIE = "idp_session"
CSRF_HEADER = "x-csrf-token"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# ------------------------------------------------------------------------------------------------ permissions

PERMISSIONS = frozenset({"upload", "documents:read", "export", "queue:read", "review", "templates:read", "templates:write", "delete", "admin"})
INTEGRATION_SCOPES = frozenset({"upload", "documents:read", "export"})  # everything an API key can be given
ROLES: dict[str, frozenset[str]] = {
    "admin": PERMISSIONS,
    "operator": frozenset({"upload", "documents:read", "export", "queue:read", "templates:read"}),
    "reviewer": frozenset({"documents:read", "export", "queue:read", "review", "templates:read"}),
}

PUBLIC = None  # no sign-in needed
SIGNED_IN = "signed_in"  # any signed-in caller
# (method, route path) -> the permission it needs. A route that is not listed is refused to everyone.
RULES: dict[tuple[str, str], Optional[str]] = {
    ("GET", "/health"): PUBLIC,
    ("POST", "/auth/login"): PUBLIC,
    ("POST", "/auth/logout"): SIGNED_IN,
    ("GET", "/auth/me"): SIGNED_IN,
    ("POST", "/ingest"): "upload",
    ("POST", "/documents/process"): "upload",
    ("POST", "/documents/batch"): "upload",
    ("GET", "/documents/batch"): "documents:read",
    ("GET", "/documents/batch/{batch_id}/status"): "documents:read",
    ("GET", "/documents/batch/{batch_id}/export"): "export",
    # Version 1 of the integration API (app/modules/client_api.py): the same permissions as the batch routes it wraps.
    ("POST", "/api/v1/awbs"): "upload",
    ("GET", "/api/v1/awbs/{awb_id}"): "documents:read",
    ("GET", "/api/v1/awbs/{awb_id}/result"): "export",
    ("GET", "/results"): "documents:read",
    ("GET", "/results/{result_id}"): "documents:read",
    ("GET", "/results/{result_id}/page"): "documents:read",
    ("GET", "/results/{result_id}/image"): "documents:read",
    ("GET", "/results/{result_id}/original"): "documents:read",
    ("GET", "/results/{result_id}/locate"): "documents:read",
    ("PATCH", "/results/{result_id}/fields/{field_id}"): "review",
    ("GET", "/review"): "queue:read",
    ("GET", "/review/groups"): "queue:read",
    ("GET", "/review/evidence"): "queue:read",
    ("GET", "/review/agreed"): "queue:read",
    ("PATCH", "/review/{queue_id}"): "review",
    ("POST", "/review/bulk"): "review",
    ("POST", "/review/bulk-correct"): "review",
    ("POST", "/review/accept-agreed"): "review",
    ("GET", "/audit"): "admin",
    ("POST", "/review/field-review"): "admin",
    ("POST", "/review/new-template-needed"): "admin",
    ("POST", "/review/clear"): "delete",
    ("POST", "/documents/history/clear"): "delete",
    ("GET", "/templates"): "templates:read",
    ("GET", "/templates/{doc_type}"): "templates:read",
    ("GET", "/templates/{doc_type}/versions"): "templates:read",
    ("GET", "/templates/{doc_type}/versions/{version}"): "templates:read",
    ("POST", "/templates"): "templates:write",
    ("POST", "/templates/suggest-checks"): "templates:write",
    ("POST", "/templates/test-check"): "templates:write",
    ("POST", "/templates/test-assign"): "templates:write",
}


@dataclass(frozen=True)
class Principal:
    kind: str  # "user" | "client" | "anonymous" (authentication switched off)
    name: str
    role: str
    permissions: frozenset[str]
    csrf_token: str = ""

    @property
    def owner(self) -> str:
        """Recorded on everything this caller uploads."""
        return f"{self.kind}:{self.name}"

    @property
    def only_own(self) -> Optional[str]:
        """The owner whose documents are all this caller may see; None = every document (staff)."""
        return self.owner if self.kind == "client" else None

    def may_see(self, record_owner: Optional[str]) -> bool:
        return self.only_own is None or record_owner == self.only_own


ANONYMOUS = Principal("anonymous", "auth-disabled", "admin", PERMISSIONS)

# ------------------------------------------------------------------------------------------------ secrets

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        return hmac.compare_digest(_scrypt(password, base64.b64decode(salt), int(n), int(r), int(p)), base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


_UNKNOWN_USER_HASH = hash_password(secrets.token_urlsafe(24))  # checked for a name that does not exist, so timing does not tell which names do


def token_hash(token: str) -> str:
    """Session tokens and API keys are 256 random bits, so a plain SHA-256 is enough to store them."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------------------------------------ accounts (used by scripts/manage_access.py)


def create_user(username: str, password: str, role: str, actor: str = audit.SYSTEM) -> int:
    username = username.strip().lower()
    if not username:
        raise ValueError("a username is required")
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(sorted(ROLES))}")
    if len(password) < config.PASSWORD_MIN_LENGTH:
        raise ValueError(f"the password must be at least {config.PASSWORD_MIN_LENGTH} characters")
    with SessionLocal() as session:
        if session.scalar(select(UserRecord.id).where(UserRecord.username == username)):
            raise ValueError(f"user {username!r} already exists")
        user = UserRecord(username=username, password_hash=hash_password(password), role=role, is_active=True, failed_logins=0, created_at=_now())
        session.add(user)
        audit.record(session, "admin.user_created", actor, user=username, role=role)
        session.commit()
        return user.id


def set_user_active(username: str, active: bool, actor: str = audit.SYSTEM) -> None:
    with SessionLocal() as session:
        user = session.scalar(select(UserRecord).where(UserRecord.username == username.strip().lower()))
        if user is None:
            raise ValueError(f"no user {username!r}")
        user.is_active, user.failed_logins, user.locked_until = active, 0, None
        if not active:
            session.execute(delete(SessionRecord).where(SessionRecord.user_id == user.id))
        audit.record(session, "admin.user_enabled" if active else "admin.user_disabled", actor, user=user.username)
        session.commit()


def set_password(username: str, password: str, actor: str = audit.SYSTEM) -> None:
    """Also signs the user out everywhere."""
    if len(password) < config.PASSWORD_MIN_LENGTH:
        raise ValueError(f"the password must be at least {config.PASSWORD_MIN_LENGTH} characters")
    with SessionLocal() as session:
        user = session.scalar(select(UserRecord).where(UserRecord.username == username.strip().lower()))
        if user is None:
            raise ValueError(f"no user {username!r}")
        user.password_hash, user.failed_logins, user.locked_until = hash_password(password), 0, None
        session.execute(delete(SessionRecord).where(SessionRecord.user_id == user.id))
        audit.record(session, "admin.password_set", actor, user=user.username)
        session.commit()


def create_api_key(client: str, scopes: list[str], days: Optional[int] = None, actor: str = audit.SYSTEM) -> tuple[int, str]:
    """(key id, the key). The key is returned once and never stored."""
    client = client.strip().lower()
    if not client:
        raise ValueError("a client name is required")
    unknown = set(scopes) - INTEGRATION_SCOPES
    if unknown or not scopes:
        raise ValueError(f"scopes must be some of {', '.join(sorted(INTEGRATION_SCOPES))}")
    key = "idp_" + secrets.token_urlsafe(32)
    with SessionLocal() as session:
        row = ApiKeyRecord(client=client, key_hash=token_hash(key), scopes=sorted(set(scopes)), created_at=_now(),
                           expires_at=_now() + timedelta(days=days) if days else None)
        session.add(row)
        session.flush()
        audit.record(session, "admin.key_created", actor, key_id=row.id, client=client, scopes=row.scopes, days=days)
        session.commit()
        return row.id, key


def revoke_api_key(key_id: int, actor: str = audit.SYSTEM) -> None:
    with SessionLocal() as session:
        row = session.get(ApiKeyRecord, key_id)
        if row is None:
            raise ValueError(f"no API key {key_id}")
        row.revoked_at = row.revoked_at or _now()
        audit.record(session, "admin.key_revoked", actor, key_id=row.id, client=row.client)
        session.commit()


# ------------------------------------------------------------------------------------------------ who is calling


def _from_api_key(key: str) -> Optional[Principal]:
    with SessionLocal() as session:
        row = session.scalar(select(ApiKeyRecord).where(ApiKeyRecord.key_hash == token_hash(key)))
        if row is None or row.revoked_at is not None or (row.expires_at is not None and row.expires_at <= _now()):
            return None
        row.last_used_at = _now()
        principal = Principal("client", row.client, "integration", frozenset(row.scopes) & INTEGRATION_SCOPES)
        session.commit()
        return principal


def _from_session(token: str) -> Optional[Principal]:
    with SessionLocal() as session:
        row = session.get(SessionRecord, token_hash(token))
        if row is None:
            return None
        now = _now()
        user = session.get(UserRecord, row.user_id)
        if row.expires_at <= now or now - row.last_seen_at > timedelta(minutes=config.SESSION_IDLE_MINUTES) or user is None or not user.is_active:
            session.delete(row)
            session.commit()
            return None
        if now - row.last_seen_at > timedelta(seconds=60):  # not a write on every request
            row.last_seen_at = now
        principal = Principal("user", user.username, user.role, ROLES.get(user.role, frozenset()), csrf_token=row.csrf_token)
        session.commit()
        return principal


def _bearer(request: Request) -> Optional[str]:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    return key.strip() if scheme.lower() == "bearer" and key.strip() else None


def has_credentials(request: Request) -> bool:
    return bool(_bearer(request) or request.cookies.get(SESSION_COOKIE))


def authorise(request: Request) -> None:
    """The one gate, applied to every route (app/main.py). Leaves the caller on request.state.principal."""
    route = request.scope.get("route")
    rule_key = (request.method, getattr(route, "path", ""))
    if not config.AUTH_ENABLED:
        request.state.principal = ANONYMOUS
        return
    if rule_key not in RULES:
        raise HTTPException(status_code=403, detail="This route has no access rule.")
    need = RULES[rule_key]
    if need is PUBLIC:
        return
    key = _bearer(request)
    if key is not None:
        principal = _from_api_key(key)
    else:
        token = request.cookies.get(SESSION_COOKIE)
        principal = _from_session(token) if token else None
    if principal is None:
        raise HTTPException(status_code=401, detail="Sign in, or send a valid API key.")
    if principal.kind == "user" and request.method in UNSAFE_METHODS:
        if not hmac.compare_digest(request.headers.get(CSRF_HEADER, ""), principal.csrf_token):
            raise HTTPException(status_code=403, detail="Missing or wrong CSRF token. Reload the page and sign in again.")
    if need != SIGNED_IN and need not in principal.permissions:
        log.warning("refused: %s (%s) may not %s %s", principal.owner, principal.role, *rule_key)
        audit.record_now("access.refused", principal.owner, method=rule_key[0], route=rule_key[1])
        raise HTTPException(status_code=403, detail="Your role does not allow this.")
    request.state.principal = principal


def caller(request: Request) -> Principal:
    """Endpoint dependency: who authorise() let in."""
    return getattr(request.state, "principal", ANONYMOUS)


def require_visible(principal: Principal, record_owner: Optional[str], what: str) -> None:
    """404, not 403, for another client's document: its existence is not confirmed."""
    if not principal.may_see(record_owner):
        raise HTTPException(status_code=404, detail=f"No {what} found")


# ------------------------------------------------------------------------------------------------ sign-in


class LoginRequest(BaseModel):
    username: str
    password: str


class Me(BaseModel):
    username: str
    role: str
    permissions: list[str]
    csrf_token: str = ""
    auth_enabled: bool = True


def _me(principal: Principal) -> Me:
    return Me(username=principal.name, role=principal.role, permissions=sorted(principal.permissions), csrf_token=principal.csrf_token,
              auth_enabled=config.AUTH_ENABLED)


_REFUSED = "Wrong username or password, or the account is locked."


@router.post("/auth/login", response_model=Me)
def login(body: LoginRequest, response: Response) -> Me:
    username = body.username.strip().lower()
    now = _now()
    with SessionLocal() as session:
        user = session.scalar(select(UserRecord).where(UserRecord.username == username).with_for_update())
        locked = user is not None and user.locked_until is not None and user.locked_until > now
        right = verify_password(body.password, user.password_hash if user else _UNKNOWN_USER_HASH)
        if user is None or locked or not right or not user.is_active:
            if user is not None and not locked and not right:
                user.failed_logins += 1
                if user.failed_logins >= config.LOGIN_MAX_FAILURES:
                    user.locked_until, user.failed_logins = now + timedelta(minutes=config.LOGIN_LOCK_MINUTES), 0
            # A name that matches no account is not stored: people type passwords into that box.
            audit.record(session, "auth.refused", f"user:{user.username}" if user else "user:?", locked=bool(user and user.locked_until))
            session.commit()
            log.warning("sign-in refused for user id %s", user.id if user else "unknown")
            raise HTTPException(status_code=401, detail=_REFUSED)
        user.failed_logins, user.locked_until = 0, None
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        session.execute(delete(SessionRecord).where(SessionRecord.expires_at <= now))
        session.add(SessionRecord(token_hash=token_hash(token), user_id=user.id, csrf_token=csrf, created_at=now, last_seen_at=now,
                                  expires_at=now + timedelta(hours=config.SESSION_HOURS)))
        principal = Principal("user", user.username, user.role, ROLES.get(user.role, frozenset()), csrf_token=csrf)
        audit.record(session, "auth.login", principal.owner)
        session.commit()
    response.set_cookie(SESSION_COOKIE, token, max_age=config.SESSION_HOURS * 3600, httponly=True, secure=config.SESSION_COOKIE_SECURE, samesite="strict", path="/")
    return _me(principal)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with SessionLocal() as session:
            session.execute(delete(SessionRecord).where(SessionRecord.token_hash == token_hash(token)))
            audit.record(session, "auth.logout", caller(request).owner)
            session.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/auth/me", response_model=Me)
def me(request: Request) -> Me:
    return _me(caller(request))
