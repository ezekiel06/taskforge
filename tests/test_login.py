"""Login through the real login page against the fake directory (SPEC.md 7.2 req 1-10).

Covers AT1-AT9 and the in-process part of AT11. The fake AD is tests/fake_directory.py; the
`fake_directory` fixture (conftest.py) is the one the in-process app talks to.
"""
from __future__ import annotations

import threading
import time
import uuid

import pytest

from app import db
from tests import ad_helpers as h
from tests.fake_directory import (
    GROUP_DN,
    NESTED_GROUP_DN,
    OTHER_GROUP_DN,
    OUTSIDER_PASSWORD,
    TESTUSER2,
    ZEKE,
    ZEKE_PASSWORD,
    FakeAccount,
)
from tests.helpers import AuthedClient, csrf_from


def add_task_as(owner: uuid.UUID, text: str) -> None:
    db.add_task(owner, text, "")


# ---------------- AT1: not logged in ----------------

SECRET_TASK = "secret-task-text-7f3a"

GET_PAGES = ["/", "/tasks/1/edit", "/docs", "/openapi.json", "/redoc", "/no-such-page"]
POSTS = [
    ("/tasks", {"text": "added while logged out", "notes": ""}),
    ("/tasks/1/done", {}),
    ("/tasks/1/not-done", {}),
    ("/tasks/1/delete", {}),
    ("/tasks/1/edit", {"text": "changed while logged out", "notes": ""}),
    ("/logout", {}),
]


@pytest.fixture
def zekes_task(postgres):
    add_task_as(ZEKE, SECRET_TASK)
    return SECRET_TASK


