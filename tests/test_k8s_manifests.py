"""Checks the k3s files in k8s/ say what SPEC.md 7.1 (phase 1B) needs.

These read the YAML only; they do not talk to a cluster.
"""
import re
from pathlib import Path

import pytest
import yaml

from tests import conftest

K8S = Path(__file__).resolve().parent.parent / "k8s"
JOBS = K8S / "jobs"
SECRETS = {"superuser": "taskforge-db-superuser", "migration": "taskforge-db-migration", "app": "taskforge-db-app"}
JOB_FILES = ["copy-tasks.yaml", "create-users.yaml", "migrate.yaml", "move-id-counter.yaml", "verify-copy.yaml"]


def load(path: Path) -> dict:
    docs = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
    assert len(docs) == 1, f"{path.name} should hold exactly one object"
    return docs[0]


def all_manifests() -> list[Path]:
    return sorted(K8S.glob("*.yaml")) + sorted(JOBS.glob("*.yaml"))


@pytest.fixture
def deployment() -> dict:
    return load(K8S / "deployment.yaml")


@pytest.fixture
def pvc() -> dict:
    return load(K8S / "pvc.yaml")


@pytest.fixture
def service() -> dict:
    return load(K8S / "service.yaml")


@pytest.fixture
def db() -> dict:
    return load(K8S / "postgres-deployment.yaml")


@pytest.fixture
def db_pvc() -> dict:
    return load(K8S / "postgres-pvc.yaml")


@pytest.fixture
def db_service() -> dict:
    return load(K8S / "postgres-service.yaml")


def pod_spec(obj: dict) -> dict:
    return obj["spec"]["template"]["spec"]


def container(obj: dict) -> dict:
    containers = pod_spec(obj)["containers"]
    assert len(containers) == 1
    assert "initContainers" not in pod_spec(obj)
    return containers[0]


def env_of(obj: dict) -> dict:
    """name -> value, or ("secret", secret name, key) for values taken from a Secret."""
    result = {}
    for item in container(obj).get("env", []):
        if "valueFrom" in item:
            ref = item["valueFrom"]["secretKeyRef"]
            result[item["name"]] = ("secret", ref["name"], ref["key"])
        else:
            result[item["name"]] = item["value"]
    return result


def secrets_used(obj: dict) -> set[str]:
    """Every Secret a pod reads, by env, envFrom or mounted volume."""
    names = {v[1] for v in env_of(obj).values() if isinstance(v, tuple)}
    for item in container(obj).get("envFrom", []):
        if "secretRef" in item:
            names.add(item["secretRef"]["name"])
    for volume in pod_spec(obj).get("volumes", []):
        if "secret" in volume:
            names.add(volume["secret"]["secretName"])
    return names


def claims_used(obj: dict) -> dict:
    """claim name -> the volume's readOnly flag."""
    return {
        v["persistentVolumeClaim"]["claimName"]: v["persistentVolumeClaim"].get("readOnly", False)
        for v in pod_spec(obj).get("volumes", [])
        if "persistentVolumeClaim" in v
    }


def job(name: str) -> dict:
    return load(JOBS / name)


# ---------- which files exist ----------

def test_k8s_folder_holds_only_the_reviewed_files():
    # README step 12 applies the whole folder (not jobs/), so any new file there goes live.
    assert sorted(p.name for p in K8S.iterdir()) == [
        "README.md", "deployment.yaml", "jobs", "postgres-deployment.yaml", "postgres-networkpolicy.yaml",
        "postgres-pvc.yaml", "postgres-service.yaml", "pvc.yaml", "service.yaml",
    ]
    assert sorted(p.name for p in JOBS.iterdir()) == JOB_FILES


def test_every_manifest_is_one_object():
    for path in all_manifests():
        load(path)


# ---------- the app ----------

def test_deployment_runs_one_copy(deployment):
    assert deployment["kind"] == "Deployment"
    assert deployment["spec"]["replicas"] == 1
    assert deployment["spec"]["strategy"]["type"] == "Recreate"


def test_deployment_uses_local_image_never_pulled(deployment):
    c = container(deployment)
    assert c["image"] == "taskforge:v2"
    assert c["imagePullPolicy"] == "Never"


def test_deployment_matches_dockerfile_user(deployment):
    dockerfile = (K8S.parent / "Dockerfile").read_text(encoding="utf-8")
    uid = pod_spec(deployment)["securityContext"]["runAsUser"]
    assert f"--uid {uid}" in dockerfile


