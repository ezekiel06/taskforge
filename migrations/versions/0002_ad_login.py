"""AD login (SPEC.md 7.2): task owners, sessions, the login rate limit and the login audit log.

Deletes every existing task (Zeke's decision: the 2 tasks from before logins have no owner).
Take a pg_dump backup before running this in k3s (k8s/README.md, Part D).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-15
"""
from alembic import op

from app.privileges import LOCK_DOWN_SQL

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SPEC 7.2 req 12: the tasks from before logins have no owner, so they go.
    op.execute("DELETE FROM tasks")
    # The owner is the user's AD objectGUID (req 11), never the username.
    op.execute("ALTER TABLE tasks ADD COLUMN owner UUID NOT NULL")
    op.execute("CREATE INDEX tasks_owner_position ON tasks (owner, position, id)")

    # Sessions (req 14): only a SHA-256 hash of the cookie's random ID is stored.
    # owner/username are empty for a pre-login session (it only carries the login form's CSRF token).
    op.execute(
        """
        CREATE TABLE sessions (
            id_hash BYTEA PRIMARY KEY CHECK (octet_length(id_hash) = 32),
            owner UUID,
            username TEXT CHECK (char_length(username) <= 20),
            csrf_token TEXT NOT NULL CHECK (char_length(csrf_token) BETWEEN 32 AND 200),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK ((owner IS NULL) = (username IS NULL))
        )
        """
    )
    op.execute("CREATE INDEX sessions_last_seen ON sessions (last_seen)")

    # Rate limit (req 21): one row per login try that reached AD, keyed by a hash of the
    # lower-cased username. counts = AD may have counted it as a bad password.
    op.execute(
        """
        CREATE TABLE login_attempts (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            username_hash BYTEA NOT NULL CHECK (octet_length(username_hash) = 32),
            at TIMESTAMPTZ NOT NULL DEFAULT now(),
            counts BOOLEAN NOT NULL,
            outcome TEXT NOT NULL CHECK (outcome IN ('pending', 'success', 'failure'))
        )
        """
    )
    op.execute("CREATE INDEX login_attempts_user_time ON login_attempts (username_hash, at DESC)")

    # Login audit log (req 18-20). Never a password, a session ID or a cookie.
    op.execute(
        """
        CREATE TABLE login_audit (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            at TIMESTAMPTZ NOT NULL DEFAULT now(),
            event TEXT NOT NULL CHECK (event IN ('login', 'logout')),
            username TEXT NOT NULL CHECK (char_length(username) BETWEEN 1 AND 40),
            success BOOLEAN NOT NULL,
            reason TEXT CHECK (char_length(reason) <= 100)
        )
        """
    )
    op.execute("CREATE INDEX login_audit_at ON login_audit (at)")
    # The time is always the database's (req 18): even if the app sends one, it is replaced.
    # So the app can't back-date an entry to get it deleted early.
    op.execute(
        """
        CREATE FUNCTION login_audit_set_time() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            NEW.at := now();
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER login_audit_set_time BEFORE INSERT ON login_audit "
        "FOR EACH ROW EXECUTE FUNCTION login_audit_set_time()"
    )
    op.execute("REVOKE EXECUTE ON FUNCTION login_audit_set_time() FROM PUBLIC")

    # Retention (req 20, Zeke 2026-12-15): the only way audit entries are deleted. Takes no input,
    # the 90 days are fixed inside, runs with its owner's (the migration user's) rights, fixed
    # search_path. Only users who can already write the audit log (the app user) may run it.
    op.execute(
        """
        CREATE FUNCTION purge_old_login_audit() RETURNS bigint
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE removed bigint;
        BEGIN
            DELETE FROM public.login_audit WHERE at < now() - interval '90 days';
            GET DIAGNOSTICS removed = ROW_COUNT;
            RETURN removed;
        END $$
        """
    )
    op.execute("REVOKE EXECUTE ON FUNCTION purge_old_login_audit() FROM PUBLIC")
    op.execute(
        """
        DO $$
        DECLARE grantee_name name;
        BEGIN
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
        END $$
        """
    )
    # Take UPDATE, DELETE and TRUNCATE on the audit log away from the app user (req 19).
    op.execute(LOCK_DOWN_SQL)


def downgrade() -> None:
    op.execute("DROP FUNCTION purge_old_login_audit()")
    op.execute("DROP TABLE login_audit")
    op.execute("DROP FUNCTION login_audit_set_time()")
    op.execute("DROP TABLE login_attempts")
    op.execute("DROP TABLE sessions")
    op.execute("DROP INDEX tasks_owner_position")
    op.execute("ALTER TABLE tasks DROP COLUMN owner")
