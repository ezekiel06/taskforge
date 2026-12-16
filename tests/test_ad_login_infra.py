"""Startup checks, the separate-process slow-login check, the image, the egress NetworkPolicy,
the CA certificate and the removal of the one-time task copy tools (SPEC.md 7.2 req 2, 9, 13, 22-25):
AT10, AT11, AT24, AT25, AT26.

Static checks read files only; they never build an image or talk to a cluster.
"""
from __future__ import annotations

import base64
import hashlib
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
import yaml

from tests.conftest import CA_CERT_FILE, DIRECTORY_ENV, ROOT
from tests.startup_helpers import assert_no_password, logged_in_opener, run_app_until_exit, running_app

K8S = ROOT / "k8s"
CA_FINGERPRINT = (
    "06:61:E3:C5:7E:9B:9E:CB:8C:7C:96:1C:32:49:34:98:14:17:D7:69:42:B7:69:25:A6:D4:CB:A4:EE:D7:3E:44"
)


# ---------------- AT10: the app refuses to start with bad directory settings ----------------

def _start(postgres, **overrides) -> tuple[int | None, str]:
    env = postgres.env(app=True) | overrides
    return run_app_until_exit(env, timeout=30, app_module="app.main:app")


def _assert_exits_with(postgres, code_out, *needles):
    code, out = code_out
    assert code not in (None, 0), "the app started anyway"
    for needle in needles:
        assert needle in out
    assert_no_password(out, postgres.app_password)


@pytest.mark.parametrize("url", ["ldap://WIN-CKNEPAOE9L0.ADlab.local", "ldap://WIN-CKNEPAOE9L0.ADlab.local:389"])
def test_at10_ldap_url_stops_the_app(postgres, url):
    _assert_exits_with(postgres, _start(postgres, LDAP_URL=url), "LDAP_URL must start with ldaps://")


@pytest.mark.parametrize("name", sorted(DIRECTORY_ENV))
def test_at10_missing_setting_stops_the_app(postgres, name):
    _assert_exits_with(postgres, _start(postgres, **{name: ""}), "Missing directory settings", name)


def test_at10_missing_ca_file_stops_the_app(postgres, tmp_path):
    missing = str(tmp_path / "no-such-ca.pem")
    _assert_exits_with(postgres, _start(postgres, LDAP_CA_CERT_FILE=missing), "LDAP_CA_CERT_FILE")


def test_at10_url_with_credentials_stops_the_app_without_showing_them(postgres):
    code, out = _start(postgres, LDAP_URL="ldaps://svc:Url-Secret-4411@WIN-CKNEPAOE9L0.ADlab.local")
    assert code not in (None, 0)
    assert "Url-Secret-4411" not in out


def test_at10_good_settings_start_without_contacting_the_dc(postgres):
    """The real app (real python-ldap adapter where installed) starts with the test settings:
    nothing is sent to the domain controller at startup, so no DC is needed."""
    pytest.importorskip("ldap")
    code, _ = run_app_until_exit(postgres.env(app=True), timeout=8, app_module="app.main:app")
    assert code is None  # still running when stopped: it started


# ---------------- AT11: one slow login never stalls another user's page ----------------

SLOW_S = 6.0


def test_at11_slow_login_does_not_stall_another_users_page(postgres):
    """The real app in one uvicorn process (one event loop). testuser2's bind takes 6 s
    (tests/fake_server_slow.py); meanwhile zeke's task page must load quickly."""
    with running_app(postgres.env(app=True), app_module="tests.fake_server_slow:app") as url:
        opener, _ = logged_in_opener(url, "zeke")
        done = threading.Event()
        result = {}

        def slow_login():
            try:
                _, token = logged_in_opener(url, "testuser2")
                result["ok"] = bool(token)
            except Exception as exc:  # noqa: BLE001
                result["error"] = repr(exc)
            done.set()

        t = threading.Thread(target=slow_login, daemon=True)
        t.start()
        time.sleep(1.0)  # the slow bind has started
        t0 = time.monotonic()
        with opener.open(f"{url}/", timeout=10) as r:
            assert r.status == 200
            assert "Logged in as <strong>zeke</strong>" in r.read().decode()
        elapsed = time.monotonic() - t0
        assert not done.is_set(), "the slow login finished first; the check proves nothing"
        assert elapsed < 2.0, f"zeke's page took {elapsed:.1f}s while another login was waiting on AD"
        t.join(SLOW_S + 10)
        assert result.get("ok"), result


