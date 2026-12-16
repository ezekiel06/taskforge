"""The AD login rules, DN parsing, directory settings and the python-ldap adapter
(SPEC.md 7.2 req 2-8, 22): unit tests for AT2, AT4, AT9, AT10 and AT12.

app/ldap_connection.py imports python-ldap, which has no Windows build. Its call order is checked
here with a stand-in `ldap` module (runs everywhere); its real option values are checked with
real python-ldap (skipped where it is not installed; runs in CI and in the image).
"""
from __future__ import annotations

import importlib
import sys
import types
import uuid

import pytest

from app import directory_settings, dn
from app.directory import (
    AD_BIND_REASONS,
    CONNECT_TIMEOUT_S,
    OPERATION_TIMEOUT_S,
    BindRejected,
    Directory,
    DirectoryError,
    LoginFailed,
    TimedOut,
    Unreachable,
    escape_filter_value,
    subcode_from_message,
)
from app.settings import SettingsError
from tests.conftest import CA_CERT_FILE, DIRECTORY_ENV
from tests.fake_directory import GROUP_DN, ZEKE, ZEKE_PASSWORD, FakeAccount, FakeDirectory

SETTINGS = directory_settings.DirectorySettings(
    url="ldaps://WIN-CKNEPAOE9L0.ADlab.local",
    domain="ADlab.local",
    netbios_domain="ADLAB",
    search_base="DC=ADlab,DC=local",
    group_dn=GROUP_DN,
    ca_cert_file=str(CA_CERT_FILE),
)


def directory(fake: FakeDirectory | None = None) -> tuple[Directory, FakeDirectory]:
    fake = fake or FakeDirectory()
    return Directory(SETTINGS, connect=fake.connect), fake


def refused(d: Directory, username="zeke", password=ZEKE_PASSWORD) -> LoginFailed:
    with pytest.raises(LoginFailed) as exc:
        d.authenticate(username, password)
    return exc.value


# ---------------- Directory.authenticate ----------------

def test_success_returns_the_object_guid_and_username():
    d, fake = directory()
    user = d.authenticate("zeke", ZEKE_PASSWORD)
    assert user.guid == ZEKE
    assert user.username == "zeke"
    assert fake.bind_calls() == ["ADLAB\\zeke"]


def test_object_guid_is_read_little_endian_as_ad_stores_it():
    """AD's objectGUID bytes keep the first three parts little-endian (uuid bytes_le)."""
    raw = bytes.fromhex("7e2a0c5f3b1d8a4c9e2f0a1b2c3d4e5f")
    fake = FakeDirectory()
    acct = fake.accounts["zeke"]
    acct.entries = [("CN=zeke,CN=Users,DC=ADlab,DC=local", {"objectGUID": [raw], "memberOf": [GROUP_DN.encode()]})]
    user = Directory(SETTINGS, connect=fake.connect).authenticate("zeke", ZEKE_PASSWORD)
    assert user.guid == uuid.UUID("5f0c2a7e-1d3b-4c8a-9e2f-0a1b2c3d4e5f")
    assert user.guid != uuid.UUID(bytes=raw)


@pytest.mark.parametrize(
    "guids",
    [[], [b"\x01" * 15], [b"\x01" * 17], [b"\x01" * 16, b"\x02" * 16], ["5f0c2a7e1d3b4c8a9e2f0a1b2c3d4e5f"], [None]],
    ids=["missing", "15-bytes", "17-bytes", "two-values", "text-not-bytes", "none"],
)
def test_bad_object_guid_is_refused(guids):
    fake = FakeDirectory()
    fake.accounts["zeke"].entries = [("CN=zeke,CN=Users,DC=ADlab,DC=local", {"objectGUID": guids, "memberOf": [GROUP_DN]})]
    assert refused(Directory(SETTINGS, connect=fake.connect)).reason == "account entry has no valid objectGUID"


def test_attribute_names_are_not_case_sensitive():
    fake = FakeDirectory()
    fake.accounts["zeke"].entries = [
        ("CN=zeke,CN=Users,DC=ADlab,DC=local", {"OBJECTGUID": [ZEKE.bytes_le], "memberof": [GROUP_DN.encode()]})
    ]
    assert Directory(SETTINGS, connect=fake.connect).authenticate("zeke", ZEKE_PASSWORD).guid == ZEKE


