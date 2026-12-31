"""Admin-managed teacher accounts and teacher-owned classroom APIs."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.auth import get_current_user, require_roles
from backend.classroom_models import Classroom
from backend.platform_database import get_db
from backend.platform_models import User
from backend.security import hash_password

router = APIRouter(tags=["classrooms"])


class TeacherCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=160)
    temporary_password: str = Field(min_length=12, max_length=256)


class TeacherResponse(BaseModel):
    id: int
    email: EmailStr
    full_name: str
    role: Literal["teacher"]
    is_active: bool


class ClassroomCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    course_code: str | None = Field(default=None, max_length=64)
    academic_year: str | None = Field(default=None, max_length=32)


class ClassroomResponse(BaseModel):
    id: int
    teacher_id: int
    name: str
    course_code: str | None
    academic_year: str | None
    is_active: bool


@router.post(
    "/admin/teachers",
    response_model=TeacherResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_teacher(
    payload: TeacherCreate,
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    email = str(payload.email).strip().lower()
    existing = db.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    teacher = User(
        email=email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.temporary_password),
        role="teacher",
        is_active=True,
    )
    db.add(teacher)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    db.refresh(teacher)
    return teacher


@router.get("/admin/teachers", response_model=list[TeacherResponse])
def list_teachers(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    return list(db.scalars(select(User).where(User.role == "teacher").order_by(User.full_name)))


@router.post(
    "/classrooms",
    response_model=ClassroomResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_classroom(
    payload: ClassroomCreate,
    teacher: User = Depends(require_roles("teacher")),
    db: Session = Depends(get_db),
):
    classroom = Classroom(
        teacher_id=teacher.id,
        name=payload.name.strip(),
        course_code=payload.course_code.strip() if payload.course_code else None,
        academic_year=payload.academic_year.strip() if payload.academic_year else None,
        is_active=True,
    )
    db.add(classroom)
    db.commit()
    db.refresh(classroom)
    return classroom


@router.get("/classrooms", response_model=list[ClassroomResponse])
def list_my_classrooms(
    teacher: User = Depends(require_roles("teacher")),
    db: Session = Depends(get_db),
):
    return list(
        db.scalars(
            select(Classroom)
            .where(Classroom.teacher_id == teacher.id)
            .order_by(Classroom.created_at.desc(), Classroom.id.desc())
        )
    )


@router.get("/classrooms/{classroom_id}", response_model=ClassroomResponse)
def get_my_classroom(
    classroom_id: int,
    teacher: User = Depends(require_roles("teacher")),
    db: Session = Depends(get_db),
):
    classroom = db.get(Classroom, classroom_id)
    if classroom is None or classroom.teacher_id != teacher.id:
        # Return the same response for missing and foreign-owned IDs.
        raise HTTPException(status_code=404, detail="Classroom not found.")
    return classroom
