"""Checks the k3s files in k8s/ say what SPEC.md and the deploy request need.

These read the YAML only; they do not talk to a cluster.
"""
from pathlib import Path

import pytest
import yaml

K8S = Path(__file__).resolve().parent.parent / "k8s"


def load(name: str) -> dict:
    docs = list(yaml.safe_load_all((K8S / name).read_text(encoding="utf-8")))
    assert len(docs) == 1, f"{name} should hold exactly one object"
    return docs[0]


@pytest.fixture
def deployment() -> dict:
    return load("deployment.yaml")


@pytest.fixture
def pvc() -> dict:
    return load("pvc.yaml")


@pytest.fixture
def service() -> dict:
    return load("service.yaml")


def container(deployment: dict) -> dict:
    containers = deployment["spec"]["template"]["spec"]["containers"]
    assert len(containers) == 1
    return containers[0]


def test_deployment_runs_one_copy(deployment):
    assert deployment["kind"] == "Deployment"
    assert deployment["spec"]["replicas"] == 1
    # Old and new copies must never share the SQLite file at the same time.
    assert deployment["spec"]["strategy"]["type"] == "Recreate"


def test_deployment_uses_local_image_never_pulled(deployment):
    c = container(deployment)
    assert c["image"] == "taskforge:local"
    assert c["imagePullPolicy"] == "Never"


def test_deployment_runs_as_non_root(deployment):
    pod = deployment["spec"]["template"]["spec"]
    assert pod["securityContext"]["runAsNonRoot"] is True
    # Same uid the Dockerfile creates; 0 would be root.
    assert pod["securityContext"]["runAsUser"] == 10001
    c = container(deployment)
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    assert c["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert c["securityContext"].get("privileged", False) is False
    assert pod["automountServiceAccountToken"] is False


def test_deployment_matches_dockerfile_user(deployment):
    dockerfile = (K8S.parent / "Dockerfile").read_text(encoding="utf-8")
    uid = deployment["spec"]["template"]["spec"]["securityContext"]["runAsUser"]
    assert f"--uid {uid}" in dockerfile


def test_data_volume_is_the_claim_mounted_at_data(deployment, pvc):
    pod = deployment["spec"]["template"]["spec"]
    mounts = container(deployment)["volumeMounts"]
    assert [m["mountPath"] for m in mounts] == ["/data"]
    volume = next(v for v in pod["volumes"] if v["name"] == mounts[0]["name"])
    assert volume["persistentVolumeClaim"]["claimName"] == pvc["metadata"]["name"]


def test_pvc_uses_default_storage(pvc):
    assert pvc["kind"] == "PersistentVolumeClaim"
    # No storageClassName means k3s's default storage (local-path).
    assert "storageClassName" not in pvc["spec"]
    assert pvc["spec"]["accessModes"] == ["ReadWriteOnce"]


def test_service_is_not_exposed_to_the_network(service):
    assert service["kind"] == "Service"
    # ClusterIP: no NodePort/LoadBalancer, no externalIPs. Reached only via
    # kubectl port-forward on localhost.
    assert service["spec"]["type"] == "ClusterIP"
    assert "externalIPs" not in service["spec"]
    for port in service["spec"]["ports"]:
        assert "nodePort" not in port


def test_pod_does_not_use_host_network_or_ports(deployment):
    # Either would publish the app on the WSL network, bypassing ClusterIP.
    pod = deployment["spec"]["template"]["spec"]
    assert pod.get("hostNetwork", False) is False
    for port in container(deployment)["ports"]:
        assert "hostPort" not in port


def test_k8s_folder_holds_only_the_reviewed_files():
    # README step 4 applies the whole folder, so any new file goes live.
    assert sorted(p.name for p in K8S.iterdir()) == [
        "README.md", "deployment.yaml", "pvc.yaml", "service.yaml",
    ]


def test_service_points_at_the_app(service, deployment):
    labels = deployment["spec"]["template"]["metadata"]["labels"]
    assert service["spec"]["selector"].items() <= labels.items()
    assert deployment["spec"]["selector"]["matchLabels"].items() <= labels.items()
    port_names = {p["name"]: p["containerPort"] for p in container(deployment)["ports"]}
    assert service["spec"]["ports"][0]["targetPort"] in port_names
    assert port_names["http"] == 8000


def test_readme_port_forward_is_localhost_only():
    readme = (K8S / "README.md").read_text(encoding="utf-8")
    assert "port-forward svc/taskforge 8080:8000" in readme
    # --address 0.0.0.0 would open the app to the network.
    assert "--address" not in readme
    assert "0.0.0.0" not in readme
