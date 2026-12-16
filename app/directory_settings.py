"""Active Directory settings, read only from environment variables (SPEC.md 7.2, requirement 22).

No defaults: a missing, bad or unreadable setting stops the app at startup with a clear error.
None of these is a secret. The app never holds an AD password (no service account).

    LDAP_URL             ldaps://WIN-CKNEPAOE9L0.ADlab.local   (must be ldaps://, req 2)
    LDAP_DOMAIN          ADlab.local
    LDAP_NETBIOS_DOMAIN  ADLAB            (the bind name is ADLAB\\<username>, req 4)
    LDAP_SEARCH_BASE     DC=ADlab,DC=local
    LDAP_GROUP_DN        CN=taskforge-users,CN=Users,DC=ADlab,DC=local
    LDAP_CA_CERT_FILE    path to the ADlab CA certificate (PEM)
"""
from __future__ import annotations

import os
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from app import dn
from app.settings import SettingsError

VARS = ("LDAP_URL", "LDAP_DOMAIN", "LDAP_NETBIOS_DOMAIN", "LDAP_SEARCH_BASE", "LDAP_GROUP_DN", "LDAP_CA_CERT_FILE")
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
NETBIOS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,14}$")
CA_FILE_MAX_BYTES = 1_000_000
PEM_MARKER = b"-----BEGIN CERTIFICATE-----"


@dataclass(frozen=True)
class DirectorySettings:
    url: str  # ldaps://host[:port], nothing else
    domain: str
    netbios_domain: str
    search_base: str
    group_dn: str
    ca_cert_file: str


def _parse_url(text: str) -> str:
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError:
        raise SettingsError("LDAP_URL is not a valid address.") from None
    if parts.scheme.lower() != "ldaps":
        # SPEC 7.2 req 2: LDAPS (port 636) only. Plain LDAP and StartTLS are never used.
        raise SettingsError("LDAP_URL must start with ldaps:// (plain LDAP is never used).")
    host = parts.hostname or ""
    if not host or not DOMAIN_RE.match(host):
        raise SettingsError("LDAP_URL must name the domain controller by its full name, e.g. ldaps://dc.example.local.")
    if parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise SettingsError("LDAP_URL must be only ldaps://<host> or ldaps://<host>:<port>.")
    if port is not None and port != 636:
        raise SettingsError("LDAP_URL may only use port 636 (LDAPS, SPEC 7.2 req 2), or leave the port out.")
    return f"ldaps://{host}" + (f":{port}" if port else "")


def _parse_dn(name: str, text: str) -> dn.DN:
    try:
        return dn.parse(text)
    except dn.DNError as exc:
        raise SettingsError(f"{name} is not a valid DN: {exc}.") from None


def _check_ca_file(text: str) -> str:
    path = Path(text)
    try:
        if not path.is_file():
            raise SettingsError(f"LDAP_CA_CERT_FILE: no file at {text!r}.")
        if path.stat().st_size > CA_FILE_MAX_BYTES:
            raise SettingsError("LDAP_CA_CERT_FILE is too large to be a CA certificate.")
        content = path.read_bytes()
    except OSError:
        raise SettingsError(f"LDAP_CA_CERT_FILE: can't read {text!r}.") from None
    if PEM_MARKER not in content:
        raise SettingsError("LDAP_CA_CERT_FILE must be a PEM certificate (-----BEGIN CERTIFICATE-----).")
    return str(path)


def load() -> DirectorySettings:
    """Read and check every directory setting. Raises SettingsError naming what is wrong."""
    values = {name: os.environ.get(name, "").strip() for name in VARS}
    missing = [name for name in VARS if not values[name]]
    if missing:
        raise SettingsError(
            f"Missing directory settings: {', '.join(missing)}. "
            "Set them as environment variables (see .env.example)."
        )
    url = _parse_url(values["LDAP_URL"])
    domain = values["LDAP_DOMAIN"]
    if not DOMAIN_RE.match(domain):
        raise SettingsError("LDAP_DOMAIN must be a domain name such as ADlab.local.")
    netbios = values["LDAP_NETBIOS_DOMAIN"]
    if not NETBIOS_RE.match(netbios):
        raise SettingsError("LDAP_NETBIOS_DOMAIN must be 1-15 letters, digits or '-', such as ADLAB.")
    expected_dcs = tuple(part.casefold() for part in domain.split("."))
    base = _parse_dn("LDAP_SEARCH_BASE", values["LDAP_SEARCH_BASE"])
    group = _parse_dn("LDAP_GROUP_DN", values["LDAP_GROUP_DN"])
    # A typo in either DN would refuse every login; catch it at startup instead.
    for name, parsed in (("LDAP_SEARCH_BASE", base), ("LDAP_GROUP_DN", group)):
        if dn.domain_components(parsed)[-len(expected_dcs):] != expected_dcs:
            raise SettingsError(f"{name} must end with the DC= parts of LDAP_DOMAIN ({domain}).")
    return DirectorySettings(
        url=url,
        domain=domain,
        netbios_domain=netbios,
        search_base=values["LDAP_SEARCH_BASE"],
        group_dn=values["LDAP_GROUP_DN"],
        ca_cert_file=_check_ca_file(values["LDAP_CA_CERT_FILE"]),
    )