def test_app_no_longer_mounts_the_old_sqlite_disk(deployment):
    assert "volumes" not in pod_spec(deployment)
    assert "volumeMounts" not in container(deployment)


def test_app_gets_only_the_app_login(deployment):
    env = env_of(deployment)
    assert env == {
        "DB_HOST": "taskforge-db",
        "DB_PORT": "5432",
        "DB_NAME": "taskforge",
        "DB_APP_USER": "taskforge_app",
        "DB_APP_PASSWORD": ("secret", SECRETS["app"], "password"),
    }
    assert secrets_used(deployment) == {SECRETS["app"]}


def test_service_is_not_exposed_to_the_network(service):
    assert service["kind"] == "Service"
    assert service["spec"]["type"] == "ClusterIP"
    assert "externalIPs" not in service["spec"]
    for port in service["spec"]["ports"]:
        assert "nodePort" not in port


def test_service_points_at_the_app(service, deployment):
    labels = deployment["spec"]["template"]["metadata"]["labels"]
    assert service["spec"]["selector"].items() <= labels.items()
    assert deployment["spec"]["selector"]["matchLabels"].items() <= labels.items()
    port_names = {p["name"]: p["containerPort"] for p in container(deployment)["ports"]}
    assert service["spec"]["ports"][0]["targetPort"] in port_names
    assert port_names["http"] == 8000


# ---------- the old SQLite disk ----------

def test_old_sqlite_disk_is_kept_and_marked_do_not_delete(pvc):
    assert pvc["kind"] == "PersistentVolumeClaim"
    assert pvc["metadata"]["name"] == "taskforge-data"
    # Only the do-not-delete label: no "app" label, so a delete by label can't catch this disk.
    assert pvc["metadata"]["labels"] == {"taskforge/do-not-delete": "true"}
    assert pvc["metadata"]["annotations"]["taskforge/note"] == "old SQLite disk, do not delete"
    # Same size and storage as v1, so applying it never asks k3s to change the existing disk.
    assert pvc["spec"] == {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}


def test_only_the_copy_jobs_mount_the_old_disk_and_read_only():
    for path in all_manifests():
        obj = load(path)
        if obj["kind"] not in ("Deployment", "Job"):
            continue
        claims = claims_used(obj)
        if path.name in ("copy-tasks.yaml", "verify-copy.yaml"):
            assert claims == {"taskforge-data": True}, path.name
            mounts = container(obj)["volumeMounts"]
            assert [(m["mountPath"], m.get("readOnly")) for m in mounts] == [("/data", True)], path.name
        else:
            assert "taskforge-data" not in claims, path.name


# ---------- Postgres ----------

def test_postgres_image_is_the_pinned_one(db):
    assert container(db)["image"] == conftest.POSTGRES_IMAGE
    assert re.fullmatch(r"postgres:19@sha256:[0-9a-f]{64}", container(db)["image"])


def test_every_postgres_image_in_k8s_is_the_pinned_one():
    for path in all_manifests():
        refs = re.findall(r"\bpostgres:[\w.\-]+(?:@sha256:[0-9a-fA-F]+)?", path.read_text(encoding="utf-8"))
        assert set(refs) <= {conftest.POSTGRES_IMAGE}, path.name


def test_postgres_runs_one_copy_on_its_own_disk(db, db_pvc):
    assert db["spec"]["replicas"] == 1
    assert db["spec"]["strategy"]["type"] == "Recreate"
    assert claims_used(db) == {db_pvc["metadata"]["name"]: False}
    mounts = {m["name"]: m["mountPath"] for m in container(db)["volumeMounts"]}
    claim_volume = next(v["name"] for v in pod_spec(db)["volumes"] if "persistentVolumeClaim" in v)
    # Postgres 18+ images keep their data under /var/lib/postgresql/<version>/.
    assert mounts[claim_volume] == "/var/lib/postgresql"


def test_postgres_disk_is_separate_and_uses_default_storage(db_pvc, pvc):
    assert db_pvc["kind"] == "PersistentVolumeClaim"
    assert db_pvc["metadata"]["name"] == "taskforge-pgdata"
    assert db_pvc["metadata"]["name"] != pvc["metadata"]["name"]
    # No labels at all, so a delete by label (e.g. -l app=taskforge-db) can't catch this disk.
    assert "labels" not in db_pvc["metadata"]
    assert "storageClassName" not in db_pvc["spec"]
    assert db_pvc["spec"]["accessModes"] == ["ReadWriteOnce"]