def test_member_of_as_text_or_bytes_both_work_and_bad_bytes_are_skipped():
    fake = FakeDirectory()
    fake.accounts["zeke"].entries = [
        ("CN=zeke,CN=Users,DC=ADlab,DC=local", {"objectGUID": [ZEKE.bytes_le], "memberOf": [b"\xff\xfe", GROUP_DN]})
    ]
    assert Directory(SETTINGS, connect=fake.connect).authenticate("zeke", ZEKE_PASSWORD).guid == ZEKE


def test_group_dn_that_is_not_a_valid_dn_never_matches():
    fake = FakeDirectory()
    fake.accounts["zeke"].groups = ["not a dn", "CN=taskforge-users,CN=Users,DC=ADlab,DC=local\\"]
    assert refused(Directory(SETTINGS, connect=fake.connect)).reason == "not in group"


@pytest.mark.parametrize("subcode,reason", sorted(AD_BIND_REASONS.items()))
def test_every_ad_bind_subcode_maps_to_its_reason_and_counts(subcode, reason):
    fake = FakeDirectory()
    fake.accounts["zeke"].bind_subcode = subcode
    exc = refused(Directory(SETTINGS, connect=fake.connect))
    assert exc.reason == reason
    assert exc.counts is True
    assert exc.unavailable is False


def test_unknown_or_missing_subcode_counts_as_wrong_password():
    for code in (None, "999", "zzz"):
        exc = refused(Directory(SETTINGS, connect=lambda s, c=code: _RejectingConn(c)))
        assert exc.reason == "wrong password" and exc.counts


class _RejectingConn:
    def __init__(self, code):
        self.code, self.closed = code, False

    def bind(self, name, password):
        raise BindRejected(self.code)

    def close(self):
        self.closed = True


def test_subcode_is_case_insensitive():
    assert BindRejected("52E").subcode == "52e"


class _ScriptedConn:
    """A connection whose steps raise what the test says."""

    def __init__(self, bind=None, whoami=None, search=None, close=None):
        self.raises = {"bind": bind, "whoami": whoami, "search": search, "close": close}
        self.closed = False
        self.calls = []

    def _step(self, name):
        self.calls.append(name)
        if self.raises[name]:
            raise self.raises[name]

    def bind(self, name, password):
        self._step("bind")

    def whoami(self):
        self._step("whoami")
        return "u:ADLAB\\zeke"

    def search_user(self, base, filter_, attributes):
        self._step("search")
        return [("CN=zeke,CN=Users,DC=ADlab,DC=local", {"objectGUID": [ZEKE.bytes_le], "memberOf": [GROUP_DN]})]

    def close(self):
        self.closed = True
        self._step("close")


@pytest.mark.parametrize(
    "where,error,reason,counts",
    [
        ("bind", Unreachable(), "directory unreachable", False),
        ("bind", TimedOut(), "directory timed out", True),
        ("bind", DirectoryError("x"), "directory error during login", True),
        ("whoami", TimedOut(), "directory error after login", False),
        ("whoami", Unreachable(), "directory error after login", False),
        ("search", DirectoryError("x"), "directory error after login", False),
    ],
)
def test_directory_failures_say_unavailable_and_count_only_after_a_bind_was_sent(where, error, reason, counts):
    conn = _ScriptedConn(**{where: error})
    exc = refused(Directory(SETTINGS, connect=lambda s: conn))
    assert (exc.reason, exc.counts, exc.unavailable) == (reason, counts, True)
    assert conn.closed


@pytest.mark.parametrize("error", [Unreachable(), TimedOut(), DirectoryError("x")])
def test_failure_to_connect_is_unavailable_and_does_not_count(error):
    def connect(settings):
        raise error

    exc = refused(Directory(SETTINGS, connect=connect))
    assert (exc.reason, exc.counts, exc.unavailable) == ("directory unreachable", False, True)


def test_connection_is_closed_after_success_and_a_failing_close_is_ignored():
    conn = _ScriptedConn(close=RuntimeError("close failed"))
    assert Directory(SETTINGS, connect=lambda s: conn).authenticate("zeke", ZEKE_PASSWORD).guid == ZEKE
    assert conn.closed


