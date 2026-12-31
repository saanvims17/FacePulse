"""Role-aware authentication routes using opaque server-side sessions."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.platform_database import get_db
from backend.platform_models import User, UserSession
from backend.security import hash_session_token, new_session_token, verify_password

router = APIRouter(prefix="/auth", tags=["authentication"])
SESSION_COOKIE = "facepulse_session"


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class UserResponse(BaseModel):
    id: int
    email: EmailStr
    full_name: str
    role: Literal["admin", "teacher", "student"]


def _session_ttl_hours() -> int:
    try:
        return max(1, min(int(os.getenv("SESSION_TTL_HOURS", "12")), 24 * 30))
    except ValueError:
        return 12


def _cookie_secure() -> bool:
    return os.getenv("COOKIE_SECURE", "true").lower() in {"1", "true", "yes"}


def _public_user(user: User) -> UserResponse:
    return UserResponse(
        id=user.id, email=user.email, full_name=user.full_name, role=user.role
    )


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")

    session = db.scalar(
        select(UserSession).where(UserSession.token_hash == hash_session_token(token))
    )
    now = datetime.now(timezone.utc)
    if session is None or session.revoked_at is not None:
        raise HTTPException(status_code=401, detail="Session is invalid or expired.")
    expires_at = session.expires_at
    # SQLite-based tests may return naive datetimes; production PostgreSQL stores TZ.
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        session.revoked_at = now
        db.commit()
        raise HTTPException(status_code=401, detail="Session is invalid or expired.")

    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Account is inactive.")
    return user


def require_roles(*roles: str):
    def role_dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail="You do not have permission to perform this action.")
        return user
    return role_dependency


@router.post("/login", response_model=UserResponse)
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)):
    email = str(payload.email).strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    # Keep the failure response identical for unknown users and bad passwords.
    if user is None or not user.is_active or not verify_password(user.password_hash, payload.password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")

    token = new_session_token()
    expires_at = datetime.now(timezone.utc) + timedelta(hours=_session_ttl_hours())
    db.add(UserSession(
        token_hash=hash_session_token(token),
        user_id=user.id,
        expires_at=expires_at,
    ))
    db.commit()

    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
        max_age=_session_ttl_hours() * 60 * 60,
        path="/",
    )
    return _public_user(user)


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        session = db.scalar(
            select(UserSession).where(UserSession.token_hash == hash_session_token(token))
        )
        if session and session.revoked_at is None:
            session.revoked_at = datetime.now(timezone.utc)
            db.commit()
    response.delete_cookie(
        key=SESSION_COOKIE, path="/", httponly=True,
        secure=_cookie_secure(), samesite="lax",
    )
    return response


@router.get("/me", response_model=UserResponse)
def who_am_i(user: User = Depends(get_current_user)):
    return _public_user(user)