def test_postgres_gets_only_the_superuser_secret_as_a_file(db):
    env = env_of(db)
    assert env == {"POSTGRES_DB": "taskforge", "POSTGRES_PASSWORD_FILE": "/run/secrets/postgres/password"}
    assert "POSTGRES_PASSWORD" not in env
    assert secrets_used(db) == {SECRETS["superuser"]}
    volume = next(v for v in pod_spec(db)["volumes"] if "secret" in v)
    mount = next(m for m in container(db)["volumeMounts"] if m["name"] == volume["name"])
    assert mount["mountPath"] == "/run/secrets/postgres"
    assert mount["readOnly"] is True
    assert volume["secret"]["items"] == [{"key": "password", "path": "password"}]
    # Owner and group read only: no write, no execute, nothing for others.
    assert volume["secret"]["defaultMode"] & 0o337 == 0


def test_postgres_service_is_cluster_only(db_service, db):
    spec = db_service["spec"]
    assert spec["type"] == "ClusterIP"
    assert "externalIPs" not in spec
    for port in spec["ports"]:
        assert "nodePort" not in port
        assert port["port"] == 5432
    assert spec["selector"].items() <= db["spec"]["template"]["metadata"]["labels"].items()
    # The app's DB_HOST is this Service's name.
    assert db_service["metadata"]["name"] == "taskforge-db"


# ---------- one-off Jobs ----------

@pytest.mark.parametrize("name", JOB_FILES)
def test_job_waits_up_to_60_seconds_for_its_first_connection(name):
    # A brand-new Job pod is blocked by the NetworkPolicy until k3s has added it.
    assert env_of(job(name))["DB_CONNECT_WAIT_SECONDS"] == "60"


def test_only_jobs_wait_for_the_database(deployment, db):
    # The app exits at startup if the database can't be reached (SPEC 7.1 req 3); k3s restarts it.
    assert "DB_CONNECT_WAIT_SECONDS" not in env_of(deployment)
    assert "DB_CONNECT_WAIT_SECONDS" not in env_of(db)


def test_readme_explains_job_retry_lines(readme):
    assert "Trying again in 3s (gives up after 60s)." in readme
    assert "waits up to 60 seconds" in readme


@pytest.mark.parametrize("name", JOB_FILES)
def test_job_removes_itself_and_never_retries(name):
    obj = job(name)
    assert obj["kind"] == "Job"
    assert obj["apiVersion"] == "batch/v1"
    assert 0 < obj["spec"]["ttlSecondsAfterFinished"] <= 3600
    assert obj["spec"]["backoffLimit"] == 0
    assert pod_spec(obj)["restartPolicy"] == "Never"
    c = container(obj)
    assert c["image"] == "taskforge:v2"
    assert c["imagePullPolicy"] == "Never"


def test_job_names_differ_from_long_running_labels():
    # Job pods must not be picked up by the app's or Postgres's Service.
    for name in JOB_FILES:
        labels = job(name)["spec"]["template"]["metadata"]["labels"]
        assert labels.get("app") not in ("taskforge", "taskforge-db"), name


JOB_LOGINS = {
    # file: (command, Secrets it may read)
    "create-users.yaml": (["python", "-m", "app.create_db_users"], {"superuser", "migration", "app"}),
    "migrate.yaml": (["alembic", "upgrade", "head"], {"migration"}),
    "copy-tasks.yaml": (["python", "-m", "scripts.copy_tasks", "copy", "/data/taskforge.db"], {"app"}),
    "move-id-counter.yaml": (["python", "-m", "scripts.copy_tasks", "move-id-counter"], {"migration"}),
    "verify-copy.yaml": (["python", "-m", "scripts.copy_tasks", "verify", "/data/taskforge.db"], {"app"}),
}


@pytest.mark.parametrize("name", JOB_FILES)
def test_job_runs_its_command_with_only_the_logins_it_needs(name):
    command, logins = JOB_LOGINS[name]
    obj = job(name)
    assert container(obj)["command"] == command
    assert "args" not in container(obj)
    assert secrets_used(obj) == {SECRETS[login] for login in logins}
    env = env_of(obj)
    assert env["DB_HOST"] == "taskforge-db"
    assert env["DB_PORT"] == "5432"
    assert env["DB_NAME"] == "taskforge"
    expected_passwords = {
        "superuser": "POSTGRES_PASSWORD", "migration": "DB_MIGRATION_PASSWORD", "app": "DB_APP_PASSWORD",
    }
    for login, var in expected_passwords.items():
        if login in logins:
            assert env[var] == ("secret", SECRETS[login], "password"), var
        else:
            assert var not in env, var


