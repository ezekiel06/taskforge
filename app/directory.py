"""Checking a login against Active Directory (SPEC.md 7.2, requirements 2-8).

The steps, all over one LDAPS connection and the user's own login (there is no service account):
1. bind as ADLAB\\<username> with the password typed (proves the password);
2. ask AD "who am I?" and require exactly ADLAB\\<username> back (never anonymous);
3. find the user's own entry by sAMAccountName: exactly one real entry, or no login;
4. read its objectGUID (the task owner) and its direct groups (memberOf);
5. require the configured group's full DN among them (direct members only).

The talking-to-AD part is a small connection object (app/ldap_connection.py uses python-ldap).
Tests swap in a fake one, so every rule here is tested without a real AD.

A refusal raises LoginFailed with a reason for the audit log (never shown to the user) and
whether AD may have counted it as a bad password (for the app's rate limit, requirement 21).
Nothing here ever logs, prints or keeps the password.
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from app import dn
from app.directory_settings import DirectorySettings

# SPEC 7.2 req 3: connect limit 5 seconds, each operation 10 seconds.
CONNECT_TIMEOUT_S = 5
OPERATION_TIMEOUT_S = 10

# AD's reason codes inside a refused bind ("... data 52e ..."). Anything else counts as a
# wrong password: the user is refused either way, only the audit reason differs.
AD_BIND_REASONS = {
    "525": "unknown user",
    "52e": "wrong password",
    "530": "login not allowed at this time",
    "531": "login not allowed from this computer",
    "532": "password expired",
    "533": "account disabled",
    "568": "too many groups",
    "701": "account expired",
    "773": "password must be changed",
    "775": "account locked",
}
SUBCODE_RE = re.compile(r"\bdata ([0-9a-fA-F]{3,4})\b")


# ---- what a connection may raise (the adapter turns library errors into these) ----

class BindRejected(Exception):
    """AD answered the bind and said no. subcode is AD's reason code ("52e"), if it gave one."""

    def __init__(self, subcode: str | None):
        super().__init__(subcode or "")
        self.subcode = subcode.lower() if subcode else None


class Unreachable(Exception):
    """Could not connect to the DC (refused, no route, name not found, TLS check failed)."""


class TimedOut(Exception):
    """The DC did not answer an operation in time (the request may have reached AD)."""


class DirectoryError(Exception):
    """Any other directory failure."""


class Connection(Protocol):
    def bind(self, name: str, password: str) -> None: ...
    def whoami(self) -> str: ...
    def search_user(self, base: str, filter_: str, attributes: list[str]) -> list[tuple[str | None, dict]]: ...
    def close(self) -> None: ...


Connector = Callable[[DirectorySettings], Connection]


@dataclass(frozen=True)
class DirectoryUser:
    guid: uuid.UUID  # objectGUID: the permanent account ID, the owner of the user's tasks
    username: str  # lower-cased, as typed


class LoginFailed(Exception):
    """The login is refused. reason goes to the audit log only. counts: AD may have counted a
    bad password (rate limit). unavailable: the DC could not be used (a different message)."""

    def __init__(self, reason: str, *, counts: bool, unavailable: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.counts = counts
        self.unavailable = unavailable


def escape_filter_value(value: str) -> str:
    """Escape text for use inside an LDAP search filter (RFC 4515)."""
    out = []
    for ch in value:
        if ch in "\\*()\x00":
            out.append(f"\\{ord(ch):02x}")
        else:
            out.append(ch)
    return "".join(out)


def _attribute(attrs: dict, name: str) -> list:
    """An attribute's values; AD attribute names are not case-sensitive."""
    for key, values in attrs.items():
        if isinstance(key, str) and key.casefold() == name.casefold():
            return list(values or [])
    return []


def _text(value) -> str | None:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return value if isinstance(value, str) else None


class Directory:
    """Checks logins against AD. connect makes one connection per login attempt."""

    def __init__(self, settings: DirectorySettings, connect: Connector | None = None):
        if connect is None:
            # Imported here so the app fails at startup if python-ldap is missing from the image,
            # and so code that never logs in (and Windows test runs) does not need it.
            from app.ldap_connection import connect as ldap_connect

            connect = ldap_connect
        self.settings = settings
        self._connect = connect

    def authenticate(self, username: str, password: str) -> DirectoryUser:
        """Check username (already validated, lower-cased) and password. Returns the user, or
        raises LoginFailed. The caller has already refused an empty password (requirement 5)."""
        if not password or not password.strip():
            raise LoginFailed("empty password", counts=False)  # never bind with one: anonymous login
        settings = self.settings
        try:
            conn = self._connect(settings)
        except (Unreachable, TimedOut, DirectoryError):
            raise LoginFailed("directory unreachable", counts=False, unavailable=True) from None
        try:
            try:
                conn.bind(f"{settings.netbios_domain}\\{username}", password)
            except BindRejected as exc:
                raise LoginFailed(AD_BIND_REASONS.get(exc.subcode or "", "wrong password"), counts=True) from None
            except Unreachable:
                raise LoginFailed("directory unreachable", counts=False, unavailable=True) from None
            except TimedOut:
                # The bind was sent; AD may have counted it.
                raise LoginFailed("directory timed out", counts=True, unavailable=True) from None
            except DirectoryError:
                raise LoginFailed("directory error during login", counts=True, unavailable=True) from None
            # From here on the password was right, so AD counted no failure.
            try:
                return self._check_account(conn, username)
            except (Unreachable, TimedOut, DirectoryError):
                raise LoginFailed("directory error after login", counts=False, unavailable=True) from None
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - closing must never hide the real outcome
                pass

    def _check_account(self, conn: Connection, username: str) -> DirectoryUser:
        settings = self.settings
        identity = conn.whoami() or ""
        expected = f"u:{settings.netbios_domain}\\{username}"
        if identity.casefold() != expected.casefold():
            # Empty means anonymous; anything else is not the account that was asked for.
            raise LoginFailed("identity check failed", counts=False)
        filter_ = (
            "(&(objectCategory=person)(objectClass=user)"
            f"(sAMAccountName={escape_filter_value(username)}))"
        )
        results = conn.search_user(settings.search_base, filter_, ["objectGUID", "memberOf"])
        entries = [(entry_dn, attrs) for entry_dn, attrs in results if entry_dn and isinstance(attrs, dict)]
        if not entries:
            raise LoginFailed("account entry not found", counts=False)
        if len(entries) > 1:
            raise LoginFailed("more than one account entry", counts=False)
        attrs = entries[0][1]
        guids = _attribute(attrs, "objectGUID")
        if len(guids) != 1 or not isinstance(guids[0], bytes) or len(guids[0]) != 16:
            raise LoginFailed("account entry has no valid objectGUID", counts=False)
        guid = uuid.UUID(bytes_le=guids[0])  # AD stores the first three parts little-endian
        groups = (_text(v) for v in _attribute(attrs, "memberOf"))
        if not any(g is not None and dn.same(g, settings.group_dn) for g in groups):
            raise LoginFailed("not in group", counts=False)
        return DirectoryUser(guid=guid, username=username)


def subcode_from_message(message: str) -> str | None:
    """AD's reason code from a refused bind's message, e.g. '... data 52e, v4563' -> '52e'."""
    match = SUBCODE_RE.search(message or "")
    return match.group(1).lower() if match else None