# ---------------- AT24: the image ----------------

def _dockerfile_stages() -> list[str]:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    stages, current = [], []
    for ln in lines:
        if re.match(r"^\s*FROM\s", ln, re.IGNORECASE) and current:
            stages.append("\n".join(current))
            current = []
        current.append(ln)
    stages.append("\n".join(current))
    return [s for s in stages if re.search(r"^\s*FROM\s", s, re.IGNORECASE | re.MULTILINE)]


BUILD_ONLY = re.compile(r"(^|\s)(gcc|g\+\+|cc|clang|make|build-essential|libc6-dev|[\w.+-]+-dev)(\s|$)")


def test_at24_dockerfile_is_multi_stage_with_build_tools_in_the_first_stage_only():
    stages = _dockerfile_stages()
    assert len(stages) == 2
    assert BUILD_ONLY.search(stages[0]), "the build stage should install the compiler and headers"
    final = stages[-1].replace("\\\n", " ")
    installs = " ".join(re.findall(r"apt-get install[^\n&|;]*", final))
    assert not BUILD_ONLY.search(installs), installs
    assert "libldap" in installs and "libsasl2" in installs


def test_at24_final_stage_copies_nothing_from_the_build_stage_but_wheels():
    final = _dockerfile_stages()[-1]
    assert not re.search(r"COPY\s+--from", final, re.IGNORECASE)
    mounts = re.findall(r"--mount=type=bind,from=build,source=(\S+?),", final)
    assert mounts == ["/wheels"]


def test_at24_final_stage_installs_from_wheels_only_and_runs_as_non_root():
    final = _dockerfile_stages()[-1]
    assert "--no-index" in final
    assert re.search(r"^USER\s+taskforge\s*$", final, re.MULTILINE)


def test_at24_both_stages_use_the_same_pinned_base_image():
    froms = re.findall(r"^FROM\s+(\S+)", (ROOT / "Dockerfile").read_text(encoding="utf-8"), re.MULTILINE)
    assert len(froms) == 2 and froms[0] == froms[1] and "@sha256:" in froms[0]


def _ci() -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))


def _docker_build_script() -> str:
    return "\n".join(step.get("run", "") for step in _ci()["jobs"]["docker-build"]["steps"])


def test_at24_ci_checks_the_image_for_compiler_and_headers():
    script = _docker_build_script()
    assert "command -v gcc" in script
    assert "/usr/include/ldap.h" in script
    assert "import ldap" in script


def test_at24_ci_starts_the_image_with_fake_directory_settings_and_a_throwaway_ca():
    steps = _ci()["jobs"]["docker-build"]["steps"]
    (start,) = [s["run"] for s in steps if "--name taskforge " in s.get("run", "")]
    for name in DIRECTORY_ENV:
        assert f"-e {name}=" in start, name
    assert "-e LDAP_URL=ldaps://" in start
    assert "ADlab" not in start  # fake settings, never the lab's
    assert "ci-ca/ca.pem:" in start and ":ro" in start
    script = _docker_build_script()
    assert "openssl req -x509" in script
    assert "/health" in script


def test_at24_ci_tests_job_installs_the_ldap_build_packages_before_pip():
    steps = [s.get("run", "") for s in _ci()["jobs"]["tests"]["steps"]]
    apt = next(i for i, run in enumerate(steps) if "libldap-dev" in run and "libsasl2-dev" in run)
    pip = next(i for i, run in enumerate(steps) if "pip install" in run)
    assert apt < pip