def test_connection_is_closed_after_a_refused_bind():
    conn = _RejectingConn("52e")
    refused(Directory(SETTINGS, connect=lambda s: conn))
    assert conn.closed


@pytest.mark.parametrize("password", ["", "   ", "\t\n"])
def test_directory_itself_never_binds_an_empty_password(password):
    d, fake = directory()
    exc = refused(d, password=password)
    assert exc.reason == "empty password" and exc.counts is False
    assert fake.calls == []


def test_nothing_after_the_bind_when_whoami_is_wrong():
    fake = FakeDirectory()
    fake.accounts["zeke"].whoami = ""
    refused(Directory(SETTINGS, connect=fake.connect))
    assert [c[0] for c in fake.calls] == ["connect", "bind", "whoami"]


def test_unknown_user_reason_from_ad():
    d, _ = directory()
    exc = refused(d, username="nobody")
    assert exc.reason == "unknown user" and exc.counts


MARKER_TEXT = "Never-In-Exception-7d"  # a made-up test value, not a real password


def test_login_failed_never_carries_the_password():
    d, _ = directory()
    exc = refused(d, password=MARKER_TEXT)
    assert MARKER_TEXT not in repr(exc) and MARKER_TEXT not in str(exc)


# ---------------- search filter escaping and AD bind messages ----------------

@pytest.mark.parametrize(
    "value,escaped",
    [("zeke", "zeke"), ("*", "\\2a"), ("(", "\\28"), (")", "\\29"), ("\\", "\\5c"), ("\x00", "\\00"),
     ("a*)(uid=*", "a\\2a\\29\\28uid=\\2a"), ("", "")],
)
def test_escape_filter_value(value, escaped):
    assert escape_filter_value(value) == escaped


@pytest.mark.parametrize(
    "message,code",
    [
        ("80090308: LdapErr: DSID-0C09044E, comment: AcceptSecurityContext error, data 52e, v4563", "52e"),
        ("Invalid credentials 80090308: LdapErr: ... data 775, v4563", "775"),
        ("... data 52E, v4563", "52e"),
        ("no code here", None),
        ("", None),
        (None, None),
    ],
)
def test_subcode_from_message(message, code):
    assert subcode_from_message(message) == code


def test_timeouts_are_the_spec_values():
    assert CONNECT_TIMEOUT_S == 5
    assert OPERATION_TIMEOUT_S == 10


# ---------------- DN parsing (app/dn.py) ----------------

@pytest.mark.parametrize(
    "a,b",
    [
        (GROUP_DN, GROUP_DN.upper()),
        (GROUP_DN, "cn=taskforge-users, cn=users, dc=adlab, dc=local"),
        (GROUP_DN, " CN = taskforge-users , CN = Users , DC = ADlab , DC = local "),
        ("CN=a\\,b,DC=x,DC=y", "CN=a\\2Cb,DC=x,DC=y"),
        ("CN=a\\2cb,DC=x", "CN=a\\,b,DC=x"),
        ("CN=caf\\C3\\A9,DC=x", "CN=café,DC=x"),
        ("CN=a+OU=b,DC=x", "OU=b+CN=a,DC=x"),
        ("CN=trail\\ ,DC=x", "CN=trail\\20,DC=x"),
        ("CN=a\\=b,DC=x", "CN=a\\3db,DC=x"),
    ],
)
def test_dn_same(a, b):
    assert dn.same(a, b)
    assert dn.same(b, a)


@pytest.mark.parametrize(
    "a,b",
    [
        (GROUP_DN, "CN=taskforge-users,OU=Elsewhere,DC=ADlab,DC=local"),
        (GROUP_DN, "CN=taskforge-users,CN=Users,DC=ADlab,DC=com"),
        (GROUP_DN, "CN=taskforge-users"),
        (GROUP_DN, GROUP_DN + ",DC=extra"),
        (GROUP_DN, "OU=taskforge-users,CN=Users,DC=ADlab,DC=local"),
        ("CN=a\\,b,DC=x", "CN=a,CN=b,DC=x"),
        ("CN=trail\\ ,DC=x", "CN=trail,DC=x"),
        (GROUP_DN, "not a dn"),
        ("not a dn", "not a dn"),
        ("", ""),
    ],
)
def test_dn_not_same(a, b):
    assert not dn.same(a, b)


