from collections.abc import Generator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.auth import get_current_user
from backend.classroom_routes import router
from backend.platform_database import Base, get_db
from backend.platform_models import User
from backend.security import hash_password
from backend import classroom_models  # noqa: F401


@pytest.fixture
def client_and_users() -> Generator[tuple[TestClient, dict[str, User]], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)

    with TestingSession() as db:
        admin = User(
            email="admin@example.com",
            full_name="Platform Admin",
            password_hash=hash_password("Admin-Password-123!"),
            role="admin",
            is_active=True,
        )
        teacher = User(
            email="teacher@example.com",
            full_name="Teacher One",
            password_hash=hash_password("Teacher-Password-123!"),
            role="teacher",
            is_active=True,
        )
        other_teacher = User(
            email="other@example.com",
            full_name="Teacher Two",
            password_hash=hash_password("Other-Password-123!"),
            role="teacher",
            is_active=True,
        )
        db.add_all([admin, teacher, other_teacher])
        db.commit()
        db.refresh(admin)
        db.refresh(teacher)
        db.refresh(other_teacher)
        users = {"admin": admin, "teacher": teacher, "other": other_teacher}

    active_user = {"user": users["admin"]}
    app = FastAPI()
    app.include_router(router)

    def override_user() -> User:
        return active_user["user"]

    def override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_current_user] = override_user
    app.dependency_overrides[get_db] = override_db

    with TestClient(app) as test_client:
        yield test_client, {"users": users, "active_user": active_user}

    Base.metadata.drop_all(engine)
    engine.dispose()


def test_admin_can_create_teacher_and_password_is_not_returned(client_and_users):
    client, context = client_and_users
    response = client.post(
        "/admin/teachers",
        json={
            "email": "new.teacher@example.com",
            "full_name": "New Teacher",
            "temporary_password": "Temporary-Password-123!",
        },
    )
    assert response.status_code == 201, response.json()
    assert response.json()["role"] == "teacher"
    assert response.json()["email"] == "new.teacher@example.com"
    assert "password" not in response.text
    assert "password_hash" not in response.text

    duplicate = client.post(
        "/admin/teachers",
        json={
            "email": "new.teacher@example.com",
            "full_name": "Duplicate",
            "temporary_password": "Temporary-Password-123!",
        },
    )
    assert duplicate.status_code == 409


def test_teacher_can_create_and_list_only_owned_classrooms(client_and_users):
    client, context = client_and_users
    context["active_user"]["user"] = context["users"]["teacher"]

    created = client.post(
        "/classrooms",
        json={"name": "AI and ML", "course_code": "CS701", "academic_year": "2026-27"},
    )
    assert created.status_code == 201
    classroom_id = created.json()["id"]

    listed = client.get("/classrooms")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [classroom_id]

    context["active_user"]["user"] = context["users"]["other"]
    foreign = client.get(f"/classrooms/{classroom_id}")
    assert foreign.status_code == 404
    assert client.get("/classrooms").json() == []


def test_non_admin_cannot_create_teacher(client_and_users):
    client, context = client_and_users
    context["active_user"]["user"] = context["users"]["teacher"]
    response = client.post(
        "/admin/teachers",
        json={
            "email": "blocked@example.com",
            "full_name": "Blocked",
            "temporary_password": "Temporary-Password-123!",
        },
    )
    assert response.status_code == 403
