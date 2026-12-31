import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.auth import router as auth_router
from backend.classroom_routes import router as classroom_router
from backend.enrollment_routes import get_face_pipeline, router
from backend.platform_database import Base, get_db
from backend.platform_models import User
from backend.security import hash_password


class FakePipeline:
    threshold = 0.6

    def embed(self, data):
        vector = np.zeros(512, np.float32)
        vector[int(data)] = 1
        return vector


def test_teacher_link_to_attendance_workflow(monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "false")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Session = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    with Session() as db:
        db.add(User(email="t@example.com", full_name="T", role="teacher",
                    password_hash=hash_password("Teacher-Password-1")))
        db.commit()

    def database():
        with Session() as db:
            yield db

    app = FastAPI()
    for item in (auth_router, classroom_router, router):
        app.include_router(item)
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_face_pipeline] = FakePipeline
    teacher, student = TestClient(app), TestClient(app)

    assert teacher.post("/auth/login", json={"email": "t@example.com", "password": "Teacher-Password-1"}).status_code == 200
    first, second = [teacher.post("/classrooms", json={"name": n}).json()["id"] for n in ("A", "B")]
    link = lambda cid, reset=False: teacher.post(f"/classrooms/{cid}/join-link?reset={str(reset).lower()}").json()["token"]
    a, b = link(first), link(second)
    assert link(first) == a
    assert student.post(f"/classrooms/{first}/join-link").status_code == 401

    def join(token, face, email="s@example.com", sid="s1", consent="true"):
        return student.post(f"/join/{token}", files=[("face_image", ("f", str(face).encode()))], data=dict(
            name="S", email=email, student_id=sid, department="CSBS",
            year=4, section="A", consent=consent))

    def mark(cid, face):
        return teacher.post(f"/classrooms/{cid}/attendance/recognize",
                            files={"face_image": ("f", str(face).encode())}).json()

    assert student.get(f"/join/{a}").json() == {"name": "A"}
    assert join(a, 5, consent="false").status_code == 400
    assert join(a, 5).status_code == 201
    assert join(a, 5).status_code == 409
    assert join(a, 5, email="x@example.com", sid="s2").status_code == 409  # same face
    assert mark(second, 5)["status"] == "Unknown"
    assert join(b, 5, sid="s9").status_code == 409  # email belongs to another ID
    assert join(b, 5, email="t@example.com").status_code == 409  # teacher email
    assert join(b, 9).status_code == 403
    assert join(b, 5).status_code == 201
    assert mark(first, 5)["attendance_marked"] is True
    assert mark(first, 5)["attendance_marked"] is False
    assert teacher.get(f"/classrooms/{first}/dashboard").json()["present_today"] == 1
    day = teacher.get(f"/classrooms/{first}/attendance").json()
    assert day[0]["status"] == "Present"
    assert teacher.get(f"/classrooms/{first}/attendance?on=2000-01-01").json()[0]["status"] == "Absent"
    summary = teacher.get(f"/classrooms/{first}/report").json()
    assert summary["total_sessions"] == 1 and summary["students"][0]["percentage"] == 100
    assert student.get(f"/classrooms/{first}/report").status_code == 401
    assert teacher.delete(f"/classrooms/{first}/students/s1").status_code == 200
    assert mark(first, 5)["status"] == "Unknown"
    assert join(a, 5).status_code == 409  # removed students cannot rejoin
    assert mark(second, 5)["status"] == "Present"
    assert link(first, reset=True) != a
    assert student.get(f"/join/{a}").status_code == 404


def test_first_teacher_signs_up_then_code_is_required(monkeypatch):
    monkeypatch.delenv("FACEPULSE_SIGNUP_CODE", raising=False)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Session = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)

    def database():
        with Session() as db:
            yield db

    app = FastAPI()
    app.include_router(auth_router)
    app.dependency_overrides[get_db] = database
    client = TestClient(app)
    signup = lambda email, code="": client.post("/auth/signup", json={
        "email": email, "full_name": "T", "password": "Teacher-Password-1", "signup_code": code})

    assert signup("a@example.com").status_code == 201
    assert signup("b@example.com").status_code == 403
    monkeypatch.setenv("FACEPULSE_SIGNUP_CODE", "join-staff")
    assert signup("b@example.com", "wrong").status_code == 403
    assert signup("b@example.com", "join-staff").status_code == 201