@pytest.mark.parametrize(
    "text",
    [
        "", "   ", "no equals sign", "CN=", "=value", "CN=x,", ",CN=x", "CN=x,,DC=y", "CN=x\\",
        "CN=x\\q", "CN=#04024869", "1CN=x", "C N=x", "CN=x\x00", "CN=" + "a" * 1100, "CN=\\ff\\fe",
        "CN=x+", "cn=x;DC=y=z\\",
    ],
    ids=lambda t: repr(t)[:30],
)
def test_dn_parse_refuses_malformed(text):
    with pytest.raises(dn.DNError):
        dn.parse(text)


@pytest.mark.parametrize("value", [None, 123, b"CN=x", ["CN=x"]])
def test_dn_parse_refuses_wrong_types(value):
    with pytest.raises(dn.DNError):
        dn.parse(value)
    assert dn.same(value, "CN=x") is False


def test_dn_value_with_ldap_filter_characters_is_just_text():
    parsed = dn.parse("CN=x)(objectClass=*,DC=ADlab,DC=local")
    assert parsed[0] == (("cn", "x)(objectclass=*"),)
    assert not dn.same("CN=x)(objectClass=*,DC=ADlab,DC=local", GROUP_DN)


def test_dn_domain_components():
    assert dn.domain_components(dn.parse(GROUP_DN)) == ("adlab", "local")
    assert dn.domain_components(dn.parse("DC=a,CN=b,DC=c")) == ("c",)
    assert dn.domain_components(dn.parse("CN=b")) == ()
    assert dn.domain_components(dn.parse("CN=b,DC=x+CN=y,DC=z")) == ("z",)


# ---------------- directory settings (AT10, unit) ----------------

@pytest.fixture
def env(monkeypatch):
    for name, value in DIRECTORY_ENV.items():
        monkeypatch.setenv(name, value)

    def set_(name, value):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    return set_


def load_error(env, name, value) -> str:
    env(name, value)
    with pytest.raises(SettingsError) as exc:
        directory_settings.load()
    return str(exc.value)


def test_settings_load_the_test_values(env):
    s = directory_settings.load()
    assert s.url == "ldaps://win-cknepaoe9l0.adlab.local"
    assert s.netbios_domain == "ADLAB"
    assert s.group_dn == GROUP_DN
    assert s.ca_cert_file == str(CA_CERT_FILE)


@pytest.mark.parametrize("name", directory_settings.VARS)
@pytest.mark.parametrize("value", [None, "", "   "], ids=["unset", "empty", "spaces"])
def test_settings_missing_each_variable_is_named(env, name, value):
    assert name in load_error(env, name, value)


@pytest.mark.parametrize(
    "url",
    ["ldap://WIN-CKNEPAOE9L0.ADlab.local", "LDAP://WIN-CKNEPAOE9L0.ADlab.local", "ldapi:///var/run/ldap",
     "http://dc.ADlab.local", "WIN-CKNEPAOE9L0.ADlab.local", "ldap+starttls://dc.ADlab.local", "ldaps:dc.ADlab.local"],
)
def test_settings_refuse_anything_but_ldaps(env, url):
    assert "ldaps://" in load_error(env, "LDAP_URL", url)


@pytest.mark.parametrize(
    "url",
    ["ldaps://", "ldaps://dc", "ldaps://dc.ADlab.local:99999", "ldaps://dc.ADlab.local:0",
     "ldaps://dc.ADlab.local:abc", "ldaps://dc.ADlab.local/DC=ADlab", "ldaps://dc.ADlab.local?x",
     "ldaps://dc.ADlab.local#x", "ldaps://bad_host.ADlab.local", "ldaps://dc.ADlab.local ldaps://evil.local",
     "ldaps://-dc.ADlab.local"],
)
def test_settings_refuse_bad_ldaps_urls(env, url):
    load_error(env, "LDAP_URL", url)


