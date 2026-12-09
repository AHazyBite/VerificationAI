from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import VIEW, Principal, pre_mfa_session, require
from app.core import audit, security
from app.core.db import get_db
from app.core.logging import log_event
from app.models import User

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger("auth")


class LoginBody(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class CodeBody(BaseModel):
    code: str = Field(max_length=10)


def _set_cookies(response: Response, token: str, csrf: str) -> None:
    common = dict(secure=True, samesite="strict", path="/")
    response.set_cookie(security.SESSION_COOKIE, token, httponly=True, **common)
    # Readable by our own JavaScript so it can echo it in X-CSRF-Token.
    response.set_cookie(security.CSRF_COOKIE, csrf, httponly=False, **common)


def _clear_cookies(response: Response) -> None:
    for name in (security.SESSION_COOKIE, security.CSRF_COOKIE):
        response.delete_cookie(name, path="/", secure=True, samesite="strict")


@router.post("/login")
def login(body: LoginBody, response: Response, db: Session = Depends(get_db)) -> dict:
    user = db.scalars(select(User).where(User.email == body.email.strip().lower())).first()
    if user is not None and security.is_locked(user):
        audit.record(db, "failed_login", user_id=user.id, practice_id=user.practice_id, detail={"reason": "locked"})
        db.commit()
        raise HTTPException(status_code=423, detail="account_locked")
    ok = security.verify_password(body.password, user.password_hash if user else None)
    if not ok or user is None or not user.is_active:
        if user is not None:
            security.register_failure(user)
        audit.record(db, "failed_login", user_id=user.id if user else None,
                     practice_id=user.practice_id if user else None, detail={"reason": "bad_credentials"})
        db.commit()
        log_event(logger, "login_failed", level=logging.WARNING, user_id=user.id if user else None)
        raise HTTPException(status_code=401, detail="invalid_credentials")

    token, session = security.create_session(db, user)
    _set_cookies(response, token, session.csrf_token)
    if user.totp_confirmed and user.totp_secret:
        db.commit()
        return {"mfa": "verify"}
    # First sign-in: enroll an authenticator app before anything else works.
    secret = security.new_totp_secret()
    user.totp_secret, user.totp_confirmed = secret, False
    db.commit()
    return {"mfa": "enroll", "secret": secret, "otpauth_uri": security.totp_uri(user, secret)}


@router.post("/mfa")
def mfa(body: CodeBody, principal: Principal = Depends(pre_mfa_session), db: Session = Depends(get_db)) -> dict:
    user = db.get(User, principal.id)
    if security.is_locked(user):
        raise HTTPException(status_code=423, detail="account_locked")
    if not security.verify_totp(user.totp_secret, body.code):
        security.register_failure(user)
        audit.record(db, "failed_login", user_id=user.id, practice_id=user.practice_id, detail={"reason": "bad_mfa_code"})
        db.commit()
        raise HTTPException(status_code=401, detail="invalid_code")
    if not user.totp_confirmed:
        user.totp_confirmed = True
        audit.record(db, "mfa_enrolled", user_id=user.id, practice_id=user.practice_id)
    security.register_success(user)
    session = db.merge(principal.session)
    session.mfa_passed = True
    audit.record(db, "login", user_id=user.id, practice_id=user.practice_id)
    db.commit()
    log_event(logger, "login", user_id=user.id)
    return {"ok": True}


@router.post("/logout")
def logout(response: Response, principal: Principal = Depends(pre_mfa_session), db: Session = Depends(get_db)) -> dict:
    security.end_session(db, db.merge(principal.session))
    audit.record(db, "logout", user_id=principal.id, practice_id=principal.practice_id)
    db.commit()
    _clear_cookies(response)
    return {"ok": True}


@router.get("/me")
def me(request: Request, principal: Principal = Depends(require(*VIEW))) -> dict:
    from app.core.config import get_settings

    user = principal.user
    settings = get_settings()
    return {"id": user.id, "email": user.email, "name": user.display_name, "role": user.role,
            "idle_minutes": settings.session_idle_minutes,
            "pms_adapter": settings.pms_adapter, "od_write_enabled": settings.od_write_enabled,
            "eligibility_adapter": settings.eligibility_adapter}
