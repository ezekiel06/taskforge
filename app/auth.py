"""Logins, sessions, CSRF tokens, the login rate limit and the login audit log
(SPEC.md 7.2, requirements 4-5, 14-21).

Sessions live in Postgres. The browser's cookie holds only a random ID; the table holds only its
SHA-256 hash, so a database backup holds no usable session. Every time check uses the
database's clock (now()), so the app's own clock never matters.

The rate limit follows AD's own clock: AD forgets bad passwords only after 30 minutes with no
new failure (LockoutObservationWindow, threshold 5). Once a username has 3 failed tries, each
less than 30 minutes after the one before, the app refuses further tries without asking AD
until 30 minutes have passed since the last of them. So AD never sees more than 3 bad
passwords in a row from this app.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import text

from app import db
from app.directory import Directory, DirectoryUser, LoginFailed

log = logging.getLogger("taskforge.auth")

COOKIE_NAME = "taskforge_session"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"
SESSION_ID_BYTES = 32  # at least 32 random bytes from a cryptographic source (req 14)

# Zeke's values (req 15); fixed, not settings.
IDLE_TIMEOUT = timedelta(minutes=30)
ABSOLUTE_TIMEOUT = timedelta(hours=8)
# A pre-login session only carries the login form's CSRF token (req 17).
PRE_LOGIN_TIMEOUT = timedelta(minutes=30)

# Rate limit (req 21): Zeke's 3 failures per 30 minutes, matching AD's 30-minute window.
FAILURE_LIMIT = 3
FAILURE_WINDOW = timedelta(minutes=30)
ATTEMPTS_KEPT = timedelta(days=1)  # older tries can no longer affect the limit

# Usernames: letters a-z, digits, '.', '-', '_', 1-20 characters (req 4, Zeke 2026-12-15).
# Checked with fullmatch on the text as typed (A-Z allowed there, lower-cased after), so a
# trailing newline or a Unicode letter that lower-cases to a-z (the Kelvin sign) is refused.
USERNAME_RE = re.compile(r"[A-Za-z0-9._-]{1,20}")
PASSWORD_MAX = 256
INVALID_USERNAME = "(invalid username)"
UNKNOWN_USER = "(unknown user)"

MAINTENANCE_EVERY_S = 24 * 60 * 60  # once a day (req 20)

# A login holds one database connection while AD answers (up to ~15 s). At most this many run
# at once, well under the pool (5 + 10 overflow), so slow logins can't starve other users' pages
# (req 9). A try that finds no free slot, or waits LOCK_WAIT_S for its username's lock, gets
# "unavailable": AD is not asked and the try does not count.
LOGIN_SLOTS = 4
LOCK_WAIT_S = 15
LOCK_POLL_S = 0.1
_login_slots = threading.BoundedSemaphore(LOGIN_SLOTS)
BUSY = "login service busy"


class LoginIn(BaseModel):
    """The login form. The username is lower-cased (AD ignores case); the password is kept
    exactly as typed, never trimmed (req 4)."""

    username: str = Field(min_length=1, max_length=20)
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)

    @field_validator("username")
    @classmethod
    def _username(cls, value: str) -> str:
        if not USERNAME_RE.fullmatch(value):
            raise ValueError("bad username")
        return value.lower()

    @field_validator("password")
    @classmethod
    def _password(cls, value: str) -> str:
        # Empty or whitespace-only: an LDAP bind with no real password is an anonymous login (req 5).
        if not value.strip():
            raise ValueError("empty password")
        if "\x00" in value:
            raise ValueError("bad password")
        return value


@dataclass(frozen=True)
class Session:
    id_hash: bytes
    owner: uuid.UUID | None  # None: pre-login session (carries only the login form's CSRF token)
    username: str | None
    csrf_token: str

    @property
    def logged_in(self) -> bool:
        return self.owner is not None


@dataclass(frozen=True)
class LoginResult:
    user: DirectoryUser | None
    unavailable: bool = False  # the DC could not be used: a different message (req 8)


def _hash(session_id: str) -> bytes:
    return hashlib.sha256(session_id.encode("utf-8")).digest()


def _username_key(username: str) -> bytes:
    return hashlib.sha256(username.lower().encode("utf-8")).digest()


def _lock_id(key: bytes) -> int:
    """A Postgres advisory-lock number for one username (signed 64-bit)."""
    return int.from_bytes(key[:8], "big", signed=True)


def new_token() -> str:
    return secrets.token_urlsafe(SESSION_ID_BYTES)


# ---------------- sessions ----------------

def load_session(session_id: str | None) -> Session | None:
    """The live session for this cookie value, refreshing its idle timer; None if there is none
    or it has expired (an expired one is deleted). All time checks use the database clock."""
    if not session_id or len(session_id) > 200:
        return None
    id_hash = _hash(session_id)
    with db.engine().begin() as conn:
        row = conn.execute(
            text(
                "UPDATE sessions SET last_seen = now() "
                "WHERE id_hash = :h AND last_seen > now() - :idle "
                "AND ((owner IS NOT NULL AND created_at > now() - :absolute) "
                "     OR (owner IS NULL AND created_at > now() - :pre_login)) "
                "RETURNING owner, username, csrf_token"
            ),
            {"h": id_hash, "idle": IDLE_TIMEOUT, "absolute": ABSOLUTE_TIMEOUT, "pre_login": PRE_LOGIN_TIMEOUT},
        ).first()
        if row is None:
            conn.execute(text("DELETE FROM sessions WHERE id_hash = :h"), {"h": id_hash})
            return None
    return Session(id_hash=id_hash, owner=row.owner, username=row.username, csrf_token=row.csrf_token)


def start_pre_login_session() -> tuple[str, Session]:
    """A new pre-login session for the login form's CSRF token. Returns (cookie value, session)."""
    session_id, token = new_token(), new_token()
    with db.engine().begin() as conn:
        conn.execute(
            text("INSERT INTO sessions (id_hash, csrf_token) VALUES (:h, :t)"),
            {"h": _hash(session_id), "t": token},
        )
    return session_id, Session(id_hash=_hash(session_id), owner=None, username=None, csrf_token=token)


