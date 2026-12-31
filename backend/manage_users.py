"""Provision FacePulse admins and teachers without public signup.

Examples:
    python -m backend.manage_users --role admin --email admin@example.com --name "Platform Admin"
    python -m backend.manage_users --role teacher --email teacher@example.com --name "Class Teacher"

Passwords are entered interactively and are never accepted as command-line
arguments, where they could be exposed in shell history or process listings.
"""
from __future__ import annotations

import argparse
from getpass import getpass

from sqlalchemy import select

from backend.platform_database import (
    SessionLocal,
    initialize_platform_database,
    platform_database_configured,
)
from backend.platform_models import User
from backend.security import hash_password


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a FacePulse admin or teacher account.")
    parser.add_argument("--role", choices=("admin", "teacher"), required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()

    if not platform_database_configured() or SessionLocal is None:
        parser.error("DATABASE_URL must point to the PostgreSQL platform database.")

    email = args.email.strip().lower()
    password = getpass("Password (minimum 12 characters): ")
    confirmation = getpass("Confirm password: ")
    if password != confirmation:
        parser.error("Passwords do not match.")

    try:
        password_hash = hash_password(password)
    except ValueError as error:
        parser.error(str(error))

    initialize_platform_database()
    with SessionLocal() as db:
        existing = db.scalar(select(User).where(User.email == email))
        if existing:
            parser.error("An account with this email already exists.")
        user = User(
            email=email,
            full_name=args.name.strip(),
            password_hash=password_hash,
            role=args.role,
            is_active=True,
        )
        db.add(user)
        db.commit()
        print(f"Created {args.role} account for {email} (user id {user.id}).")


if __name__ == "__main__":
    main()
