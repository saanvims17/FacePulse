"""Class invite links, student face enrolment and class attendance."""
from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta, timezone

import faiss
import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.auth import require_roles
from backend.classroom_models import (
    ApprovedRosterEntry, BiometricConsent, ClassJoinLink, Classroom, ClassroomAttendance,
    ClassroomMembership, FaceEmbedding, StudentProfile,
)
from backend.platform_database import get_db
from backend.platform_models import User
from backend.security import hash_password, verify_password

router = APIRouter(tags=["enrolment and attendance"])
LINK_DAYS = 7
POLICY_VERSION = "1"
teacher_only = require_roles("teacher")


def get_face_pipeline():
    """Replaced by main.py with the YOLO + ArcFace pipeline."""
    raise HTTPException(503, "Face recognition is not available.")


def owned_classroom(classroom_id: int, teacher: User = Depends(teacher_only),
                    db: Session = Depends(get_db)) -> Classroom:
    classroom = db.get(Classroom, classroom_id)
    if classroom is None or classroom.teacher_id != teacher.id:
        raise HTTPException(404, "Classroom not found.")
    return classroom


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _valid_link(token: str, db: Session) -> ClassJoinLink:
    link = db.scalar(select(ClassJoinLink).where(ClassJoinLink.token == token))
    if link is None or _aware(link.expires_at) <= datetime.now(timezone.utc):
        raise HTTPException(404, "This class link is invalid or has expired. Ask your teacher for a new one.")
    return link


def _best_match(db: Session, classroom_id: int, embedding: np.ndarray):
    """Closest enrolled face in one class: (similarity, user_id) or None."""
    rows = db.execute(
        select(FaceEmbedding.student_user_id, FaceEmbedding.vector)
        .join(ClassroomMembership, ClassroomMembership.student_user_id == FaceEmbedding.student_user_id)
        .where(ClassroomMembership.classroom_id == classroom_id)
    ).all()
    if not rows:
        return None
    vectors = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
    index = faiss.IndexFlatIP(vectors.shape[1])
    index.add(vectors)
    scores, positions = index.search(embedding.reshape(1, -1), 1)
    return float(scores[0][0]), rows[int(positions[0][0])].student_user_id


@router.post("/classrooms/{classroom_id}/join-link")
def join_link(reset: bool = False, classroom: Classroom = Depends(owned_classroom),
              db: Session = Depends(get_db)):
    link = db.get(ClassJoinLink, classroom.id)
    now = datetime.now(timezone.utc)
    if link is None:
        link = ClassJoinLink(classroom_id=classroom.id)
        db.add(link)
    if reset or link.token is None or _aware(link.expires_at) <= now:
        link.token = secrets.token_urlsafe(24)
        link.expires_at = now + timedelta(days=LINK_DAYS)
    db.commit()
    return {"token": link.token, "expires_in_days": max(1, (_aware(link.expires_at) - now).days)}


@router.get("/join/{token}")
def join_info(token: str, db: Session = Depends(get_db)):
    classroom = db.get(Classroom, _valid_link(token, db).classroom_id)
    return {"name": classroom.name}