@pytest.mark.parametrize("port", [389, 3268, 3269, 637, 443, 1])
def test_settings_refuse_any_port_but_636(env, port):
    assert "636" in load_error(env, "LDAP_URL", f"ldaps://dc.ADlab.local:{port}")


def test_settings_url_with_a_password_is_refused_without_showing_it(env):
    message = load_error(env, "LDAP_URL", "ldaps://admin:S3cr3t-Url-Pw@dc.ADlab.local")
    assert "S3cr3t-Url-Pw" not in message


@pytest.mark.parametrize("url,expected", [
    ("ldaps://dc.ADlab.local", "ldaps://dc.adlab.local"),
    ("LDAPS://DC.ADlab.local:636", "ldaps://dc.adlab.local:636"),
    ("ldaps://WIN-CKNEPAOE9L0.ADlab.local", "ldaps://win-cknepaoe9l0.adlab.local"),
    ("ldaps://dc.ADlab.local/", "ldaps://dc.adlab.local"),
])
def test_settings_good_ldaps_urls(env, url, expected):
    env("LDAP_URL", url)
    assert directory_settings.load().url == expected


@pytest.mark.parametrize("domain", ["ADlab", "-ADlab.local", "AD lab.local", "ADlab..local", "ADlab.local'--", "<b>.local"])
def test_settings_refuse_bad_domain(env, domain):
    assert "LDAP_DOMAIN" in load_error(env, "LDAP_DOMAIN", domain)


@pytest.mark.parametrize("netbios", ["AD LAB", "AD\\LAB", "ADLAB\\zeke", "A" * 16, "-ADLAB", "AD@LAB", "AD.LAB"])
def test_settings_refuse_bad_netbios_name(env, netbios):
    assert "LDAP_NETBIOS_DOMAIN" in load_error(env, "LDAP_NETBIOS_DOMAIN", netbios)


@pytest.mark.parametrize(
    "name,value",
    [
        ("LDAP_SEARCH_BASE", "DC=other,DC=local"),
        ("LDAP_SEARCH_BASE", "DC=ADlab,DC=com"),
        ("LDAP_SEARCH_BASE", "DC=local"),
        ("LDAP_GROUP_DN", "CN=taskforge-users,CN=Users,DC=ADlab,DC=com"),
        ("LDAP_GROUP_DN", "CN=taskforge-users,CN=Users"),
        ("LDAP_GROUP_DN", "CN=taskforge-users,DC=ADlab,DC=local,CN=x"),
    ],
)
def test_settings_refuse_dn_not_ending_in_the_domain(env, name, value):
    message = load_error(env, name, value)
    assert name in message and "DC=" in message


@pytest.mark.parametrize("name", ["LDAP_SEARCH_BASE", "LDAP_GROUP_DN"])
@pytest.mark.parametrize("value", ["not a dn", "CN=x\\", "CN=#0401", "CN=", "CN=x,,DC=ADlab,DC=local"])
def test_settings_refuse_malformed_dn(env, name, value):
    assert name in load_error(env, name, value)


def test_settings_dc_compare_ignores_case(env):
    env("LDAP_SEARCH_BASE", "dc=adlab,dc=LOCAL")
    env("LDAP_GROUP_DN", "cn=taskforge-users,cn=users,DC=ADLAB,dc=local")
    directory_settings.load()


def test_settings_missing_ca_file(env, tmp_path):
    message = load_error(env, "LDAP_CA_CERT_FILE", str(tmp_path / "missing.pem"))
    assert "LDAP_CA_CERT_FILE" in message


def test_settings_ca_path_that_is_a_folder(env, tmp_path):
    assert "LDAP_CA_CERT_FILE" in load_error(env, "LDAP_CA_CERT_FILE", str(tmp_path))


@pytest.mark.parametrize("content", [b"", b"not a certificate", b"-----BEGIN PRIVATE KEY-----\nabc\n"],
                         ids=["empty", "text", "private-key"])
def test_settings_ca_file_that_is_not_a_pem_certificate(env, tmp_path, content):
    path = tmp_path / "ca.pem"
    path.write_bytes(content)
    assert "PEM" in load_error(env, "LDAP_CA_CERT_FILE", str(path))