def test_at24_python_ldap_is_a_runtime_dependency_skipped_only_on_windows():
    reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r'^python-ldap; sys_platform != "win32"$', reqs, re.MULTILINE)
    code = [ln for ln in reqs.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    assert not any(ln.startswith("ldap3") for ln in code)


# ---------------- AT25: the egress NetworkPolicy ----------------

def _load(path: Path) -> dict:
    docs = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
    assert len(docs) == 1
    return docs[0]


@pytest.fixture
def egress() -> dict:
    return _load(K8S / "app-networkpolicy.yaml")


def _pod_labels(path: Path) -> dict:
    return _load(path)["spec"]["template"]["metadata"]["labels"]


def test_at25_policy_selects_the_app_pods_and_is_egress_only(egress):
    assert egress["kind"] == "NetworkPolicy"
    assert egress["spec"]["podSelector"] == {"matchLabels": {"app": "taskforge"}}
    assert egress["spec"]["policyTypes"] == ["Egress"]
    assert _pod_labels(K8S / "deployment.yaml").get("app") == "taskforge"


def _rules(egress) -> list[tuple]:
    """Each rule as (sorted ports, peers) for comparison."""
    out = []
    for rule in egress["spec"]["egress"]:
        assert rule.get("to"), "a rule with no 'to' allows every destination"
        assert rule.get("ports"), "a rule with no 'ports' allows every port"
        ports = tuple(sorted((p.get("protocol", "TCP"), p["port"]) for p in rule["ports"]))
        out.append((ports, rule["to"]))
    return out


def test_at25_exactly_three_rules_dns_postgres_and_ldaps(egress):
    rules = _rules(egress)
    assert sorted(r[0] for r in rules) == sorted([
        (("TCP", 53), ("UDP", 53)),
        (("TCP", 5432),),
        (("TCP", 636),),
    ])


def test_at25_dns_only_to_kube_dns(egress):
    (to,) = [r[1] for r in _rules(egress) if r[0] == (("TCP", 53), ("UDP", 53))]
    assert to == [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
        "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
    }]


def test_at25_postgres_only_to_the_postgres_pods(egress):
    (to,) = [r[1] for r in _rules(egress) if r[0] == (("TCP", 5432),)]
    assert to == [{"podSelector": {"matchLabels": {"app": "taskforge-db"}}}]
    assert _pod_labels(K8S / "postgres-deployment.yaml").get("app") == "taskforge-db"


def test_at25_ldaps_only_to_the_domain_controller(egress):
    (to,) = [r[1] for r in _rules(egress) if r[0] == (("TCP", 636),)]
    assert to == [{"ipBlock": {"cidr": "192.168.56.101/32"}}]


def test_at25_no_plain_ldap_or_global_catalog_port(egress):
    ports = {p for r in _rules(egress) for _, p in r[0]}
    assert ports.isdisjoint({389, 3268, 3269})
    assert all(isinstance(p, int) for p in ports)
    assert not any("endPort" in p for rule in egress["spec"]["egress"] for p in rule["ports"])