@router.post("/join/{token}", status_code=201)
async def join_class(
    token: str,
    name: str = Form(..., min_length=1, max_length=160),
    email: str = Form(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=320),
    password: str = Form(..., min_length=12, max_length=256),
    student_id: str = Form(..., min_length=1, max_length=80),
    department: str = Form(..., max_length=120),
    year: int = Form(..., ge=1, le=6),
    section: str = Form(..., max_length=32),
    consent: bool = Form(False),
    face_image: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    pipeline=Depends(get_face_pipeline),
):
    classroom_id = _valid_link(token, db).classroom_id
    if not consent:
        raise HTTPException(400, "Consent is required to register your face.")
    if not 1 <= len(face_image) <= 5:
        raise HTTPException(400, "Provide between one and five face images.")
    email, student_id = email.strip().lower(), student_id.strip().upper()

    # Check identity before doing any face work.
    user = db.scalar(select(User).where(User.email == email))
    profile = db.scalar(select(StudentProfile).where(StudentProfile.student_id == student_id))
    if user:
        if user.role != "student" or not user.is_active or not verify_password(user.password_hash, password):
            raise HTTPException(401, "That email already has an account. Enter its password.")
        own = db.scalar(select(StudentProfile).where(StudentProfile.user_id == user.id))
        if own is None or own.student_id != student_id:
            raise HTTPException(409, "Student ID does not match this account.")
    elif profile:
        raise HTTPException(409, "This Student ID is registered with another email. Ask your teacher.")

    previous = db.scalar(select(ApprovedRosterEntry).where(
        ApprovedRosterEntry.classroom_id == classroom_id,
        or_(ApprovedRosterEntry.student_id == student_id, ApprovedRosterEntry.student_email == email),
    ))
    if previous:
        detail = ("You were removed from this class. Ask your teacher." if previous.status == "revoked"
                  else "Already registered for this class.")
        raise HTTPException(409, detail)

    vectors = [pipeline.embed(await upload.read()) for upload in face_image]
    embedding = np.mean(vectors, axis=0).astype(np.float32)
    embedding /= np.linalg.norm(embedding)

    stored = db.get(FaceEmbedding, user.id) if user else None
    if stored and float(np.dot(np.frombuffer(stored.vector, dtype=np.float32), embedding)) < pipeline.threshold:
        raise HTTPException(403, "Face does not match this account. Ask your teacher.")
    match = _best_match(db, classroom_id, embedding)
    if match and match[0] >= pipeline.threshold:
        raise HTTPException(409, "This face is already registered in this class.")

    try:
        if user is None:
            user = User(email=email, full_name=name.strip(), role="student",
                        password_hash=hash_password(password), is_active=True)
            db.add(user)
            db.flush()
            db.add(StudentProfile(user_id=user.id, student_id=student_id, department=department,
                                  year=year, section=section.strip()))
        if stored is None:
            db.add(FaceEmbedding(student_user_id=user.id, vector=embedding.tobytes()))
        entry = ApprovedRosterEntry(classroom_id=classroom_id, student_email=email,
                                    student_id=student_id, full_name=user.full_name, status="enrolled")
        db.add(entry)
        db.flush()
        db.add(ClassroomMembership(classroom_id=classroom_id, student_user_id=user.id, roster_entry_id=entry.id))
        db.add(BiometricConsent(student_user_id=user.id, classroom_id=classroom_id,
                                policy_version=POLICY_VERSION, consented=True))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Registration conflicted with another one. Try again.")
    return {"message": f"Registered for {db.get(Classroom, classroom_id).name}."}


@router.get("/classrooms/{classroom_id}/dashboard")
def dashboard(classroom: Classroom = Depends(owned_classroom), db: Session = Depends(get_db),
              ):
    roster = db.execute(
        select(StudentProfile.student_id, User.full_name, ClassroomMembership.student_user_id)
        .join(ClassroomMembership, ClassroomMembership.student_user_id == StudentProfile.user_id)
        .join(User, User.id == StudentProfile.user_id)
        .where(ClassroomMembership.classroom_id == classroom.id)
        .order_by(User.full_name)
    ).all()
    marked = {row.student_user_id: row.marked_at for row in db.scalars(select(ClassroomAttendance).where(
        ClassroomAttendance.classroom_id == classroom.id,
        ClassroomAttendance.attendance_date == date.today()))}
    present = sorted(
        ({"student_id": s.student_id, "name": s.full_name,
          "time": _aware(marked[s.student_user_id]).astimezone().strftime("%H:%M:%S")}
         for s in roster if s.student_user_id in marked),
        key=lambda item: item["time"], reverse=True)
    return {"total_students": len(roster), "present_today": len(present), "attendance": present,
            "roster": [{"student_id": s.student_id, "name": s.full_name} for s in roster]}


def _roster(db: Session, classroom_id: int):
    return db.execute(
        select(StudentProfile.student_id, User.full_name, ClassroomMembership.student_user_id,
               ClassroomMembership.joined_at)
        .join(ClassroomMembership, ClassroomMembership.student_user_id == StudentProfile.user_id)
        .join(User, User.id == StudentProfile.user_id)
        .where(ClassroomMembership.classroom_id == classroom_id)
        .order_by(User.full_name)
    ).all()