def test_settings_ca_file_too_large(env, tmp_path):
    path = tmp_path / "ca.pem"
    path.write_bytes(b"-----BEGIN CERTIFICATE-----\n" + b"A" * 1_100_000)
    assert "too large" in load_error(env, "LDAP_CA_CERT_FILE", str(path))


# ---------------- AT12: the python-ldap adapter, with a stand-in ldap module ----------------

class _Recorder:
    """Records every call made on the stand-in ldap module and its connection objects."""

    def __init__(self):
        self.log: list[tuple] = []


def _fake_ldap_module(rec: _Recorder, conn_factory=None) -> types.ModuleType:
    m = types.ModuleType("ldap")

    class LDAPError(Exception):
        pass

    for name in ("SERVER_DOWN", "CONNECT_ERROR", "TIMEOUT", "INVALID_CREDENTIALS", "OTHER"):
        setattr(m, name, type(name, (LDAPError,), {}))
    m.LDAPError = LDAPError
    for i, name in enumerate(
        ["OPT_PROTOCOL_VERSION", "OPT_REFERRALS", "OPT_NETWORK_TIMEOUT", "OPT_TIMEOUT", "OPT_X_TLS_REQUIRE_CERT",
         "OPT_X_TLS_CACERTFILE", "OPT_X_TLS_PROTOCOL_MIN", "OPT_X_TLS_NEWCTX", "OPT_X_TLS_CACERTDIR",
         "OPT_X_TLS_CERTFILE", "OPT_X_TLS_KEYFILE"]
    ):
        setattr(m, name, f"<{name}>")
    m.VERSION3 = 3
    m.OPT_X_TLS_DEMAND = "<DEMAND>"
    m.OPT_X_TLS_NEVER = "<NEVER>"
    m.OPT_X_TLS_ALLOW = "<ALLOW>"
    m.OPT_X_TLS_PROTOCOL_TLS1_2 = "<TLS1_2>"
    m.SCOPE_SUBTREE = "<SUBTREE>"

    class FakeLDAPObject:
        def __init__(self, url):
            object.__setattr__(self, "url", url)

        def __setattr__(self, name, value):
            rec.log.append(("conn-attr", name, value))
            object.__setattr__(self, name, value)

        def set_option(self, opt, value):
            rec.log.append(("conn", opt, value))

        def start_tls_s(self):
            rec.log.append(("start_tls_s",))

        def simple_bind_s(self, name, password):
            rec.log.append(("bind", name))

        def whoami_s(self):
            rec.log.append(("whoami",))
            return "u:ADLAB\\zeke"

        def search_ext_s(self, base, scope, filter_, attrs, **kwargs):
            rec.log.append(("search", base, scope, filter_, tuple(attrs)))
            rec.log.append(("search-kwargs", kwargs))
            return [("CN=zeke,CN=Users,DC=ADlab,DC=local", {"objectGUID": [ZEKE.bytes_le], "memberOf": [GROUP_DN.encode()]})]

        def unbind_s(self):
            rec.log.append(("unbind",))

    def initialize(url, *args, **kwargs):
        rec.log.append(("initialize", url))
        return (conn_factory or FakeLDAPObject)(url)

    def global_set_option(opt, value):
        rec.log.append(("GLOBAL set_option", opt, value))

    m.initialize = initialize
    m.set_option = global_set_option
    m.FakeLDAPObject = FakeLDAPObject
    return m


@pytest.fixture
def stand_in(monkeypatch):
    """app.ldap_connection imported fresh against a stand-in `ldap` module; restored afterwards."""
    rec = _Recorder()
    fake = _fake_ldap_module(rec)
    monkeypatch.setitem(sys.modules, "ldap", fake)
    monkeypatch.delitem(sys.modules, "app.ldap_connection", raising=False)
    module = importlib.import_module("app.ldap_connection")
    yield types.SimpleNamespace(module=module, ldap=fake, rec=rec)
    sys.modules.pop("app.ldap_connection", None)


def _option_calls(rec):
    return [entry for entry in rec.log if entry[0] in ("conn", "GLOBAL set_option")]


