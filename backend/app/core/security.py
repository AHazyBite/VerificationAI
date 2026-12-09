"""Passwords (argon2id), TOTP MFA, server-side sessions, lockout."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import User, UserSession

_hasher = PasswordHasher()  # argon2id
# Verified against when the email is unknown, so timing does not reveal accounts.
_DUMMY_HASH = _hasher.hash("not-a-real-password")

ROLES = ("admin", "coordinator", "front_desk")
SESSION_COOKIE = "sid"
CSRF_COOKIE = "csrf"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, stored: str | None) -> bool:
    try:
        return _hasher.verify(stored or _DUMMY_HASH, password) and stored is not None
    except (VerificationError, InvalidHashError):
        return False


def validate_password(password: str) -> str | None:
    if len(password) < 12:
        return "Password must be at least 12 characters."
    if password.lower() in ("password1234", "123456789012"):
        return "Password is too common."
    return None


# --- lockout -----------------------------------------------------------------
def is_locked(user: User) -> bool:
    return user.locked_until is not None and user.locked_until > _now()


def register_failure(user: User) -> None:
    settings = get_settings()
    user.failed_attempts = (user.failed_attempts or 0) + 1
    if user.failed_attempts >= settings.lockout_threshold:
        user.locked_until = _now() + timedelta(minutes=settings.lockout_minutes)
        user.failed_attempts = 0


def register_success(user: User) -> None:
    user.failed_attempts, user.locked_until = 0, None


# --- TOTP --------------------------------------------------------------------
def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_uri(user: User, secret: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name="Leesburg Verify")


def verify_totp(secret: str | None, code: str) -> bool:
    if not secret or not code or not code.strip().isdigit():
        return False
    return pyotp.TOTP(secret).verify(code.strip(), valid_window=1)


# --- sessions ----------------------------------------------------------------
def _token_hash(token: str) -> str:
    key = get_settings().resolved_session_secret().encode()
    return hmac.new(key, token.encode(), hashlib.sha256).hexdigest()


def create_session(db: Session, user: User) -> tuple[str, UserSession]:
    token = secrets.token_urlsafe(32)
    session = UserSession(token_hash=_token_hash(token), user_id=user.id,
                          csrf_token=secrets.token_urlsafe(32), mfa_passed=False)
    db.add(session)
    db.flush()
    return token, session


def load_session(db: Session, token: str | None) -> tuple[UserSession, User] | None:
    """Returns the session if it is still valid, and slides the idle window."""
    if not token:
        return None
    settings = get_settings()
    session = db.scalars(select(UserSession).where(UserSession.token_hash == _token_hash(token))).first()
    if session is None:
        return None
    now = _now()
    idle_expired = session.last_seen_at < now - timedelta(minutes=settings.session_idle_minutes)
    too_old = session.created_at < now - timedelta(hours=settings.session_absolute_hours)
    if idle_expired or too_old:
        db.delete(session)
        db.commit()
        return None
    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        return None
    session.last_seen_at = now
    return session, user


def end_session(db: Session, session: UserSession) -> None:
    db.delete(session)


def end_all_sessions(db: Session, user_id: int) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user_id))


def csrf_matches(session: UserSession, header_value: str | None) -> bool:
    return bool(header_value) and hmac.compare_digest(session.csrf_token, header_value)
