"""Rights the app user must never have, taken away after every migrate run.

The app user gets SELECT, INSERT, UPDATE and DELETE on every new table automatically
(ALTER DEFAULT PRIVILEGES in app/create_db_users.py, SPEC 7.1 req 16). Two tables are
exceptions:
- alembic_version (Alembic's record of which migrations ran): no writing at all (SPEC 7.1).
- login_audit (the login audit log): may add and read entries, never change or delete them
  (SPEC 7.2 req 19). Only purge_old_login_audit() deletes, and only entries over 90 days old.

A pg_restore brings the automatic grants back, so migrations/env.py runs this after every
upgrade (and the migration that creates login_audit runs it too). Running it again is harmless.
Postgres SQL only; no user text is ever put into it.
"""
from sqlalchemy import text

LOCK_DOWN_SQL = """
DO $$
DECLARE grantee_name name;
BEGIN
    IF to_regclass('public.alembic_version') IS NOT NULL THEN
        FOR grantee_name IN
            SELECT DISTINCT r.rolname
            FROM pg_class c
            CROSS JOIN LATERAL aclexplode(c.relacl) a
            JOIN pg_roles r ON r.oid = a.grantee
            WHERE c.oid = 'public.alembic_version'::regclass AND a.grantee <> c.relowner
        LOOP
            EXECUTE format('REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.alembic_version FROM %I', grantee_name);
        END LOOP;
    END IF;
    IF to_regclass('public.login_audit') IS NOT NULL THEN
        FOR grantee_name IN
            SELECT DISTINCT r.rolname
            FROM pg_class c
            CROSS JOIN LATERAL aclexplode(c.relacl) a
            JOIN pg_roles r ON r.oid = a.grantee
            WHERE c.oid = 'public.login_audit'::regclass AND a.grantee <> c.relowner
        LOOP
            EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON public.login_audit FROM %I', grantee_name);
        END LOOP;
        REVOKE UPDATE, DELETE, TRUNCATE ON public.login_audit FROM PUBLIC;
    END IF;
    IF to_regprocedure('public.purge_old_login_audit()') IS NOT NULL THEN
        -- Functions are runnable by everyone by default; a restore without ACLs would bring that back.
        REVOKE EXECUTE ON FUNCTION public.purge_old_login_audit() FROM PUBLIC;
        -- ...and would drop the app user's own right to run it (req 20): give it back to whoever
        -- may add audit entries (the app user, through the automatic grants of 7.1 req 16).
        IF to_regclass('public.login_audit') IS NOT NULL THEN
            FOR grantee_name IN
                SELECT DISTINCT r.rolname
                FROM pg_class c
                CROSS JOIN LATERAL aclexplode(c.relacl) a
                JOIN pg_roles r ON r.oid = a.grantee
                WHERE c.oid = 'public.login_audit'::regclass AND a.grantee <> c.relowner
                  AND a.privilege_type = 'INSERT'
            LOOP
                EXECUTE format('GRANT EXECUTE ON FUNCTION public.purge_old_login_audit() TO %I', grantee_name);
            END LOOP;
        END IF;
    END IF;
END $$
"""

LOCK_DOWN = text(LOCK_DOWN_SQL)
