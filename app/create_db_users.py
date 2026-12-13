"""Create taskforge's two database users. Run once per database, as the Postgres superuser:

    python -m app.create_db_users

The same command sets up the throwaway test and CI databases (SPEC.md 7.1, requirement 16).

Reads from environment variables:
    DB_HOST, DB_PORT, DB_NAME            where the database is
    POSTGRES_USER, POSTGRES_PASSWORD     the superuser login (used only here)
    DB_MIGRATION_USER, DB_MIGRATION_PASSWORD
    DB_APP_USER, DB_APP_PASSWORD
A missing password is asked for at the keyboard (not shown, not saved) when one is attached.

What each user gets:
- migration user: may create tables in the "public" schema, so it owns them. Used only by Alembic.
- app user: SELECT, INSERT, UPDATE, DELETE on the tables the migration user creates (now and
  later, via ALTER DEFAULT PRIVILEGES) and USAGE on their ID counters. Not CREATE on the schema,
  not TRUNCATE, not ownership. Neither user may connect to the server's built-in databases
  "postgres" and "template1" (BUILT_IN_DATABASES).

Passwords are hashed here (SCRAM-SHA-256) before they are sent, so the server and its logs
never see them in plain text. Nothing is printed except a final summary without passwords.
"""
import getpass
import os
import sys
from typing import NoReturn

import psycopg
from psycopg import sql

from app import settings

# Built-in databases every Postgres server has, which anyone may connect to by default.
# (template0 already refuses all connections.) CREATE DATABASE still works for those allowed
# to use it: copying template1 needs no CONNECT on it.
BUILT_IN_DATABASES = ("postgres", "template1")


def _missing(name: str) -> NoReturn:
    sys.exit(f"create_db_users: {name} is not set.")


def _require_plain(name: str) -> str:
    """A setting that is not secret (host, port, names): trimmed; never asked for."""
    value = os.environ.get(name, "").strip()
    if not value:
        _missing(name)
    return value


def _require_secret(name: str) -> str:
    """A password: kept exactly as given (not trimmed). If unset, asked for at the keyboard
    (not shown) when one is attached. Kept apart from _require_plain so nothing that returns
    a password ever feeds the printed summary."""
    value = os.environ.get(name, "")
    if value.strip():
        return value
    if sys.stdin.isatty():
        value = getpass.getpass(f"{name}: ")
        if value:
            return value
    _missing(name)


def statements(conn: psycopg.Connection, db_name: str, migrator: str, migrator_pw: str, app: str, app_pw: str):
    """The setup SQL. Names and hashed passwords go in through psycopg's sql module, which
    quotes them safely; nothing is pasted into SQL as raw text."""
    mig, app_id, db = sql.Identifier(migrator), sql.Identifier(app), sql.Identifier(db_name)

    def hashed(password: str, user: str) -> sql.Literal:
        digest = conn.pgconn.encrypt_password(password.encode(), user.encode(), b"scram-sha-256")
        return sql.Literal(digest.decode())

    return [
        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(mig, hashed(migrator_pw, migrator)),
        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(app_id, hashed(app_pw, app)),
        # Only these two users (and the superuser) may connect; nobody may make temporary tables.
        sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db),
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(db, mig, app_id),
        # Take away everyone's access to the built-in databases too. The superuser still can
        # connect (superusers skip this check). Skipped for the app's own database, if it is
        # one of them.
        *(
            sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name))
            for name in BUILT_IN_DATABASES
            if name != db_name
        ),
        sql.SQL("REVOKE ALL ON SCHEMA public FROM PUBLIC"),
        sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(mig),
        sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(app_id),
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
        ).format(mig, app_id),
        sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT USAGE ON SEQUENCES TO {}").format(
            mig, app_id
        ),
    ]


def main() -> None:
    host, port, db_name = (_require_plain(n) for n in settings.LOCATION_VARS)
    superuser = _require_plain("POSTGRES_USER")
    super_pw = _require_secret("POSTGRES_PASSWORD")
    migrator = _require_plain("DB_MIGRATION_USER")
    migrator_pw = _require_secret("DB_MIGRATION_PASSWORD")
    app = _require_plain("DB_APP_USER")
    app_pw = _require_secret("DB_APP_PASSWORD")
    try:
        port_number = settings.parse_port(port)
    except settings.SettingsError as exc:
        sys.exit(f"create_db_users: {exc}")
    if migrator == app:
        sys.exit("create_db_users: DB_MIGRATION_USER and DB_APP_USER must be different users.")
    try:
        wait_s = settings.connect_wait_seconds()
    except settings.SettingsError as exc:
        sys.exit(f"create_db_users: {exc}")
    target = settings.DatabaseSettings(host, port_number, db_name, superuser, super_pw)
    try:
        conn = settings.connect_with_retry(
            lambda: psycopg.connect(
                host=host, port=port_number, dbname=db_name, user=superuser, password=super_pw,
                **settings.connect_args(wait_s),
            ),
            target,
            "create_db_users",
            wait_s,
        )
    except Exception as exc:  # noqa: BLE001 - driver, DNS or bad host name: all mean "can't connect"
        sys.exit(f"create_db_users: {settings.connection_failure(target, exc)}")
    try:
        with conn, conn.cursor() as cur:  # one transaction: all of it happens, or none
            for statement in statements(conn, db_name, migrator, migrator_pw, app, app_pw):
                cur.execute(statement)
    except psycopg.Error as exc:
        sys.exit(f"create_db_users: setup failed, nothing was changed: {exc.diag.message_primary or type(exc).__name__}")
    finally:
        conn.close()
    print(f"create_db_users: created {migrator!r} (migrations) and {app!r} (app) in database {db_name!r}.")


if __name__ == "__main__":
    main()
