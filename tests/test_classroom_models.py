from sqlalchemy import create_engine

from backend.platform_database import Base
from backend import classroom_models  # noqa: F401
from backend import platform_models  # noqa: F401


def test_classroom_platform_tables_register_and_create():
    expected = {
        "classrooms",
        "student_profiles",
        "approved_roster_entries",
        "classroom_memberships",
        "student_invitations",
        "biometric_consents",
        "classroom_attendance",
        "users",
        "user_sessions",
    }
    assert expected.issubset(Base.metadata.tables)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    assert expected.issubset(set(Base.metadata.tables))
    engine.dispose()


def test_classroom_attendance_is_unique_per_student_per_day():
    table = Base.metadata.tables["classroom_attendance"]
    unique_constraints = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("classroom_id", "student_user_id", "attendance_date") in unique_constraints
