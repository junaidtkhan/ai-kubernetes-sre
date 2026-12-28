"""Tests against the real demo cluster. Start it with ./scripts/demo.sh up."""

import json
import subprocess
import time
from pathlib import Path

import pytest
from dotenv import load_dotenv
from kubernetes import client
from kubernetes.client.exceptions import ApiException

load_dotenv()

from agent import remediate, tools  # noqa: E402  (needs KUBECONFIG first)

pytestmark = pytest.mark.cluster

CONTEXT = "kind-ai-sre"
MANIFESTS = Path(__file__).parent.parent / "kubernetes"


def kubectl(*args: str) -> None:
    config = Path.home() / ".kube" / "config"
    subprocess.run(
        ["kubectl", "--kubeconfig", config, "--context", CONTEXT, *args], check=True
    )


@pytest.mark.parametrize(
    "tool", [tools.get_pods, tools.get_events, tools.get_services, tools.get_endpoints]
)
def test_list_tools_work_with_the_agents_account(tool):
    assert isinstance(tool("demo"), list)


def test_the_agents_account_is_read_only():
    review = client.AuthorizationV1Api(tools.k8s.api).create_self_subject_rules_review(
        {"spec": {"namespace": "demo"}}
    )
    # Every account may ask Kubernetes about its own identity and permissions.
    rules = [
        rule
        for rule in review.status.resource_rules
        if not {"authorization.k8s.io", "authentication.k8s.io"} & set(rule.api_groups)
    ]

    assert rules
    for rule in rules:
        assert set(rule.verbs) <= {"get", "list", "watch"}, rule
        assert not {"*", "secrets", "configmaps"} & set(rule.resources), rule


@pytest.mark.parametrize("namespace", ["default", "kube-system"])
def test_the_agent_cannot_read_other_namespaces(namespace):
    with pytest.raises(ApiException) as error:
        tools.get_pods(namespace)

    assert error.value.status == 403


def test_loki_and_prometheus_follow_the_agents_permissions():
    for permission in [("get", "pods", "log"), ("list", "pods")]:
        assert tools.may_read("demo", *permission)
        assert not tools.may_read("kube-system", *permission)


@pytest.fixture
def crash_incident():
    kubectl("apply", "-f", str(MANIFESTS / "checkout.yaml"))
    kubectl("-n", "demo", "rollout", "status", "deployment/checkout-service")
    kubectl("apply", "-f", str(MANIFESTS / "broken-checkout.yaml"))
    yield
    kubectl("apply", "-f", str(MANIFESTS / "checkout.yaml"))
    kubectl("-n", "demo", "rollout", "status", "deployment/checkout-service")


def wait_for_the_cause_in_the_logs() -> None:
    """Wait until the logs of a crashed run show the wrong hostname."""
    deadline = time.monotonic() + 120

    while time.monotonic() < deadline:
        for pod in tools.get_pods("demo"):
            if pod["deployment"] != "checkout-service" or not pod["restarts"]:
                continue
            try:
                logs = tools.get_pod_logs("demo", pod["name"], previous=True)
            except ApiException:
                continue  # The pod was replaced in the meantime.
            if "wrong-host" in logs:
                return
        time.sleep(2)

    pytest.fail("No crashed checkout pod logged the wrong hostname")


def test_incident_is_visible_and_an_approved_rollback_ends_it(
    crash_incident, monkeypatch, tmp_path
):
    wait_for_the_cause_in_the_logs()

    # The history shows the change that caused it.
    [latest, *_] = tools.get_deployment_history("demo", "checkout-service")["revisions"]
    [change] = latest["changes_from_previous"]
    assert change["field"] == "containers.checkout.env.DATABASE_URL"
    assert "@postgres:" in change["before"]
    assert "@wrong-host:" in change["after"]

    monkeypatch.setattr(remediate, "ask_for_approval", lambda name: True)
    audit = tmp_path / "audit.jsonl"

    # The agent's own account cannot apply the fix.
    with pytest.raises(ApiException) as error:
        remediate.remediate(
            tools.k8s.apps, "agent", "checkout-service", "demo", None, audit
        )
    assert error.value.status == 403

    # A person's account can.
    apps, cluster = remediate.connect(str(Path.home() / ".kube" / "config"), CONTEXT)
    assert remediate.remediate(apps, cluster, "checkout-service", "demo", None, audit)

    assert [json.loads(line)["result"] for line in audit.read_text().splitlines()] == [
        "approved",
        "rejected (HTTP 403)",
        "approved",
        "stable",
    ]
    history = tools.get_deployment_history("demo", "checkout-service")
    assert history["last_change"]["by"] == remediate.FIELD_MANAGER