@pytest.mark.parametrize("path", GET_PAGES)
def test_at1_logged_out_get_goes_to_login_without_task_text(zekes_task, path):
    r = h.client().get(path, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    assert SECRET_TASK not in r.text


@pytest.mark.parametrize("path,data", POSTS, ids=[p for p, _ in POSTS])
def test_at1_logged_out_post_is_refused_and_changes_nothing(postgres, zekes_task, path, data):
    before = h.table_text(postgres, "tasks")
    r = h.client().post(path, data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert SECRET_TASK not in r.text
    assert h.table_text(postgres, "tasks") == before


def test_at1_logged_out_reorder_gets_401(postgres, zekes_task):
    before = h.table_text(postgres, "tasks")
    r = h.client().post("/tasks/reorder", json={"ids": [1]})
    assert r.status_code == 401
    assert SECRET_TASK not in r.text
    assert h.table_text(postgres, "tasks") == before


def test_at1_logged_out_with_made_up_cookie_is_still_refused(zekes_task):
    c = h.client()
    c.cookies.set("taskforge_session", "made-up-session-id-" + "x" * 40)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert SECRET_TASK not in r.text


def test_at1_pre_login_session_cannot_open_task_pages(zekes_task):
    c = h.client()
    h.login_token(c)  # holds a pre-login session now
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert SECRET_TASK not in r.text


def test_at1_health_answers_without_login_and_shows_no_data(zekes_task):
    r = h.client().get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_at1_static_traversal_does_not_leak_app_files():
    r = h.client().get("/static/..%2F..%2Fmain.py")
    assert r.status_code in (400, 404)
    assert "LOGIN_FAILED" not in r.text


@pytest.mark.parametrize(
    "query",
    ["?next=https://evil.example/", "?next=//evil.example", "?redirect=/tasks/1/edit", "?return_to=http://x"],
)
def test_at1_redirect_target_in_url_is_ignored_after_login(query):
    c = h.client()
    token = h.login_token(c)
    r = c.post(
        "/login" + query,
        data={"username": "zeke", "password": ZEKE_PASSWORD, "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/"


def test_at1_redirect_target_in_form_is_ignored_after_login():
    c = h.client()
    token = h.login_token(c)
    r = c.post(
        "/login",
        data={"username": "zeke", "password": ZEKE_PASSWORD, "csrf_token": token, "next": "https://evil.example/"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/"


def test_at1_login_page_when_logged_in_goes_home():
    c = AuthedClient(h.main.app)
    r = c.get("/login?next=https://evil.example/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


# ---------------- AT2: the right password, a direct member ----------------

def test_at2_member_logs_in_and_sees_own_tasks(fake_directory):
    add_task_as(ZEKE, "zekes own task")
    add_task_as(TESTUSER2, "testuser2s task")
    c = h.client()
    r = h.try_login(c, "zeke", ZEKE_PASSWORD)
    assert r.status_code == 303 and r.headers["location"] == "/"
    page = c.get("/")
    assert page.status_code == 200
    assert "zekes own task" in page.text
    assert "testuser2s task" not in page.text
    assert "Logged in as <strong>zeke</strong>" in page.text


def test_at2_bind_name_is_netbios_backslash_username_over_ldaps(fake_directory):
    h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert fake_directory.bind_calls() == ["ADLAB\\zeke"]
    connects = [c for c in fake_directory.calls if c[0] == "connect"]
    assert connects and all(c[1].startswith("ldaps://") for c in connects)
    # StartTLS is never asked for: the fake connection has no such call, and none was recorded.
    assert not any("tls" in str(c[0]).lower() for c in fake_directory.calls)


def test_at2_login_audit_entry_is_a_success(postgres):
    h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert h.audit(postgres) == [("login", "zeke", True, None)]


# ---------------- AT3/AT4: group membership ----------------

def test_at3_right_password_not_in_group_is_refused(postgres, fake_directory):
    c = h.client()
    r = h.try_login(c, "outsider", OUTSIDER_PASSWORD)
    assert r.status_code == 401
    assert h.FAILED_HTML in r.text
    assert h.logged_in_sessions(postgres) == 0
    assert h.audit(postgres) == [("login", "outsider", False, "not in group")]
    assert c.get("/", follow_redirects=False).status_code == 303


@pytest.mark.parametrize(
    "groups",
    [[NESTED_GROUP_DN], [OTHER_GROUP_DN], ["CN=taskforge-users,CN=Users,DC=ADlab,DC=com"],
     ["CN=taskforge-users"], ["CN=taskforge-users,CN=Users,DC=ADlab,DC=local,DC=evil"], []],
    ids=["nested-only", "same-name-other-ou", "other-domain", "short-name-only", "longer-dn", "no-groups"],
)
def test_at4_not_a_direct_member_of_the_exact_group_is_refused(postgres, fake_directory, groups):
    fake_directory.add(FakeAccount("member", "member-pw-1", uuid.uuid4(), groups=groups))
    r = h.try_login(h.client(), "member", "member-pw-1")
    assert r.status_code == 401
    assert h.FAILED_HTML in r.text
    assert h.audit(postgres)[-1] == ("login", "member", False, "not in group")


@pytest.mark.parametrize(
    "group",
    [GROUP_DN.upper(), GROUP_DN.lower(), "cn=taskforge-users, cn=Users, dc=ADlab, dc=local",
     "CN = taskforge-users,CN=Users,DC=ADlab,DC=local"],
    ids=["upper", "lower", "spaces-after-commas", "spaces-around-equals"],
)
def test_at4_group_dn_in_other_case_or_spacing_is_accepted(fake_directory, group):
    fake_directory.add(FakeAccount("member", "member-pw-1", uuid.uuid4(), groups=["CN=Other,DC=ADlab,DC=local", group]))
    r = h.try_login(h.client(), "member", "member-pw-1")
    assert r.status_code == 303 and r.headers["location"] == "/"


# ---------------- AT5: every refusal looks the same ----------------

REFUSALS = {
    # username: (password typed, account knobs, audit reason)
    "wrongpw": ("not-the-password", {}, "wrong password"),
    "locked": (None, {"bind_subcode": "775"}, "account locked"),
    "disabled": (None, {"bind_subcode": "533"}, "account disabled"),
    "expired": (None, {"bind_subcode": "701"}, "account expired"),
    "pwexpired": (None, {"bind_subcode": "532"}, "password expired"),
    "mustchange": (None, {"bind_subcode": "773"}, "password must be changed"),
}


def _refusal_response(fake_directory, username):
    typed, knobs, _ = REFUSALS[username]
    fake_directory.add(FakeAccount(username, "real-pw-" + username, uuid.uuid4(), **knobs))
    return h.try_login(h.client(), username, typed or "real-pw-" + username)


@pytest.mark.parametrize("username", list(REFUSALS))
def test_at5_each_refusal_has_its_audit_reason(postgres, fake_directory, username):
    r = _refusal_response(fake_directory, username)
    assert r.status_code == 401
    assert h.FAILED_HTML in r.text
    assert h.audit(postgres) == [("login", username, False, REFUSALS[username][2])]
    assert h.logged_in_sessions(postgres) == 0


def test_at5_unknown_user_is_refused_with_its_audit_reason(postgres):
    r = h.try_login(h.client(), "nosuchuser", "whatever-pw")
    assert r.status_code == 401
    assert h.FAILED_HTML in r.text
    assert h.audit(postgres) == [("login", "(unknown user)", False, "unknown user")]


def test_at5_every_refusal_page_is_identical(postgres, fake_directory):
    pages = {name: _refusal_response(fake_directory, name) for name in REFUSALS}
    pages["unknown"] = h.try_login(h.client(), "nosuchuser", "whatever-pw")
    pages["not-in-group"] = h.try_login(h.client(), "outsider", OUTSIDER_PASSWORD)
    pages["bad-input"] = h.try_login(h.client(), "bad@name", "whatever-pw")
    # Rate limited: 3 wrong tries first, then the right password.
    for _ in range(3):
        h.try_login(h.client(), "zeke", "wrong-pw")
    pages["rate-limited"] = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert h.audit(postgres)[-1][3] == "rate limited"
    bodies = {name: h.without_token(r.text) for name, r in pages.items()}
    statuses = {name: r.status_code for name, r in pages.items()}
    assert set(statuses.values()) == {401}, statuses
    first = next(iter(bodies.values()))
    assert all(body == first for body in bodies.values()), "refusal pages differ"


# ---------------- AT6: empty and whitespace passwords ----------------

@pytest.mark.parametrize("password", ["", " ", "     ", "\t", "\n", " \t\r\n ", " ", " "],
                         ids=["empty", "space", "spaces", "tab", "newline", "mixed", "nbsp", "em-space"])
def test_at6_empty_or_whitespace_password_never_reaches_the_directory(postgres, fake_directory, password):
    r = h.try_login(h.client(), "zeke", password)
    assert r.status_code == 401
    assert h.FAILED_HTML in r.text
    assert fake_directory.calls == []
    assert h.logged_in_sessions(postgres) == 0


def test_at6_password_with_spaces_at_the_ends_reaches_the_directory_unchanged(fake_directory):
    password = "  spaced out pw \t"
    fake_directory.add(FakeAccount("spacey", password, uuid.uuid4()))
    r = h.try_login(h.client(), "spacey", password)
    assert r.status_code == 303
    assert fake_directory.last_password == password


def test_at6_trimmed_password_is_not_accepted_for_a_spaced_one(fake_directory):
    fake_directory.add(FakeAccount("spacey", " pw ", uuid.uuid4()))
    r = h.try_login(h.client(), "spacey", "pw")
    assert r.status_code == 401


# ---------------- AT7: bad usernames and over-long passwords ----------------

BAD_USERNAMES = {
    "at-sign": "zeke@ADlab.local",
    "backslash": "ADLAB\\zeke",
    "star": "zek*",
    "open-paren": "zeke(",
    "close-paren": "zeke)",
    "ldap-filter-injection": "zeke)(|(sAMAccountName=*",
    "nul": "ze\x00ke",
    "comma": "zeke,cn=x",
    "equals": "cn=zeke",
    "over-long-21": "a" * 21,
    "very-long": "b" * 10_000,
    "html": "<script>alert(1)</script>",
    "sql": "zeke' OR '1'='1",
    "sql-comment": "zeke'--",
    "space-inside": "ze ke",
    "leading-space": " zeke",
    "trailing-newline": "zeke\n",
    "unicode-letter": "zéke",
    "kelvin-sign": "Kate",  # lower-cases to plain "k"; still not a-z as typed
    "slash": "zeke/x",
    "plus": "zeke+x",
    "quote": 'zeke"',
}


@pytest.mark.parametrize("username", list(BAD_USERNAMES.values()), ids=list(BAD_USERNAMES))
def test_at7_bad_username_never_reaches_the_directory(postgres, fake_directory, username):
    r = h.try_login(h.client(), username, ZEKE_PASSWORD)
    assert fake_directory.calls == [], "the directory was contacted"
    assert r.status_code == 401
    assert h.FAILED_HTML in r.text
    assert h.logged_in_sessions(postgres) == 0


@pytest.mark.parametrize("username", list(BAD_USERNAMES.values()), ids=list(BAD_USERNAMES))
def test_at7_bad_username_is_not_echoed_or_stored(postgres, username):
    r = h.try_login(h.client(), username, ZEKE_PASSWORD)
    assert username not in r.text
    assert ZEKE_PASSWORD not in r.text
    rows = h.audit(postgres)
    assert rows == [("login", "(invalid username)", False, "invalid input")]
    stored = h.table_text(postgres, "login_audit") + h.table_text(postgres, "sessions")
    assert username.strip() not in stored
    assert ZEKE_PASSWORD not in stored


def test_at7_empty_username_is_refused_without_directory_call(postgres, fake_directory):
    r = h.try_login(h.client(), "", ZEKE_PASSWORD)
    assert fake_directory.calls == []
    assert r.status_code == 401 and h.FAILED_HTML in r.text
    assert h.audit(postgres) == [("login", "(invalid username)", False, "invalid input")]


def test_at7_username_of_20_characters_is_allowed(fake_directory):
    name = "a.b-c_d" + "x" * 13
    assert len(name) == 20
    fake_directory.add(FakeAccount(name, "pw-20", uuid.uuid4()))
    assert h.try_login(h.client(), name, "pw-20").status_code == 303


@pytest.mark.parametrize("length", [257, 1000, 100_000])
def test_at7_over_long_password_never_reaches_the_directory(postgres, fake_directory, length):
    password = ("Pw9!" * (length // 4 + 1))[:length]
    r = h.try_login(h.client(), "zeke", password)
    assert fake_directory.calls == []
    assert r.status_code == 401 and h.FAILED_HTML in r.text
    assert password[:50] not in r.text
    stored = h.table_text(postgres, "login_audit") + h.table_text(postgres, "sessions")
    assert password[:50] not in stored


def test_at7_password_of_256_characters_reaches_the_directory(fake_directory):
    password = ("Q" * 255) + "!"
    fake_directory.add(FakeAccount("longpw", password, uuid.uuid4()))
    assert h.try_login(h.client(), "longpw", password).status_code == 303
    assert fake_directory.last_password == password


def test_at7_password_with_nul_is_refused_without_directory_call(fake_directory):
    r = h.try_login(h.client(), "zeke", "abc\x00def")
    assert fake_directory.calls == []
    assert r.status_code == 401


def test_at7_failed_login_page_never_echoes_the_password_or_username():
    password = "Echo-Check-pw-<b>'\"&-91c2"
    r = h.try_login(h.client(), "zeke", password)
    assert r.status_code == 401
    for form in (password, "Echo-Check-pw", "91c2"):
        assert form not in r.text
    assert 'value="zeke"' not in r.text


def test_at7_html_in_password_is_not_echoed(postgres):
    r = h.try_login(h.client(), "zeke", "<script>alert('pw')</script>")
    assert "<script>alert" not in r.text
    assert "alert(" not in h.table_text(postgres, "login_audit")


def test_at7_sql_in_password_is_just_a_wrong_password(postgres):
    r = h.try_login(h.client(), "zeke", "x' OR '1'='1'; DROP TABLE sessions; --")
    assert r.status_code == 401
    assert h.audit(postgres) == [("login", "zeke", False, "wrong password")]
    assert h.count(postgres, "SELECT count(*) FROM sessions") >= 1  # the table is still there


# ---------------- wrong types / malformed bodies: never FastAPI's 422 echo (req 10) ----------------

def test_login_json_body_gets_the_login_page_not_an_echo(postgres, fake_directory):
    c = h.client()
    token = h.login_token(c)
    r = c.post("/login", json={"username": "zeke", "password": "Json-Pw-Echo-55", "csrf_token": token},
               follow_redirects=False)
    assert r.status_code in (400, 401, 403)
    assert "Json-Pw-Echo-55" not in r.text
    assert '"detail"' not in r.text
    assert fake_directory.calls == []
    assert h.logged_in_sessions(postgres) == 0


def test_login_repeated_fields_do_not_echo(fake_directory):
    c = h.client()
    token = h.login_token(c)
    r = c.post(
        "/login",
        content=f"username=zeke&username=other&password=Rep-Pw-1&password=Rep-Pw-2&csrf_token={token}",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert "Rep-Pw-1" not in r.text and "Rep-Pw-2" not in r.text
    assert '"detail"' not in r.text


def test_login_garbage_multipart_body_gets_the_login_page():
    c = h.client()
    h.login_token(c)
    r = c.post(
        "/login",
        content=b"--xx\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\nMp-Pw-77",
        headers={"Content-Type": "multipart/form-data; boundary=xx"},
        follow_redirects=False,
    )
    assert "Mp-Pw-77" not in r.text
    assert '"detail"' not in r.text


# ---------------- AT8: upper/lower case ----------------

def test_at8_upper_and_lower_case_username_are_the_same_user(postgres, fake_directory):
    a = AuthedClient(h.main.app, username="zeke")
    a.post("/tasks", data={"text": "made as zeke", "notes": ""})
    c = h.client()
    r = h.try_login(c, "ZeKe", ZEKE_PASSWORD)
    assert r.status_code == 303
    assert "made as zeke" in c.get("/").text
    assert fake_directory.bind_calls()[-1] == "ADLAB\\zeke"
    assert h.audit(postgres)[-1] == ("login", "zeke", True, None)


def test_at8_upper_and_lower_case_share_the_rate_limit_count(fake_directory):
    for name in ("ZEKE", "Zeke", "zeke"):
        h.try_login(h.client(), name, "wrong-pw")
    binds = len(fake_directory.bind_calls())
    r = h.try_login(h.client(), "zEKE", ZEKE_PASSWORD)
    assert r.status_code == 401
    assert len(fake_directory.bind_calls()) == binds  # refused without asking AD


# ---------------- AT9: identity and search checks ----------------

@pytest.mark.parametrize(
    "whoami,reason",
    [("", "identity check failed"), ("u:ADLAB\\testuser2", "identity check failed"),
     ("u:OTHER\\zeke", "identity check failed"), ("dn:CN=zeke,CN=Users,DC=ADlab,DC=local", "identity check failed"),
     ("u:ADLAB\\zeke2", "identity check failed")],
    ids=["anonymous", "other-account", "other-domain", "dn-form", "prefix-of-other"],
)
def test_at9_whoami_not_the_user_is_refused(postgres, fake_directory, whoami, reason):
    fake_directory.accounts["zeke"].whoami = whoami
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 401 and h.FAILED_HTML in r.text
    assert h.logged_in_sessions(postgres) == 0
    assert h.audit(postgres) == [("login", "zeke", False, reason)]


def test_at9_whoami_in_other_case_is_accepted(fake_directory):
    fake_directory.accounts["zeke"].whoami = "U:adlab\\ZEKE"
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_at9_search_with_no_entries_is_refused(postgres, fake_directory):
    fake_directory.accounts["zeke"].entries = []
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 401
    assert h.audit(postgres) == [("login", "zeke", False, "account entry not found")]


def test_at9_search_with_only_referrals_is_refused(postgres, fake_directory):
    fake_directory.accounts["zeke"].entries = [(None, ["ldaps://x.ADlab.local/DC=x"])]
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 401
    assert h.audit(postgres) == [("login", "zeke", False, "account entry not found")]


def test_at9_search_with_two_entries_is_refused(postgres, fake_directory):
    acct = fake_directory.accounts["zeke"]
    other = FakeAccount("zeke", ZEKE_PASSWORD, TESTUSER2)
    acct.entries = [acct.entry(), ("CN=zeke,OU=Other,DC=ADlab,DC=local", other.entry()[1])]
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 401
    assert h.audit(postgres) == [("login", "zeke", False, "more than one account entry")]


def test_at9_search_filter_and_base(fake_directory):
    h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    searches = [c for c in fake_directory.calls if c[0] == "search"]
    assert searches == [("search", "DC=ADlab,DC=local",
                         "(&(objectCategory=person)(objectClass=user)(sAMAccountName=zeke))")]


# ---------------- AT11: the directory can't be used ----------------

def test_at11_unreachable_dc_says_unavailable_and_makes_no_session(postgres, fake_directory):
    fake_directory.unreachable = True
    start = time.monotonic()
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert time.monotonic() - start < 15
    assert r.status_code == 503
    assert h.UNAVAILABLE_HTML in r.text
    assert h.FAILED_HTML not in r.text
    assert h.logged_in_sessions(postgres) == 0
    assert h.audit(postgres) == [("login", "zeke", False, "directory unreachable")]


def test_at11_bind_timeout_says_unavailable_and_makes_no_session(postgres, fake_directory):
    fake_directory.bind_timeout = True
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 503
    assert h.UNAVAILABLE_HTML in r.text
    assert h.logged_in_sessions(postgres) == 0
    assert h.audit(postgres) == [("login", "zeke", False, "directory timed out")]


def test_at11_unavailable_message_reveals_nothing_about_the_account(fake_directory):
    fake_directory.unreachable = True
    known = h.without_token(h.try_login(h.client(), "zeke", ZEKE_PASSWORD).text)
    unknown = h.without_token(h.try_login(h.client(), "nosuchuser", "pw").text)
    assert known == unknown


def test_at11_slow_login_does_not_block_another_users_page_in_process(fake_directory):
    """In-process version: a login stuck in the directory for 3 s while another logged-in user
    loads their task page. (The separate-process version is in test_ad_login_infra.py.)"""
    other = AuthedClient(h.main.app, username="testuser2")
    fake_directory.bind_delay_s = 3.0
    started = threading.Event()
    result = {}

    def slow_login():
        c = h.client()
        token = h.login_token(c)
        started.set()
        result["r"] = h.try_login(c, "zeke", ZEKE_PASSWORD, token=token)

    t = threading.Thread(target=slow_login)
    t.start()
    started.wait(5)
    time.sleep(0.3)  # let the slow bind begin
    t0 = time.monotonic()
    page = other.get("/")
    elapsed = time.monotonic() - t0
    assert page.status_code == 200
    assert t.is_alive(), "the slow login finished before the other page was asked for"
    assert elapsed < 2.0
    t.join(10)
    assert result["r"].status_code == 303