def test_migration_and_superuser_secrets_reach_no_long_running_pod(deployment, db):
    assert SECRETS["migration"] not in secrets_used(deployment) | secrets_used(db)
    assert SECRETS["superuser"] not in secrets_used(deployment)


# ---------- every pod: least privilege ----------

@pytest.mark.parametrize("path", [p for p in all_manifests() if load(p)["kind"] in ("Deployment", "Job")],
                         ids=lambda p: p.name)
def test_pod_runs_as_non_root_with_nothing_extra(path):
    obj = load(path)
    pod = pod_spec(obj)
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    # The container runtime's standard system-call filter (SPEC 9, 2026-12-13), set for the whole pod
    # and not switched off for the container.
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert "seccompProfile" not in container(obj).get("securityContext", {})
    assert pod["securityContext"]["runAsUser"] not in (0, None)
    c = container(obj)
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    assert c["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert "add" not in c["securityContext"]["capabilities"]
    assert c["securityContext"].get("privileged", False) is False
    # Either would publish the pod on the WSL network, bypassing ClusterIP.
    assert pod.get("hostNetwork", False) is False
    for port in c.get("ports", []):
        assert "hostPort" not in port


@pytest.mark.parametrize("path", all_manifests(), ids=lambda p: p.name)
def test_no_password_or_secret_value_in_git(path):
    obj = load(path)
    assert obj["kind"] != "Secret", "Secrets are created by hand, never stored in git"
    for name, value in env_of(obj).items() if obj["kind"] in ("Deployment", "Job") else []:
        if "PASSWORD" in name and not name.endswith("_FILE"):
            assert isinstance(value, tuple), f"{path.name}: {name} holds a literal value"
    assert not re.search(r"postgres(ql)?(\+psycopg)?://", path.read_text(encoding="utf-8"))


# ---------- k8s/README.md ----------

@pytest.fixture(scope="module")
def readme() -> str:
    return (K8S / "README.md").read_text(encoding="utf-8")


def test_readme_port_forward_is_localhost_only(readme):
    assert "port-forward svc/taskforge 8080:8000" in readme
    # --address 0.0.0.0 would open the app to the network.
    assert "--address" not in readme
    assert "0.0.0.0" not in readme
    # Postgres is never port-forwarded: everything reaches it from inside the cluster.
    assert "port-forward svc/taskforge-db" not in readme


def test_readme_never_puts_a_password_on_the_command_line(readme):
    assert "--from-literal" not in readme
    assert "PGPASSWORD" not in readme
    assert "--from-file=password=" in readme
    assert "shred -u" in readme


def test_readme_starts_jobs_with_create_and_never_applies_them_recursively(readme):
    for name in JOB_FILES:
        assert f"kubectl create -f jobs/{name}" in readme
        assert f"apply -f jobs/{name}" not in readme
    assert not re.search(r"apply\b[^\n]*(-R\b|--recursive)", readme)


def test_readme_never_deletes_the_whole_folder_or_runs_a_delete_of_postgres_data(readme):
    commands = [line.strip() for line in readme.splitlines() if line.startswith("    ")]
    for command in commands:
        assert not re.search(r"\bdelete -f\b", command), command
        assert "taskforge-pgdata" not in command or "delete" not in command, command
    # The only delete of the old disk is the hand-run one, a week after checking.
    old_disk_deletes = [c for c in commands if "delete" in c and "taskforge-data" in c]
    assert old_disk_deletes == ["sudo k3s kubectl delete pvc taskforge-data"]


def test_readme_stops_the_old_app_before_copying(readme):
    stop = readme.index("scale deployment/taskforge --replicas=0")
    assert stop < readme.index("kubectl create -f jobs/copy-tasks.yaml")
    assert stop < readme.index("kubectl create -f jobs/verify-copy.yaml")
    assert readme.index("kubectl create -f jobs/verify-copy.yaml") < readme.index("sudo k3s kubectl apply -f .")


def test_readme_builds_and_imports_the_image_the_manifests_use(readme, deployment):
    image = container(deployment)["image"]
    # v1 runs taskforge:local; a different name keeps it available for going back.
    assert image != "taskforge:local"
    assert f"docker build -t {image} ." in readme
    assert f"docker save {image} " in readme


def test_readme_says_what_deleting_a_claim_does(readme):
    assert "deletes the data together with its claim" in readme


def test_no_disk_carries_a_label_a_workload_uses():
    # Every label used by a Deployment or Job; no PersistentVolumeClaim may share one.
    workload_labels = set()
    for path in all_manifests():
        obj = load(path)
        if obj["kind"] in ("Deployment", "Job"):
            workload_labels |= set(obj["metadata"].get("labels", {}).items())
            workload_labels |= set(obj["spec"]["template"]["metadata"]["labels"].items())
    for path in all_manifests():
        obj = load(path)
        if obj["kind"] == "PersistentVolumeClaim":
            labels = set(obj["metadata"].get("labels", {}).items())
            assert not labels & workload_labels, path.name
            assert "app" not in obj["metadata"].get("labels", {}), path.name


def test_readme_never_hard_codes_a_backup_file_name(readme):
    # The restore test and the restore pick the newest backup themselves.
    assert not re.search(r"taskforge-\d{4}-\d{2}-\d{2}\.dump", readme)
    commands = [line for line in readme.splitlines() if line.startswith("    ")]
    for command in commands:
        assert not re.search(r"\d{4}-\d{2}-\d{2}", command), command
    # -File / -d: a folder whose name ends in .dump is never picked.
    assert "*.dump -File | Sort-Object LastWriteTime | Select-Object -Last 1).FullName taskforge-restore-test:/tmp/backup.dump" in readme
    assert '< "$(ls -td -- /mnt/c/Users/zekeh/taskforge-backups/*.dump | head -n 1)"' in readme


def test_readme_backup_only_gets_its_name_once_complete(readme):
    # A failed or cut-off pg_dump must never become the "newest .dump" that a restore picks.
    dumps = [line.strip() for line in readme.splitlines() if "pg_dump" in line and ">" in line]
    assert dumps == [
        'sudo k3s kubectl exec deploy/taskforge-db -- pg_dump -U taskforge_migrator -d taskforge -Fc '
        '> "$f.partial" && mv "$f.partial" "$f"'
    ]


# ---------- NetworkPolicy: who may reach Postgres ----------

@pytest.fixture
def netpol() -> dict:
    return load(K8S / "postgres-networkpolicy.yaml")


def test_networkpolicy_selects_the_postgres_pods(netpol, db):
    assert netpol["kind"] == "NetworkPolicy"
    assert netpol["apiVersion"] == "networking.k8s.io/v1"
    selector = netpol["spec"]["podSelector"]
    assert selector == {"matchLabels": {"app": "taskforge-db"}}
    assert selector["matchLabels"].items() <= db["spec"]["template"]["metadata"]["labels"].items()
    # Ingress only: incoming connections are limited; Postgres's own outgoing traffic is untouched.
    assert netpol["spec"]["policyTypes"] == ["Ingress"]


def test_networkpolicy_admits_only_the_app_and_job_pods_on_5432(netpol):
    rules = netpol["spec"]["ingress"]
    assert len(rules) == 1
    rule = rules[0]
    assert rule["ports"] == [{"protocol": "TCP", "port": 5432}]
    # Exactly one peer: a podSelector with no namespaceSelector (this namespace only) and no
    # ipBlock (which would let addresses outside the cluster in).
    assert rule["from"] == [{
        "podSelector": {"matchExpressions": [
            {"key": "app", "operator": "In", "values": ["taskforge", "taskforge-job"]},
        ]},
    }]


def test_every_pod_that_needs_postgres_is_admitted_and_nothing_else_is(netpol):
    admitted = set(netpol["spec"]["ingress"][0]["from"][0]["podSelector"]["matchExpressions"][0]["values"])
    for path in all_manifests():
        obj = load(path)
        if obj["kind"] not in ("Deployment", "Job"):
            continue
        app_label = obj["spec"]["template"]["metadata"]["labels"]["app"]
        needs_db = "DB_HOST" in env_of(obj)
        if needs_db:
            assert app_label in admitted, path.name
            assert env_of(obj)["DB_HOST"] == "taskforge-db", path.name
        else:
            # Only Postgres itself has no DB_HOST; it is the protected pod, not a client.
            assert app_label == "taskforge-db", path.name


def test_readme_applies_the_networkpolicy_with_postgres_in_step_5(readme):
    step5 = readme.split("## 5. Start Postgres")[1].split("## 6.")[0]
    assert "-f postgres-networkpolicy.yaml" in step5
    # The rule goes in before Postgres starts, so it is never reachable without it.
    assert step5.index("-f postgres-networkpolicy.yaml") < step5.index("-f postgres-deployment.yaml")


def test_readme_hardening_steps(readme):
    step17 = readme.split("## 17.")[1].split("## 18.")[0]
    step18 = readme.split("## 18.")[1].split("# Part B")[0]
    assert ('sudo k3s kubectl exec deploy/taskforge-db -- psql -U postgres -d taskforge -v ON_ERROR_STOP=1 '
            '-c "REVOKE ALL ON DATABASE postgres FROM PUBLIC" -c "REVOKE ALL ON DATABASE template1 FROM PUBLIC"') in step17
    assert "sudo k3s kubectl apply -f ." in step17
    # Test step: an unlabeled pod is blocked, a Job-labeled pod gets through, another namespace is
    # blocked even with the label, both users are refused template1, every pod has seccomp,
    # and the app still works.
    runs = [line.strip() for line in step18.splitlines() if "kubectl run np-test" in line]
    assert len(runs) == 3
    unlabeled, labeled, other_ns = runs
    assert "--labels" not in unlabeled and " -n " not in unlabeled
    assert "--labels=app=taskforge-job" in labeled and " -n " not in labeled
    assert "-n monitoring" in other_ns and "--labels=app=taskforge-job" in other_ns
    for run in runs:
        # Throwaway: removed afterwards, never restarted, pinned image, nothing exposed.
        assert "--rm -i --restart=Never" in run
        # A new pod is blocked by the NetworkPolicy for its first few seconds whatever its labels,
        # so each check waits before trying (otherwise check 2 could wrongly say "no response").
        assert re.search(r'-- sh -c "sleep 15; pg_isready -h taskforge-db(\.default)? -p 5432 -t 5"$', run), run
        assert f"--image={conftest.POSTGRES_IMAGE} " in run
        assert "--port" not in run and "--expose" not in run
        # A test pod labeled app=taskforge would be picked up by the app's Service.
        assert not re.search(r"\bapp=taskforge(-db)?(?![\w-])", run), run
    assert "psql -U taskforge_app -d template1" in step18
    assert "psql -U taskforge_migrator -d template1" in step18
    assert "seccompProfile.type" in step18
    assert "step 13" in step18 and "step 7" in step18


def test_top_readme_gives_the_compose_one_time_revoke():
    top = (K8S.parent / "README.md").read_text(encoding="utf-8")
    assert ('docker compose exec db psql -U postgres -d taskforge -v ON_ERROR_STOP=1 '
            '-c "REVOKE ALL ON DATABASE postgres FROM PUBLIC" -c "REVOKE ALL ON DATABASE template1 FROM PUBLIC"') in top
    assert 'docker compose exec db psql -U taskforge_app -d template1 -c "SELECT 1"' in top


@pytest.mark.parametrize("name", ["README.md", "k8s/README.md", "SPEC.md", "CLAUDE.md"])
def test_docs_hold_no_leftover_template_placeholders(name):
    text = (K8S.parent / name).read_text(encoding="utf-8")
    assert not re.search(r"\{[A-Z_]{2,}\}", text), name


def test_readme_checks_disk_labels_after_apply(readme):
    assert "sudo k3s kubectl get pvc --show-labels" in readme
    assert "sudo k3s kubectl label pvc taskforge-data app-" in readme


def test_readme_backups_go_outside_the_repo(readme):
    # The backup's file name is set in "f=..." and pg_dump writes only to "$f.partial".
    names = [line.strip() for line in readme.splitlines() if line.strip().startswith("f=")]
    assert names
    for line in names:
        target = line[2:]
        assert target.startswith("/mnt/c/Users/zekeh/taskforge-backups/"), target
        assert target.endswith(".dump"), target
        assert "Agentic Project" not in target


def test_readme_pins_the_restore_test_image(readme):
    refs = re.findall(r"\bpostgres:[\w.\-]+(?:@sha256:[0-9a-fA-F]+)?", readme)
    assert refs and set(refs) == {conftest.POSTGRES_IMAGE}


def test_readme_restore_test_container_has_no_network(readme):
    # It accepts logins without a password, so nothing else may be able to reach it.
    runs = [line for line in readme.splitlines() if "docker run" in line]
    assert runs
    for line in runs:
        assert "--network none" in line
        assert " -p " not in line and "--publish" not in line


def test_readme_password_files_never_reach_the_disk(readme):
    secret_lines = [line for line in readme.splitlines() if "taskforge-secrets" in line]
    assert secret_lines
    for line in secret_lines:
        assert "/dev/shm/taskforge-secrets" in line, line
