"""The real connection to AD, through python-ldap (SPEC.md 7.2, requirements 2, 3 and 23).

Every TLS and connection setting is made on this connection only, never as a process-wide
default, so nothing else in the process can loosen them. OPT_X_TLS_NEWCTX is set last:
without it python-ldap ignores the per-connection TLS settings.

python-ldap is installed in the image and in CI (Linux). It has no Windows build, so on a
Windows PC this module is never imported by the tests that use the fake directory.
"""
from __future__ import annotations

import ldap

from app.directory import (
    CONNECT_TIMEOUT_S,
    OPERATION_TIMEOUT_S,
    BindRejected,
    DirectoryError,
    TimedOut,
    Unreachable,
    subcode_from_message,
)
from app.directory_settings import DirectorySettings

UNREACHABLE_ERRORS = (ldap.SERVER_DOWN, ldap.CONNECT_ERROR)


def _message(exc: ldap.LDAPError) -> str:
    """The server's text from a python-ldap error (it never contains the password)."""
    info = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
    return f"{info.get('desc', '')} {info.get('info', '')}"


class LdapConnection:
    def __init__(self, conn):
        self._conn = conn

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except UNREACHABLE_ERRORS:
            raise Unreachable() from None
        except ldap.TIMEOUT:
            raise TimedOut() from None
        except ldap.LDAPError as exc:
            raise DirectoryError(type(exc).__name__) from None

    def bind(self, name: str, password: str) -> None:
        if not password:
            raise ValueError("refusing an empty password: AD would treat it as an anonymous login")
        try:
            self._conn.simple_bind_s(name, password)
        except ldap.INVALID_CREDENTIALS as exc:
            raise BindRejected(subcode_from_message(_message(exc))) from None
        except UNREACHABLE_ERRORS:
            raise Unreachable() from None
        except ldap.TIMEOUT:
            raise TimedOut() from None
        except ldap.LDAPError as exc:
            raise DirectoryError(type(exc).__name__) from None

    def whoami(self) -> str:
        return self._call(self._conn.whoami_s) or ""

    def search_user(self, base: str, filter_: str, attributes: list[str]) -> list[tuple[str | None, dict]]:
        # search_ext_s ignores conn.timeout, so its 10-second limit is passed here (req 3).
        return self._call(
            self._conn.search_ext_s, base, ldap.SCOPE_SUBTREE, filter_, attributes, timeout=OPERATION_TIMEOUT_S
        )

    def close(self) -> None:
        try:
            self._conn.unbind_s()
        except ldap.LDAPError:
            pass


def new_ldap_object(settings: DirectorySettings):
    """A python-ldap connection object with every required setting, not yet connected."""
    conn = ldap.initialize(settings.url)
    conn.set_option(ldap.OPT_PROTOCOL_VERSION, ldap.VERSION3)
    conn.set_option(ldap.OPT_REFERRALS, 0)  # never follow AD to another server
    conn.set_option(ldap.OPT_NETWORK_TIMEOUT, CONNECT_TIMEOUT_S)
    conn.set_option(ldap.OPT_TIMEOUT, OPERATION_TIMEOUT_S)
    conn.timeout = OPERATION_TIMEOUT_S  # python-ldap's own wait for each synchronous result
    conn.set_option(ldap.OPT_X_TLS_REQUIRE_CERT, ldap.OPT_X_TLS_DEMAND)
    conn.set_option(ldap.OPT_X_TLS_CACERTFILE, settings.ca_cert_file)
    conn.set_option(ldap.OPT_X_TLS_PROTOCOL_MIN, ldap.OPT_X_TLS_PROTOCOL_TLS1_2)
    conn.set_option(ldap.OPT_X_TLS_NEWCTX, 0)  # last: makes the TLS settings above take effect
    return conn


def connect(settings: DirectorySettings) -> LdapConnection:
    """One connection per login attempt. Nothing goes over the network until the bind."""
    if not settings.url.lower().startswith("ldaps://"):
        raise Unreachable()  # settings already refuse this; never fall back to plain LDAP
    try:
        return LdapConnection(new_ldap_object(settings))
    except ldap.LDAPError:
        raise Unreachable() from None
