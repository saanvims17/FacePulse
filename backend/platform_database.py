"""SQLAlchemy database foundation for FacePulse platform features.

The existing SQLite/FAISS recognition store remains untouched during the
migration. Set DATABASE_URL to enable teacher authentication and new
classroom-management data. Production deployments should run migrations before
starting the application. This first-stage foundation uses create_all for MVP bootstrapping; add and validate Alembic migrations before production.
"""
from __future__ import annotations

import os
from collections.abc import Generator

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def _database_url() -> str | None:
    url = os.getenv("DATABASE_URL")
    if not url:
        return None
    # Some hosting providers still expose the legacy postgres:// scheme.
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://") and "+psycopg" not in url:
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _database_url()
engine = create_engine(DATABASE_URL, pool_pre_ping=True) if DATABASE_URL else None
SessionLocal = (
    sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    if engine else None
)


def platform_database_configured() -> bool:
    return engine is not None and SessionLocal is not None


def initialize_platform_database() -> None:
    """Create platform tables when a database URL is configured."""
    if not platform_database_configured():
        return

    # Import models so their tables are registered on Base.metadata.
    from backend import platform_models, classroom_models  # noqa: F401

    Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        raise HTTPException(
            status_code=503,
            detail="Teacher authentication is not configured. Set DATABASE_URL.",
        )
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
