"""Static checks on the Postgres setup files (SPEC.md 7.1, requirements 1, 4, 8 and the
phase's security rules). These read files only; they start nothing.

- One Postgres 19 image, pinned by digest, named identically in compose.yaml, CI and the tests.
- Compose: the database publishes no port; the app binds 127.0.0.1 only and gets the app
  user's login only.
- No SQLite left in the app code, Dockerfile, CI, requirements or tests.
"""
import re

import pytest
import yaml

from tests import conftest
from tests.conftest import ROOT

PINNED = re.compile(r"^postgres:19@sha256:[0-9a-f]{64}$")
ANY_POSTGRES_IMAGE = re.compile(r"\bpostgres:[\w.\-]+(?:@sha256:[0-9a-fA-F]+)?")

COMPOSE = ROOT / "compose.yaml"
CI = ROOT / ".github" / "workflows" / "ci.yml"
CONFTEST = ROOT / "tests" / "conftest.py"
K8S_POSTGRES = ROOT / "k8s" / "postgres-deployment.yaml"


@pytest.fixture(scope="module")
def compose():
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def ci():
    return yaml.safe_load(CI.read_text(encoding="utf-8"))


# ---------- same image digest everywhere ----------

def test_conftest_image_is_pinned_postgres_19():
    assert PINNED.match(conftest.POSTGRES_IMAGE), conftest.POSTGRES_IMAGE


def test_compose_db_image_matches_tests(compose):
    assert compose["services"]["db"]["image"] == conftest.POSTGRES_IMAGE


def test_ci_docker_build_image_matches_tests(ci):
    assert ci["jobs"]["docker-build"]["env"]["POSTGRES_IMAGE"] == conftest.POSTGRES_IMAGE


@pytest.mark.parametrize("path", [COMPOSE, CI, CONFTEST, K8S_POSTGRES], ids=lambda p: p.name)
def test_every_postgres_image_reference_is_the_pinned_one(path):
    """No second, unpinned or different postgres image hides elsewhere in these files."""
    refs = ANY_POSTGRES_IMAGE.findall(path.read_text(encoding="utf-8"))
    assert refs, f"no postgres image in {path.name}"
    assert set(refs) == {conftest.POSTGRES_IMAGE}


def test_every_compose_service_image_is_pinned_or_built_here(compose):
    for name, service in compose["services"].items():
        image = service.get("image", "")
        if image.startswith("postgres"):
            assert image == conftest.POSTGRES_IMAGE, name
        else:
            assert "build" in service, f"{name} uses an outside image without a digest"


# ---------- compose: ports and credentials ----------

def test_compose_db_publishes_no_ports(compose):
    db = compose["services"]["db"]
    assert "ports" not in db
    assert db.get("network_mode") != "host"


def test_compose_no_service_publishes_postgres_port(compose):
    for name, service in compose["services"].items():
        for port in service.get("ports", []):
            assert "5432" not in str(port), f"{name} publishes Postgres's port"


def test_compose_app_binds_localhost_only(compose):
    ports = compose["services"]["app"]["ports"]
    assert ports, "app publishes no port"
    for port in ports:
        if isinstance(port, dict):
            assert port.get("host_ip") == "127.0.0.1", port
        else:
            assert str(port).startswith("127.0.0.1:"), port


def test_compose_every_published_port_is_localhost(compose):
    for name, service in compose["services"].items():
        for port in service.get("ports", []):
            text = port.get("host_ip", "") if isinstance(port, dict) else str(port)
            assert text.startswith("127.0.0.1"), f"{name}: {port}"


def test_compose_app_gets_only_app_login(compose):
    app = compose["services"]["app"]
    env = app["environment"]
    assert isinstance(env, dict)
    assert set(env) == {
        "DB_HOST", "DB_PORT", "DB_NAME", "DB_APP_USER", "DB_APP_PASSWORD",
        # Directory settings (SPEC 7.2 req 22): not secrets, and no AD password among them.
        "LDAP_URL", "LDAP_DOMAIN", "LDAP_NETBIOS_DOMAIN", "LDAP_SEARCH_BASE", "LDAP_GROUP_DN", "LDAP_CA_CERT_FILE",
    }
    assert env["LDAP_URL"].startswith("ldaps://")
    for forbidden in ("POSTGRES_PASSWORD", "POSTGRES_PASSWORD_FILE", "DB_MIGRATION_USER", "DB_MIGRATION_PASSWORD"):
        assert forbidden not in env
    # env_file would hand the app every variable in .env, superuser password included.
    assert "env_file" not in app
    assert "secrets" not in app


def test_compose_migrate_does_not_get_superuser_or_app_password(compose):
    env = compose["services"]["migrate"]["environment"]
    assert "POSTGRES_PASSWORD" not in env
    assert "DB_APP_PASSWORD" not in env
    assert "env_file" not in compose["services"]["migrate"]


def test_compose_passwords_are_variables_not_values(compose):
    for name, service in compose["services"].items():
        env = service.get("environment") or {}
        for key, value in env.items():
            if "PASSWORD" in key and not key.endswith("_FILE"):
                assert re.fullmatch(r"\$\{[A-Z_]+(:\?[^}]*)?\}", str(value)), f"{name}.{key} holds a literal value"


# ---------- no SQLite left ----------

def sqlite_scan_targets():
    files = [ROOT / "Dockerfile", ROOT / "requirements.txt", ROOT / "requirements-dev.txt", COMPOSE]
    files += sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    files += sorted(p for p in (ROOT / "app").rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    this_file = ROOT / "tests" / "test_postgres_config.py"
    # No code reads SQLite any more: the one-time copy was removed in phase 2 (SPEC 7.2 req 13).
    # test_k8s_manifests.py checks k8s/, which keeps the old SQLite disk until Zeke deletes it
    # by hand (SPEC 7.1 requirement 7).
    skip = {
        this_file,
        ROOT / "tests" / "test_k8s_manifests.py",
    }
    files += sorted(p for p in (ROOT / "tests").glob("*.py") if p not in skip)
    return files


@pytest.mark.parametrize("path", sqlite_scan_targets(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_sqlite_mentioned(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    hits = [
        f"{n}: {line.strip()}"
        for n, line in enumerate(text.splitlines(), start=1)
        if re.search(r"sqlite|taskforge\.db\b", line, re.IGNORECASE)
    ]
    assert hits == [], "SQLite still mentioned:\n" + "\n".join(hits)
