from __future__ import annotations

import hashlib
import secrets
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from sqlmodel import Session, select

from app.domain.models import AdminSession, AdminUser, AuditEvent

SESSION_COOKIE_NAME = "dealpilot_session"
CSRF_COOKIE_NAME = "dealpilot_csrf"
GUEST_LOGIN = "guest"
SESSION_TTL = timedelta(hours=12)

_hasher = PasswordHasher()


def hash_password(plain_password: str) -> str:
    if len(plain_password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    return _hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class LoginRateLimiter:
    """In-memory sliding-window login failure limiter."""

    def __init__(self, *, max_attempts: int = 5, window_seconds: int = 300) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _prune(self, key: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        recent = [ts for ts in self._failures[key] if ts > cutoff]
        self._failures[key] = recent
        return recent

    def is_blocked(self, key: str) -> bool:
        return len(self._prune(key, time.monotonic())) >= self.max_attempts

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        self._prune(key, now)
        self._failures[key].append(now)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


login_rate_limiter = LoginRateLimiter()


@dataclass(frozen=True)
class AuthContext:
    user: AdminUser
    session: AdminSession


def create_admin_user(session: Session, *, login: str, password: str) -> AdminUser:
    clean_login = login.strip()
    if not clean_login:
        raise ValueError("Admin login cannot be empty.")
    existing = session.exec(select(AdminUser).where(AdminUser.login == clean_login)).first()
    pw_hash = hash_password(password)
    now = datetime.now(UTC)
    if existing is not None:
        existing.password_hash = pw_hash
        existing.active = True
        existing.updated_at = now
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return existing

    user = AdminUser(
        login=clean_login,
        password_hash=pw_hash,
        active=True,
        created_at=now,
        updated_at=now,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def get_or_create_guest_user(session: Session) -> AdminUser:
    existing = session.exec(select(AdminUser).where(AdminUser.login == GUEST_LOGIN)).first()
    if existing is not None:
        return existing
    return create_admin_user(session, login=GUEST_LOGIN, password=secrets.token_urlsafe(32))


def issue_session(session: Session, user: AdminUser) -> tuple[str, str, AdminSession]:
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    now = datetime.now(UTC)
    row = AdminSession(
        token_hash=hash_session_token(raw_token),
        user_id=user.id,
        csrf_token=csrf_token,
        expires_at=now + SESSION_TTL,
        created_at=now,
    )
    session.add(row)
    session.add(
        AuditEvent(
            actor=user.login,
            action="auth.login",
            entity_id=user.id,
            result="OK",
            at=now,
            sanitized_detail="Admin session issued",
        )
    )
    session.commit()
    session.refresh(row)
    return raw_token, csrf_token, row


def resolve_session(session: Session, raw_token: str | None) -> AuthContext | None:
    if not raw_token:
        return None
    token_hash = hash_session_token(raw_token)
    row = session.exec(select(AdminSession).where(AdminSession.token_hash == token_hash)).first()
    if row is None or row.revoked_at is not None:
        return None
    if ensure_utc(row.expires_at) <= datetime.now(UTC):
        return None
    user = session.get(AdminUser, row.user_id)
    if user is None or not user.active:
        return None
    return AuthContext(user=user, session=row)


def revoke_session(session: Session, auth_ctx: AuthContext) -> None:
    now = datetime.now(UTC)
    auth_ctx.session.revoked_at = now
    session.add(auth_ctx.session)
    session.add(
        AuditEvent(
            actor=auth_ctx.user.login,
            action="auth.logout",
            entity_id=auth_ctx.user.id,
            result="OK",
            at=now,
            sanitized_detail="Admin session revoked",
        )
    )
    session.commit()