def test_at12_every_option_is_set_on_the_connection_never_globally(stand_in):
    stand_in.module.new_ldap_object(SETTINGS)
    assert not any(e[0] == "GLOBAL set_option" for e in stand_in.rec.log)
    opts = {e[1]: e[2] for e in stand_in.rec.log if e[0] == "conn"}
    L = stand_in.ldap
    assert opts == {
        L.OPT_PROTOCOL_VERSION: L.VERSION3,
        L.OPT_REFERRALS: 0,
        L.OPT_NETWORK_TIMEOUT: 5,
        L.OPT_TIMEOUT: 10,
        L.OPT_X_TLS_REQUIRE_CERT: L.OPT_X_TLS_DEMAND,
        L.OPT_X_TLS_CACERTFILE: str(CA_CERT_FILE),
        L.OPT_X_TLS_PROTOCOL_MIN: L.OPT_X_TLS_PROTOCOL_TLS1_2,
        L.OPT_X_TLS_NEWCTX: 0,
    }


def test_at12_new_tls_context_is_the_last_option_set(stand_in):
    stand_in.module.new_ldap_object(SETTINGS)
    calls = _option_calls(stand_in.rec)
    assert calls[-1][1] == stand_in.ldap.OPT_X_TLS_NEWCTX
    assert sum(1 for c in calls if c[1] == stand_in.ldap.OPT_X_TLS_NEWCTX) == 1


def test_at12_each_option_is_set_once(stand_in):
    stand_in.module.new_ldap_object(SETTINGS)
    names = [c[1] for c in _option_calls(stand_in.rec)]
    assert len(names) == len(set(names))


def test_at12_python_ldap_result_wait_is_the_operation_limit(stand_in):
    conn = stand_in.module.new_ldap_object(SETTINGS)
    assert conn.timeout == 10


def test_at12_initialize_gets_the_ldaps_url_and_nothing_is_sent_yet(stand_in):
    stand_in.module.new_ldap_object(SETTINGS)
    assert stand_in.rec.log[0] == ("initialize", SETTINGS.url)
    assert not any(e[0] in ("bind", "start_tls_s", "whoami", "search") for e in stand_in.rec.log)


@pytest.mark.parametrize("url", ["ldap://dc.ADlab.local", "LDAP://dc.ADlab.local", "ldapi:///x", "dc.ADlab.local"])
def test_at12_connect_refuses_a_non_ldaps_url_without_initializing(stand_in, url):
    settings = directory_settings.DirectorySettings(**{**SETTINGS.__dict__, "url": url})
    with pytest.raises(Unreachable):
        stand_in.module.connect(settings)
    assert stand_in.rec.log == []


def test_at2_full_login_through_the_adapter_binds_as_netbios_name_and_never_starts_tls(stand_in):
    user = Directory(SETTINGS, connect=stand_in.module.connect).authenticate("zeke", ZEKE_PASSWORD)
    assert user.guid == ZEKE
    log = stand_in.rec.log
    assert ("bind", "ADLAB\\zeke") in log
    assert not any(e[0] == "start_tls_s" for e in log)
    assert log[0] == ("initialize", "ldaps://WIN-CKNEPAOE9L0.ADlab.local")
    # Every setting is made before the bind.
    bind_at = log.index(("bind", "ADLAB\\zeke"))
    assert all(log.index(e) < bind_at for e in log if e[0] == "conn")
    search = next(e for e in log if e[0] == "search")
    assert search[1:] == ("DC=ADlab,DC=local", "<SUBTREE>",
                          "(&(objectCategory=person)(objectClass=user)(sAMAccountName=zeke))", ("objectGUID", "memberOf"))
    assert log[-1] == ("unbind",)
    # search_ext_s ignores conn.timeout, so the 10-second limit must be passed to it (req 3).
    (kwargs,) = [e[1] for e in log if e[0] == "search-kwargs"]
    assert kwargs.get("timeout") == 10


def test_at12_adapter_refuses_an_empty_password(stand_in):
    conn = stand_in.module.LdapConnection(stand_in.ldap.FakeLDAPObject("ldaps://x"))
    with pytest.raises(ValueError):
        conn.bind("ADLAB\\zeke", "")
    assert not any(e[0] == "bind" for e in stand_in.rec.log)


