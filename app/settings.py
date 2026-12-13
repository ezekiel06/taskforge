"""Database settings, read only from environment variables (SPEC.md 7.1, requirement 2).

There are no built-in defaults: if a setting is missing, the caller gets a SettingsError that
names the missing variables. Passwords are never put into an error message or a log line.

Two logins exist (requirement 16):
- "app": the running app's user. It can only read and write task rows.
- "migration": owns the tables; used only by Alembic to create or change them.
"""
import os
from dataclasses import dataclass, field

from sqlalchemy.engine import URL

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


def connection_failure(settings: DatabaseSettings, exc: BaseException) -> str:
    """A clear 'could not connect' message: the driver's reason, with the password removed
    in case it ever appears there."""
    lines = str(getattr(exc, "orig", None) or exc).split("\n")
    reason_text = " ".join(line.strip() for line in lines if line.strip()) or type(exc).__name__
    if settings.password:
        reason_text = reason_text.replace(settings.password, "***")
    return f"Could not connect to {settings.describe()}: {reason_text}"
