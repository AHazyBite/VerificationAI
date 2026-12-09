"""Authentication, role and CSRF checks. Every route outside PUBLIC_PATHS
declares `Depends(require(...))`; a test walks the route table to prove it."""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core import security
from app.core.db import get_db
from app.models import User, UserSession

PUBLIC_PATHS = {"/api/health", "/api/auth/login"}
VIEW = ("admin", "coordinator", "front_desk")
EDIT = ("admin", "coordinator")
ADMIN = ("admin",)
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass
class Principal:
    user: User
    session: UserSession

    @property
    def id(self) -> int:
        return self.user.id

    @property
    def practice_id(self) -> int:
        return self.user.practice_id


def _session(request: Request, db: Session) -> tuple[UserSession, User]:
    loaded = security.load_session(db, request.cookies.get(security.SESSION_COOKIE))
    if loaded is None:
        raise HTTPException(status_code=401, detail="not_authenticated")
    session, user = loaded
    if request.method not in SAFE_METHODS and not security.csrf_matches(session, request.headers.get("x-csrf-token")):
        raise HTTPException(status_code=403, detail="csrf_failed")
    db.commit()  # persist the sliding idle window
    request.state.user_id = user.id
    return session, user


def require(*roles: str):
    """Dependency: a signed-in user who passed MFA and holds one of `roles`."""
    allowed = tuple(roles)

    def dependency(request: Request, db: Session = Depends(get_db)) -> Principal:
        session, user = _session(request, db)
        if not session.mfa_passed:
            raise HTTPException(status_code=401, detail="mfa_required")
        if user.role not in allowed:
            raise HTTPException(status_code=403, detail="forbidden")
        return Principal(user, session)

    dependency.required_roles = allowed  # read by the role-coverage test
    return dependency


def pre_mfa_session(request: Request, db: Session = Depends(get_db)) -> Principal:
    """Password accepted, MFA still pending. Only the MFA endpoints use this."""
    session, user = _session(request, db)
    return Principal(user, session)


pre_mfa_session.required_roles = VIEW