def start_session(user: DirectoryUser, old: Session | None) -> str:
    """After a successful login: drop the old session (pre-login or any other) and make a new
    one with a new ID and a new CSRF token (req 14, 17). Returns the new cookie value."""
    session_id = new_token()
    with db.engine().begin() as conn:
        if old is not None:
            conn.execute(text("DELETE FROM sessions WHERE id_hash = :h"), {"h": old.id_hash})
        conn.execute(
            text("INSERT INTO sessions (id_hash, owner, username, csrf_token) VALUES (:h, :o, :u, :t)"),
            {"h": _hash(session_id), "o": user.guid, "u": user.username, "t": new_token()},
        )
    return session_id


def end_session(session: Session) -> None:
    """Log out: the session is deleted on the server, so the old cookie is worthless (req 16)."""
    with db.engine().begin() as conn:
        conn.execute(text("DELETE FROM sessions WHERE id_hash = :h"), {"h": session.id_hash})
        if session.username:
            _audit(conn, "logout", session.username, True, None)


def csrf_ok(session: Session | None, token: str | None) -> bool:
    """True if token is this session's CSRF token (constant-time compare)."""
    if session is None or not token or len(token) > 200:
        return False
    return hmac.compare_digest(session.csrf_token.encode(), token.encode())


# ---------------- audit log ----------------

def _audit(conn, event: str, username: str, success: bool, reason: str | None) -> None:
    """One audit entry. The time is set by the database (a trigger), never by the app (req 18)."""
    conn.execute(
        text("INSERT INTO login_audit (event, username, success, reason) VALUES (:e, :u, :s, :r)"),
        {"e": event, "u": username, "s": success, "r": reason},
    )


def _display_username(username: str, reason: str | None) -> str:
    """What the audit log keeps as the username: never text AD said is not an account (req 18)."""
    return UNKNOWN_USER if reason == "unknown user" else username


# ---------------- the rate limit ----------------

def _blocked(times: list[datetime], now: datetime) -> bool:
    """times: this username's counted failures, newest first. True if the newest is less than
    30 minutes old and it ends a run of 3 or more failures, each less than 30 minutes after
    the one before (AD's counter would still remember them all)."""
    if not times or now - times[0] >= FAILURE_WINDOW:
        return False
    run = 1
    for newer, older in zip(times, times[1:]):
        if newer - older >= FAILURE_WINDOW:
            break
        run += 1
    return run >= FAILURE_LIMIT


def login(directory: Directory, raw_username: str, raw_password: str) -> LoginResult:
    """Check a login form: validation, rate limit, AD, audit. Never logs the password."""
    try:
        form = LoginIn(username=raw_username, password=raw_password)
    except ValidationError as exc:
        bad_username = any(err["loc"] and err["loc"][0] == "username" for err in exc.errors())
        shown = INVALID_USERNAME if bad_username else raw_username.lower()
        with db.engine().begin() as conn:
            _audit(conn, "login", shown, False, "invalid input")
        return LoginResult(user=None)

    username = form.username
    if not _login_slots.acquire(blocking=False):
        with db.engine().begin() as conn:
            _audit(conn, "login", username, False, BUSY)
        return LoginResult(user=None, unavailable=True)
    try:
        return _login_locked(directory, form)
    finally:
        _login_slots.release()


