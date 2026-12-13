"""Database settings, read only from environment variables (SPEC.md 7.1, requirement 2).

There are no built-in defaults: if a setting is missing, the caller gets a SettingsError that
names the missing variables. Passwords are never put into an error message or a log line.

Two logins exist (requirement 16):
- "app": the running app's user. It can only read and write task rows.
- "migration": owns the tables; used only by Alembic to create or change them.
"""
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

import psycopg
from sqlalchemy.engine import URL

T = TypeVar("T")

# One-off tools (create_db_users, Alembic, scripts/copy_tasks.py) can wait for the database
# instead of failing at once. Off (0) unless this variable is set; the k3s Jobs set it to 60,
# because a brand-new pod is blocked by the NetworkPolicy for its first few seconds, until k3s's
# network policy controller has added it. The app itself never waits (SPEC 7.1 req 3).
CONNECT_WAIT_VAR = "DB_CONNECT_WAIT_SECONDS"
CONNECT_WAIT_MAX_S = 600
# While waiting: give up on one attempt after this many seconds (a blocked connection may hang
# rather than be refused), then pause before the next.
CONNECT_ATTEMPT_TIMEOUT_S = 5
CONNECT_RETRY_PAUSE_S = 3
# The only failures worth waiting for: the server could not be reached at all, or is starting up.
# psycopg gives every failed connection the same error type with no error code (a wrong password
# looks the same as "refused"), so these are recognised by the driver's message. Anything not on
# this list (wrong password, unknown user or database, not allowed in) fails at once.
UNREACHABLE_MESSAGES = (
    "Connection refused",
    "No route to host",
    "Network is unreachable",
    "Host is unreachable",
    "Connection timed out",
    "timeout expired",
    "failed to resolve host",
    "could not translate host name",
    "the database system is starting up",
    "the database system is not yet accepting connections",
    # Seen while the server (or the port in front of it) is still coming up; never a login error.
    "server closed the connection unexpectedly",
)

# Shared by both logins: where the database is.
LOCATION_VARS = ("DB_HOST", "DB_PORT", "DB_NAME")
LOGIN_VARS = {
    "app": ("DB_APP_USER", "DB_APP_PASSWORD"),
    "migration": ("DB_MIGRATION_USER", "DB_MIGRATION_PASSWORD"),
}


class SettingsError(Exception):
    """A database setting is missing or invalid. The message never contains a password."""


@dataclass(frozen=True)
class DatabaseSettings:
    host: str
    port: int
    name: str
    user: str
    # repr=False: printing these settings never shows the password.
    password: str = field(repr=False)

    def url(self) -> URL:
        """SQLAlchemy connection details. URL.create quotes special characters in the password,
        and SQLAlchemy shows the password as *** whenever a URL is printed."""
        return URL.create(
            "postgresql+psycopg",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.name,
        )

    def describe(self) -> str:
        """Where and as whom, for error messages. No password."""
        return f"database {self.name!r} on {self.host}:{self.port} as user {self.user!r}"


def load(role: str) -> DatabaseSettings:
    """Read the settings for one login ("app" or "migration") from the environment."""
    user_var, password_var = LOGIN_VARS[role]
    names = (*LOCATION_VARS, user_var, password_var)
    values = {name: os.environ.get(name, "") for name in names}
    missing = [name for name in names if not values[name].strip()]
    if missing:
        raise SettingsError(
            f"Missing database settings: {', '.join(missing)}. "
            "Set them as environment variables (see .env.example)."
        )
    return DatabaseSettings(
        host=values["DB_HOST"].strip(),
        port=parse_port(values["DB_PORT"]),
        name=values["DB_NAME"].strip(),
        user=values[user_var].strip(),
        password=values[password_var],  # not trimmed: spaces may be part of a password
    )


def parse_port(text: str) -> int:
    """DB_PORT as a number from 1 to 65535, or SettingsError."""
    text = text.strip()
    # Length first: int() of a huge digit string is slow or refused outright.
    if not (text.isascii() and text.isdecimal() and len(text) <= 5) or not 1 <= int(text) <= 65535:
        raise SettingsError("DB_PORT must be a whole number from 1 to 65535.")
    return int(text)


def connect_wait_seconds() -> int:
    """DB_CONNECT_WAIT_SECONDS as a whole number of seconds (0 to 600); 0 when not set."""
    text = os.environ.get(CONNECT_WAIT_VAR, "").strip()
    if not text:
        return 0
    if not (text.isascii() and text.isdecimal() and len(text) <= 3) or int(text) > CONNECT_WAIT_MAX_S:
        raise SettingsError(f"{CONNECT_WAIT_VAR} must be a whole number of seconds from 0 to {CONNECT_WAIT_MAX_S}.")
    return int(text)


def connect_args(wait_s: int) -> dict:
    """Extra driver settings while waiting is on: a time limit for each attempt."""
    return {"connect_timeout": CONNECT_ATTEMPT_TIMEOUT_S} if wait_s else {}


def worth_retrying(exc: BaseException) -> bool:
    """True if the database could not be reached at all (no answer, refused, name not found yet)
    or is still starting up. False for anything else, such as a wrong password or a missing
    database: waiting would not fix those."""
    orig = getattr(exc, "orig", None) or exc
    if isinstance(orig, psycopg.errors.ConnectionTimeout):  # no answer within connect_timeout
        return True
    if not isinstance(orig, psycopg.OperationalError):
        return False
    message = str(orig)
    return any(text in message for text in UNREACHABLE_MESSAGES)


def connect_with_retry(
    connect: Callable[[], T],
    db_settings: DatabaseSettings,
    prefix: str,
    wait_s: int,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> T:
    """Call connect() and return its result. If the database can't be reached yet, try again
    every few seconds until wait_s seconds have passed, printing one line per retry (to stderr,
    with the password removed). The last failure is raised unchanged for the caller to report."""
    deadline = clock() + wait_s
    attempt = 1
    while True:
        try:
            return connect()
        except Exception as exc:
            # Stop unless the pause and one more full attempt both fit before the deadline, so
            # the whole wait never runs past wait_s.
            if not worth_retrying(exc) or clock() + CONNECT_RETRY_PAUSE_S + CONNECT_ATTEMPT_TIMEOUT_S > deadline:
                raise
            print(
                f"{prefix}: attempt {attempt}: {connection_failure(db_settings, exc)}. "
                f"Trying again in {CONNECT_RETRY_PAUSE_S}s (gives up after {wait_s}s).",
                file=sys.stderr,
                flush=True,
            )
            sleep(CONNECT_RETRY_PAUSE_S)
            attempt += 1


def connection_failure(settings: DatabaseSettings, exc: BaseException) -> str:
    """A clear 'could not connect' message: the driver's reason, with the password removed
    in case it ever appears there."""
    lines = str(getattr(exc, "orig", None) or exc).split("\n")
    reason_text = " ".join(line.strip() for line in lines if line.strip()) or type(exc).__name__
    if settings.password:
        reason_text = reason_text.replace(settings.password, "***")
    return f"Could not connect to {settings.describe()}: {reason_text}"
