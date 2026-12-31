"""Role-aware authentication routes using opaque server-side sessions."""
from __future__ import annotations

import hmac
import os
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.platform_database import get_db
from backend.platform_models import User, UserSession
from backend.security import hash_password, hash_session_token, new_session_token, verify_password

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


class SignupRequest(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=12, max_length=256)
    signup_code: str = Field(default="", max_length=256)


@router.post("/signup", response_model=UserResponse, status_code=201)
def signup(payload: SignupRequest, db: Session = Depends(get_db)):
    """Teacher signup: open for the first teacher, then needs FACEPULSE_SIGNUP_CODE."""
    code = os.getenv("FACEPULSE_SIGNUP_CODE")
    if code:
        if not hmac.compare_digest(payload.signup_code.encode(), code.encode()):
            raise HTTPException(status_code=403, detail="Wrong signup code.")
    elif db.scalar(select(User.id).where(User.role == "teacher").limit(1)) is not None:
        raise HTTPException(status_code=403, detail="A teacher account already exists. Log in instead.")
    email = str(payload.email).strip().lower()
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    user = User(email=email, full_name=payload.full_name.strip(), role="teacher",
                password_hash=hash_password(payload.password), is_active=True)
    db.add(user)
    db.commit()
    return _public_user(user)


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