class _Raising:
    def __init__(self, exc):
        self.exc = exc

    def simple_bind_s(self, name, password):
        raise self.exc

    def whoami_s(self):
        raise self.exc

    def search_ext_s(self, *args, **kwargs):
        raise self.exc

    def unbind_s(self):
        raise self.exc


def test_at12_adapter_maps_library_errors(stand_in):
    L, mod = stand_in.ldap, stand_in.module
    cases = [
        (L.INVALID_CREDENTIALS({"desc": "Invalid credentials", "info": "80090308: LdapErr: ... data 775, v4563"}),
         BindRejected),
        (L.SERVER_DOWN({"desc": "Can't contact LDAP server"}), Unreachable),
        (L.CONNECT_ERROR({"desc": "Connect error"}), Unreachable),
        (L.TIMEOUT({"desc": "Timed out"}), TimedOut),
        (L.OTHER({"desc": "Other"}), DirectoryError),
    ]
    for exc, expected in cases:
        conn = mod.LdapConnection(_Raising(exc))
        with pytest.raises(expected) as caught:
            conn.bind("ADLAB\\zeke", "Adapter-Pw-31")
        assert "Adapter-Pw-31" not in repr(caught.value)
        if expected is BindRejected:
            assert caught.value.subcode == "775"
        if expected is not BindRejected:
            with pytest.raises(expected):
                conn.whoami()
            with pytest.raises(expected):
                conn.search_user("DC=x", "(x=y)", ["a"])
        conn.close()  # never raises


def test_at12_initialize_failure_is_unreachable(monkeypatch, stand_in):
    def boom(url, *a, **k):
        raise stand_in.ldap.OTHER({"desc": "bad"})

    monkeypatch.setattr(stand_in.ldap, "initialize", boom)
    with pytest.raises(Unreachable):
        stand_in.module.connect(SETTINGS)


# ---------------- AT12: real python-ldap (CI and the image; skipped where not installed) ----------------

@pytest.fixture
def real_ldap():
    ldap = pytest.importorskip("ldap")
    sys.modules.pop("app.ldap_connection", None)
    module = importlib.import_module("app.ldap_connection")
    assert module.ldap is ldap
    return ldap, module


def test_at12_real_python_ldap_option_values(real_ldap):
    ldap, module = real_ldap
    conn = module.new_ldap_object(SETTINGS)
    assert conn.get_option(ldap.OPT_X_TLS_REQUIRE_CERT) == ldap.OPT_X_TLS_DEMAND
    assert conn.get_option(ldap.OPT_X_TLS_CACERTFILE) == str(CA_CERT_FILE)
    assert conn.get_option(ldap.OPT_X_TLS_PROTOCOL_MIN) == ldap.OPT_X_TLS_PROTOCOL_TLS1_2
    assert conn.get_option(ldap.OPT_REFERRALS) == 0
    assert conn.get_option(ldap.OPT_NETWORK_TIMEOUT) == 5
    assert conn.get_option(ldap.OPT_TIMEOUT) == 10
    assert conn.get_option(ldap.OPT_PROTOCOL_VERSION) == ldap.VERSION3
    assert conn.timeout == 10


def test_at12_real_python_ldap_leaves_process_defaults_alone(real_ldap):
    ldap, module = real_ldap
    before = {opt: ldap.get_option(opt) for opt in (ldap.OPT_X_TLS_REQUIRE_CERT, ldap.OPT_REFERRALS)}
    module.new_ldap_object(SETTINGS)
    after = {opt: ldap.get_option(opt) for opt in before}
    assert after == before


def test_at12_real_python_ldap_unreachable_dc_is_unavailable_quickly(real_ldap):
    """Nothing listens on 127.0.0.1:1: the bind fails fast as 'unavailable', never as a crash."""
    import time

    ldap, module = real_ldap
    settings = directory_settings.DirectorySettings(**{**SETTINGS.__dict__, "url": "ldaps://localhost.localdomain:1"})
    start = time.monotonic()
    with pytest.raises(LoginFailed) as exc:
        Directory(settings, connect=module.connect).authenticate("zeke", ZEKE_PASSWORD)
    assert exc.value.unavailable is True
    assert time.monotonic() - start < 20
