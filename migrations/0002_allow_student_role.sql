-- FacePulse platform schema migration 0002.
-- Run once against an existing PostgreSQL platform database before creating
-- student accounts. New classroom tables are registered by SQLAlchemy
-- create_all during startup; this migration updates the existing role check.

BEGIN;

ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_role;
ALTER TABLE users
    ADD CONSTRAINT ck_users_role
    CHECK (role IN ('admin', 'teacher', 'student')) NOT VALID;

ALTER TABLE users VALIDATE CONSTRAINT ck_users_role;

COMMIT;