def _try_lock(conn, lock: int) -> bool:
    """Take this username's lock, waiting at most LOCK_WAIT_S. (This wait uses the PC's clock;
    it decides nothing about sessions or the rate limit, which use the database clock.)"""
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        got = conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock}).scalar_one()
        conn.commit()
        if got:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(LOCK_POLL_S)


def _login_locked(directory: Directory, form: LoginIn) -> LoginResult:
    username = form.username
    key = _username_key(username)
    lock = _lock_id(key)
    with db.engine().connect() as conn:
        # One login at a time per username, from the count check until the result is written
        # (req 21): tries sent at the same moment can't all slip past the limit. A session-level
        # lock survives the commits below and is freed if the connection is lost.
        if not _try_lock(conn, lock):
            with conn.begin():
                _audit(conn, "login", username, False, BUSY)
            return LoginResult(user=None, unavailable=True)
        try:
            with conn.begin():
                now = conn.execute(text("SELECT now()")).scalar_one()
                times = list(
                    conn.execute(
                        text(
                            "SELECT at FROM login_attempts WHERE username_hash = :k AND counts "
                            "ORDER BY at DESC LIMIT 10"
                        ),
                        {"k": key},
                    ).scalars()
                )
                if _blocked(times, now):
                    _audit(conn, "login", username, False, "rate limited")
                    return LoginResult(user=None)
                conn.execute(text("DELETE FROM login_attempts WHERE at < now() - :kept"), {"kept": ATTEMPTS_KEPT})
                # Recorded (and committed) before the bind, so a try in flight counts too.
                attempt_id = conn.execute(
                    text(
                        "INSERT INTO login_attempts (username_hash, counts, outcome) "
                        "VALUES (:k, true, 'pending') RETURNING id"
                    ),
                    {"k": key},
                ).scalar_one()

            user, reason, counts, unavailable = None, None, False, False
            try:
                user = directory.authenticate(username, form.password)
            except LoginFailed as exc:
                reason, counts, unavailable = exc.reason, exc.counts, exc.unavailable
            except Exception as exc:  # noqa: BLE001 - a bug must not let a try go uncounted
                log.error("login check failed unexpectedly: %s", type(exc).__name__)
                reason, counts, unavailable = "internal error", True, True

            with conn.begin():
                # A counted failure takes the time AD answered, not the time it was asked:
                # AD dates the failure when it handles the bind, up to ~15 s after the row was
                # made, and the app must not stop blocking before AD forgets it (req 21).
                conn.execute(
                    text(
                        "UPDATE login_attempts SET counts = :c, outcome = :o, "
                        "at = CASE WHEN :c THEN clock_timestamp() ELSE at END WHERE id = :id"
                    ),
                    {"c": counts, "o": "success" if user else "failure", "id": attempt_id},
                )
                _audit(conn, "login", _display_username(username, reason), user is not None, reason)
            return LoginResult(user=user, unavailable=unavailable)
        finally:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock})
                conn.commit()
            except Exception:
                # Throw the connection away so Postgres frees the lock with it, instead of
                # handing a locked connection back to the pool.
                conn.invalidate()
                raise


# ---------------- daily maintenance ----------------

_maintenance_lock = threading.Lock()
_next_maintenance = 0.0


def maintenance() -> None:
    """Delete expired sessions, old rate-limit rows, and audit entries over 90 days old. The
    audit cleanup is a database function: the app user can't delete audit entries itself (req 20)."""
    with db.engine().begin() as conn:
        conn.execute(
            text(
                "DELETE FROM sessions WHERE last_seen <= now() - :idle "
                "OR (owner IS NOT NULL AND created_at <= now() - :absolute) "
                "OR (owner IS NULL AND created_at <= now() - :pre_login)"
            ),
            {"idle": IDLE_TIMEOUT, "absolute": ABSOLUTE_TIMEOUT, "pre_login": PRE_LOGIN_TIMEOUT},
        )
        conn.execute(text("DELETE FROM login_attempts WHERE at < now() - :kept"), {"kept": ATTEMPTS_KEPT})
        conn.execute(text("SELECT purge_old_login_audit()"))


def maintenance_due() -> bool:
    return time.monotonic() >= _next_maintenance


def run_maintenance_if_due() -> None:
    """Run maintenance at most once a day per app process. A failure is logged, never raised:
    it must not break the page being served."""
    global _next_maintenance
    if not _maintenance_lock.acquire(blocking=False):
        return
    try:
        if time.monotonic() < _next_maintenance:
            return
        _next_maintenance = time.monotonic() + MAINTENANCE_EVERY_S
        try:
            maintenance()
        except Exception as exc:  # noqa: BLE001
            log.error("daily maintenance failed: %s", type(exc).__name__)
    finally:
        _maintenance_lock.release()