def test_at25_deployment_uses_ldaps_and_the_ca_configmap():
    dep = _load(K8S / "deployment.yaml")
    container = dep["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["LDAP_URL"].startswith("ldaps://")
    assert not env["LDAP_URL"].startswith("ldaps://192.")  # the certificate is checked against a name
    mounts = {m["name"]: m["mountPath"] for m in container["volumeMounts"]}
    assert env["LDAP_CA_CERT_FILE"].startswith(mounts["adlab-ca"] + "/")
    volumes = {v["name"]: v for v in dep["spec"]["template"]["spec"]["volumes"]}
    assert volumes["adlab-ca"]["configMap"]["name"] == "taskforge-adlab-ca"
    assert "secret" not in volumes["adlab-ca"]


def test_deployment_host_alias_is_lower_case_and_points_at_the_dc():
    dep = _load(K8S / "deployment.yaml")
    aliases = dep["spec"]["template"]["spec"]["hostAliases"]
    assert aliases == [{"ip": "192.168.56.101", "hostnames": ["win-cknepaoe9l0.adlab.local"]}]
    container = dep["spec"]["template"]["spec"]["containers"][0]
    url = {e["name"]: e.get("value") for e in container["env"]}["LDAP_URL"]
    host = urllib.parse.urlsplit(url).hostname  # lower-cased
    assert host == "win-cknepaoe9l0.adlab.local"


def test_host_alias_ip_is_the_one_the_egress_policy_allows(egress):
    dep = _load(K8S / "deployment.yaml")
    (alias,) = dep["spec"]["template"]["spec"]["hostAliases"]
    cidrs = [p["ipBlock"]["cidr"] for r in egress["spec"]["egress"] for p in r["to"] if "ipBlock" in p]
    assert cidrs == [alias["ip"] + "/32"]


def test_compose_extra_host_is_lower_case_and_points_at_the_dc():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    hosts = [h for svc in compose["services"].values() for h in svc.get("extra_hosts", [])]
    assert hosts == ["win-cknepaoe9l0.adlab.local:192.168.56.101"]


# ---------------- the CA certificate (req 3, 22) ----------------

def _pem_der(pem: str) -> bytes:
    match = re.search(r"-----BEGIN CERTIFICATE-----\s*(.+?)\s*-----END CERTIFICATE-----", pem, re.DOTALL)
    assert match, "no PEM certificate"
    return base64.b64decode("".join(match.group(1).split()), validate=True)


def test_ca_file_is_one_certificate_with_the_expected_fingerprint():
    pem = CA_CERT_FILE.read_text(encoding="ascii")
    assert pem.count("BEGIN CERTIFICATE") == 1
    assert "PRIVATE KEY" not in pem
    digest = hashlib.sha256(_pem_der(pem)).hexdigest().upper()
    assert ":".join(digest[i:i + 2] for i in range(0, 64, 2)) == CA_FINGERPRINT


def test_ca_configmap_holds_the_same_certificate():
    cm = _load(K8S / "adlab-ca-configmap.yaml")
    assert cm["kind"] == "ConfigMap" and cm["metadata"]["name"] == "taskforge-adlab-ca"
    assert set(cm["data"]) == {"adlab-ca.pem"}
    assert _pem_der(cm["data"]["adlab-ca.pem"]) == _pem_der(CA_CERT_FILE.read_text(encoding="ascii"))
    assert CA_FINGERPRINT in (K8S / "adlab-ca-configmap.yaml").read_text(encoding="utf-8")


def test_env_example_documents_every_directory_setting_with_fake_values():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in DIRECTORY_ENV:
        assert re.search(rf"^#?\s*{name}=", text, re.MULTILINE), name
    for value in re.findall(r"^#?\s*LDAP_\w+=(.*)$", text, re.MULTILINE):
        assert "ADlab" not in value and "CKNEPAOE" not in value, value


# ---------------- AT26: the one-time copy tools are gone ----------------

GONE = ["scripts/copy_tasks.py", "scripts/__init__.py", "tests/test_copy_tasks.py",
        "k8s/jobs/copy-tasks.yaml", "k8s/jobs/move-id-counter.yaml", "k8s/jobs/verify-copy.yaml"]
# Built from pieces so this file does not mention them itself.
NAMES = ["copy" + "_tasks", "copy" + "-tasks", "move-id" + "-counter", "verify" + "-copy"]
DOCS = ["README.md", "k8s/README.md", "CLAUDE.md"]


@pytest.mark.parametrize("path", GONE)
def test_at26_file_is_gone(path):
    assert not (ROOT / path).exists()


def test_at26_k8s_jobs_hold_only_create_users_and_migrate():
    assert sorted(p.name for p in (K8S / "jobs").iterdir()) == ["create-users.yaml", "migrate.yaml"]


def test_at26_no_python_file_in_scripts():
    scripts = ROOT / "scripts"
    assert not scripts.exists() or not list(scripts.glob("*.py"))


def _mentions(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return [f"{path.relative_to(ROOT)}:{i}" for i, line in enumerate(text.splitlines(), 1)
            if any(n in line for n in NAMES)]


def test_at26_no_test_or_code_refers_to_them():
    files = [p for p in [*ROOT.glob("tests/*.py"), *ROOT.glob("app/**/*.py"), *ROOT.glob("migrations/**/*.py"),
                         *ROOT.glob("k8s/**/*.yaml"), ROOT / "Dockerfile", ROOT / "compose.yaml",
                         *ROOT.glob(".github/workflows/*.yml")]
             if p.is_file() and p.resolve() != Path(__file__).resolve()]  # this file lists them on purpose
    found = [m for p in files for m in _mentions(p)]
    assert found == []


@pytest.mark.parametrize("doc", DOCS)
def test_at26_no_doc_refers_to_them(doc):
    assert _mentions(ROOT / doc) == []
