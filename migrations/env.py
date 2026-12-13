"""How Alembic connects. Runs as the migration user (owner of the tables), never the superuser.

The login comes only from environment variables (app/settings.py). If they are missing or the
database can't be reached, this stops with a clear message that never includes the password.
"""
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app import settings

# The app user gets read/write on every new table automatically (ALTER DEFAULT PRIVILEGES in
# app/create_db_users.py), which would include Alembic's own bookkeeping table. Take write
# access to it away from everyone but its owner. Runs after every upgrade/stamp, so it also
# covers a bookkeeping table created by `alembic stamp` or recreated later; repeating it is harmless.
LOCK_DOWN_ALEMBIC_VERSION = text(
    """
    DO $$
    DECLARE grantee_name name;
    BEGIN
        IF to_regclass('alembic_version') IS NULL THEN
            RETURN;
        END IF;
        FOR grantee_name IN
            SELECT DISTINCT r.rolname
            FROM pg_class c
            CROSS JOIN LATERAL aclexplode(c.relacl) a
            JOIN pg_roles r ON r.oid = a.grantee
            WHERE c.oid = 'alembic_version'::regclass AND a.grantee <> c.relowner
        LOOP
            EXECUTE format('REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON alembic_version FROM %I', grantee_name);
        END LOOP;
    END $$
    """
)

if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name)


def run_offline() -> None:
    """`alembic upgrade head --sql` prints the SQL without connecting, so no login is needed."""
    context.configure(dialect_name="postgresql", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    try:
        db_settings = settings.load("migration")
        wait_s = settings.connect_wait_seconds()
    except settings.SettingsError as exc:
        sys.exit(f"alembic: {exc}")
    connectable = create_engine(
        db_settings.url(), echo=False, hide_parameters=True, poolclass=NullPool,
        connect_args=settings.connect_args(wait_s),
    )
    try:
        connection = settings.connect_with_retry(connectable.connect, db_settings, "alembic", wait_s)
    except Exception as exc:  # noqa: BLE001 - driver, DNS or bad host name: all mean "can't connect"
        sys.exit(f"alembic: {settings.connection_failure(db_settings, exc)}")
    with connection:
        # Refuse to run as a superuser: only the migration user may change tables (SPEC 7.1 req 16).
        if connection.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar():
            sys.exit("alembic: refusing to run as a Postgres superuser; use the migration user.")
        # End the check's transaction, so Alembic starts (and commits) its own below.
        # Without this, the migrations ran inside the check's transaction and were rolled back.
        connection.commit()
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
            connection.execute(LOCK_DOWN_ALEMBIC_VERSION)


if context.is_offline_mode():
    run_offline()
else:
    run_online()
