"""A fake Active Directory for tests (SPEC.md 7.2, requirement 27: no real AD in automated tests).

It stands in for the python-ldap connection only (app/ldap_connection.py). The app's real login
rules in app/directory.py (bind name, "who am I?", exactly one entry, objectGUID, direct group
membership by full DN) all run against it unchanged.

Not a test file (no test_ prefix), so pytest does not collect it. Never shipped in the image.
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass, field

from app.directory import BindRejected, TimedOut, Unreachable

NETBIOS = "ADLAB"
GROUP_DN = "CN=taskforge-users,CN=Users,DC=ADlab,DC=local"
OTHER_GROUP_DN = "CN=taskforge-users,OU=Elsewhere,DC=ADlab,DC=local"  # same short name, different group
NESTED_GROUP_DN = "CN=taskforge-nested,CN=Users,DC=ADlab,DC=local"  # itself a member of taskforge-users

ZEKE = uuid.UUID("5f0c2a7e-1d3b-4c8a-9e2f-0a1b2c3d4e5f")
TESTUSER2 = uuid.UUID("a1b2c3d4-e5f6-4a5b-8c7d-9e0f1a2b3c4d")
OUTSIDER = uuid.UUID("0d9e8f7a-6b5c-4d3e-a2f1-0e9d8c7b6a59")
ZEKE_PASSWORD = "zeke-test-password-1"
TESTUSER2_PASSWORD = "testuser2-test-password-2"
OUTSIDER_PASSWORD = "outsider-test-password-3"


@dataclass
class FakeAccount:
    sam: str  # sAMAccountName, as AD stores it
    password: str
    guid: uuid.UUID
    groups: list[str] = field(default_factory=lambda: [GROUP_DN])
    # AD's refusal code even with the right password ("775" locked, "533" disabled, ...).
    bind_subcode: str | None = None
    whoami: str | None = None  # override what "who am I?" answers
    entries: list | None = None  # override what the user search returns

    def entry(self) -> tuple[str, dict]:
        return (
            f"CN={self.sam},CN=Users,DC=ADlab,DC=local",
            {"objectGUID": [self.guid.bytes_le], "memberOf": [g.encode("utf-8") for g in self.groups]},
        )


class FakeDirectory:
    """A tiny AD: accounts by sAMAccountName (case-insensitive). Records every call, but only the
    bind *name*, never the password (except last_password, for the one test that needs it)."""

    def __init__(self, accounts: list[FakeAccount] | None = None):
        self.accounts = {a.sam.lower(): a for a in (accounts or default_accounts())}
        self.unreachable = False  # connecting fails
        self.bind_timeout = False  # the bind is sent, then no answer in time
        self.bind_delay_s = 0.0  # how long each bind takes
        self.calls: list[tuple] = []
        self.last_password: str | None = None
        self._lock = threading.Lock()

    def add(self, account: FakeAccount) -> FakeAccount:
        self.accounts[account.sam.lower()] = account
        return account

    def connect(self, settings) -> "FakeConnection":
        with self._lock:
            self.calls.append(("connect", settings.url))
        if self.unreachable:
            raise Unreachable()
        return FakeConnection(self)

    def bind_calls(self) -> list[str]:
        return [c[1] for c in self.calls if c[0] == "bind"]


class FakeConnection:
    def __init__(self, directory: FakeDirectory):
        self.d = directory
        self.bound: FakeAccount | None = None
        self.closed = False

    def bind(self, name: str, password: str) -> None:
        d = self.d
        with d._lock:
            d.calls.append(("bind", name))
            d.last_password = password
        if d.bind_delay_s:
            time.sleep(d.bind_delay_s)
        if d.bind_timeout:
            raise TimedOut()
        domain, _, sam = name.partition("\\")
        account = d.accounts.get(sam.lower()) if domain.upper() == NETBIOS else None
        if account is None:
            raise BindRejected("525")
        if password != account.password:
            raise BindRejected("52e")
        if account.bind_subcode:
            raise BindRejected(account.bind_subcode)
        self.bound = account

    def whoami(self) -> str:
        with self.d._lock:
            self.d.calls.append(("whoami",))
        if self.bound is None:
            return ""  # anonymous
        if self.bound.whoami is not None:
            return self.bound.whoami
        return f"u:{NETBIOS}\\{self.bound.sam}"

    def search_user(self, base: str, filter_: str, attributes: list[str]):
        with self.d._lock:
            self.d.calls.append(("search", base, filter_))
        match = re.search(r"\(sAMAccountName=([^)]*)\)", filter_)
        wanted = match.group(1).lower() if match else ""
        account = self.d.accounts.get(wanted)
        if account is None:
            return []
        if account.entries is not None:
            return list(account.entries)
        # AD also hands back referrals (no DN) when referrals are off; the app must skip them.
        return [account.entry(), (None, ["ldaps://ForestDnsZones.ADlab.local/DC=ForestDnsZones,DC=ADlab,DC=local"])]

    def close(self) -> None:
        self.closed = True


def default_accounts() -> list[FakeAccount]:
    return [
        FakeAccount("zeke", ZEKE_PASSWORD, ZEKE),
        FakeAccount("testuser2", TESTUSER2_PASSWORD, TESTUSER2),
        FakeAccount("outsider", OUTSIDER_PASSWORD, OUTSIDER, groups=["CN=Domain Users,CN=Users,DC=ADlab,DC=local"]),
    ]


PASSWORDS = {"zeke": ZEKE_PASSWORD, "testuser2": TESTUSER2_PASSWORD, "outsider": OUTSIDER_PASSWORD}