@router.get("/classrooms/{classroom_id}/attendance")
def attendance_for_day(on: date | None = None, classroom: Classroom = Depends(owned_classroom),
                       db: Session = Depends(get_db)):
    day = on or date.today()
    marked = {row.student_user_id: row.marked_at for row in db.scalars(select(ClassroomAttendance).where(
        ClassroomAttendance.classroom_id == classroom.id, ClassroomAttendance.attendance_date == day))}
    return [{"student_id": s.student_id, "name": s.full_name,
             "status": "Present" if s.student_user_id in marked else "Absent",
             "time": _aware(marked[s.student_user_id]).astimezone().strftime("%H:%M")
             if s.student_user_id in marked else ""}
            for s in _roster(db, classroom.id)]


@router.get("/classrooms/{classroom_id}/report")
def report(classroom: Classroom = Depends(owned_classroom), db: Session = Depends(get_db)):
    """A session is any day on which at least one student was marked."""
    records = db.execute(select(ClassroomAttendance.student_user_id, ClassroomAttendance.attendance_date)
                         .where(ClassroomAttendance.classroom_id == classroom.id)).all()
    sessions = {row.attendance_date for row in records}
    attended = {(row.student_user_id, row.attendance_date) for row in records}
    students = []
    for s in _roster(db, classroom.id):
        joined = _aware(s.joined_at).astimezone().date()
        days = [day for day in sessions if day >= joined]
        present = sum((s.student_user_id, day) in attended for day in days)
        students.append({"student_id": s.student_id, "name": s.full_name, "present": present,
                         "sessions": len(days),
                         "percentage": round(present * 100 / len(days)) if days else None})
    return {"total_sessions": len(sessions), "students": students}


@router.post("/classrooms/{classroom_id}/attendance/recognize")
async def recognize(face_image: UploadFile = File(...), classroom: Classroom = Depends(owned_classroom),
                    db: Session = Depends(get_db), pipeline=Depends(get_face_pipeline)):
    embedding = pipeline.embed(await face_image.read())
    match = _best_match(db, classroom.id, embedding)
    if match is None or match[0] < pipeline.threshold:
        return {"status": "Unknown", "similarity": match[0] if match else 0,
                "threshold": pipeline.threshold}
    similarity, user_id = match
    marked = True
    db.add(ClassroomAttendance(classroom_id=classroom.id, student_user_id=user_id,
                               marked_by_user_id=classroom.teacher_id, attendance_date=date.today(),
                               status="present", recognition_similarity=similarity))
    try:
        db.commit()
    except IntegrityError:  # one record per student, class and day
        db.rollback()
        marked = False
    profile = db.scalar(select(StudentProfile).where(StudentProfile.user_id == user_id))
    return {"status": "Present", "similarity": similarity, "attendance_marked": marked,
            "student": {"student_id": profile.student_id, "name": db.get(User, user_id).full_name}}


@router.delete("/classrooms/{classroom_id}/students/{student_id}")
def remove_student(student_id: str, classroom: Classroom = Depends(owned_classroom),
                   db: Session = Depends(get_db)):
    """Revoke class access; delete the face data if no class is left."""
    entry = db.scalar(select(ApprovedRosterEntry).where(
        ApprovedRosterEntry.classroom_id == classroom.id,
        ApprovedRosterEntry.student_id == student_id.strip().upper(),
        ApprovedRosterEntry.status == "enrolled"))
    if entry is None:
        raise HTTPException(404, "Student is not in this class.")
    membership = db.scalar(select(ClassroomMembership).where(ClassroomMembership.roster_entry_id == entry.id))
    user_id = membership.student_user_id
    entry.status = "revoked"
    db.delete(membership)
    db.flush()
    if db.scalar(select(ClassroomMembership.id).where(ClassroomMembership.student_user_id == user_id)) is None:
        db.execute(delete(FaceEmbedding).where(FaceEmbedding.student_user_id == user_id))
    db.commit()
    return {"message": "Student removed."}
