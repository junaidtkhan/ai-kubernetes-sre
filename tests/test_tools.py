from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from kubernetes import client

from agent import tools
from agent.redact import redact, redact_setting


def use_api(monkeypatch, **methods):
    api = SimpleNamespace(**methods)
    monkeypatch.setattr(tools, "k8s", SimpleNamespace(core=api, apps=api))


def test_get_pod_logs_shortens_timestamps_and_hides_passwords(monkeypatch):
    calls = []

    def read_log(**kwargs):
        calls.append(kwargs)
        return (
            "2026-12-21T10:32:12.123456789Z Database connection failed\n"
            "2026-12-21T10:32:13Z Using postgresql://app:hunter2@db/orders\n"
            "continuation line 2026-12-21T10:32:14.5Z kept\n"
        )

    use_api(monkeypatch, read_namespaced_pod_log=read_log)

    result = tools.get_pod_logs("demo", "web-1", tail_lines=5, previous=True)

    assert calls[0]["timestamps"] is True
    assert calls[0]["previous"] is True
    assert "container" not in calls[0]
    assert result == (
        "2026-12-21T10:32:12Z Database connection failed\n"
        "2026-12-21T10:32:13Z Using postgresql://app:***@db/orders\n"
        "continuation line 2026-12-21T10:32:14.5Z kept\n"
    )


def test_describe_pod_shows_why_a_container_waits_and_how_it_ended(monkeypatch):
    killed = client.V1ContainerStateTerminated(
        reason="OOMKilled",
        exit_code=137,
        finished_at=datetime(2026, 12, 28, 2, 26, tzinfo=timezone.utc),
    )
    status = client.V1ContainerStatus(
        name="app",
        image="app:1",
        image_id="",
        ready=False,
        restart_count=4,
        state=client.V1ContainerState(
            waiting=client.V1ContainerStateWaiting(reason="CrashLoopBackOff")
        ),
        last_state=client.V1ContainerState(terminated=killed),
    )
    pod = client.V1Pod(
        metadata=client.V1ObjectMeta(name="web-1", namespace="demo"),
        spec=client.V1PodSpec(containers=[], node_name="node"),
        status=client.V1PodStatus(phase="Running", container_statuses=[status]),
    )
    use_api(
        monkeypatch,
        read_namespaced_pod=lambda **kwargs: pod,
        list_namespaced_event=lambda **kwargs: SimpleNamespace(items=[]),
    )

    [container] = tools.describe_pod("demo", "web-1")["containers"]

    assert container["waiting_reason"] == "CrashLoopBackOff"
    assert container["terminated"] is None
    assert container["last_terminated"] == {
        "reason": "OOMKilled",
        "exit_code": 137,
        "finished_at": "2026-12-28T02:26:00Z",
    }


def test_get_deployment_redacts_values_and_names_their_sources(monkeypatch):
    container = client.V1Container(
        name="checkout",
        image="checkout:latest",
        env=[
            client.V1EnvVar("DATABASE_URL", "postgresql://app:hunter2@db:5432/orders"),
            client.V1EnvVar("API_TOKEN", "secret-token"),
            client.V1EnvVar("APP_MODE", "production"),
            client.V1EnvVar(
                "SMTP_HOST",
                value_from=client.V1EnvVarSource(
                    secret_key_ref=client.V1SecretKeySelector(name="smtp", key="host")
                ),
            ),
        ],
        env_from=[
            client.V1EnvFromSource(
                config_map_ref=client.V1ConfigMapEnvSource(name="settings")
            )
        ],
    )
    deployment = client.V1Deployment(
        metadata=client.V1ObjectMeta(name="checkout-service", namespace="demo"),
        spec=client.V1DeploymentSpec(
            replicas=1,
            selector=client.V1LabelSelector(),
            template=client.V1PodTemplateSpec(
                spec=client.V1PodSpec(containers=[container])
            ),
        ),
        status=client.V1DeploymentStatus(ready_replicas=1, available_replicas=1),
    )
    use_api(monkeypatch, read_namespaced_deployment=lambda **kwargs: deployment)

    [result] = tools.get_deployment("demo", "checkout-service")["containers"]
    env = {item["name"]: item for item in result["env"]}

    assert env["DATABASE_URL"]["value"] == "postgresql://app:***@db:5432/orders"
    assert env["API_TOKEN"]["value"] == "***"
    assert env["APP_MODE"]["value"] == "production"
    assert env["SMTP_HOST"]["value_from"] == "Secret smtp, key host"
    assert result["env_from"] == ["all keys of ConfigMap settings"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("redis://:pw@cache:6379", "redis://:***@cache:6379"),
        ("mongodb://app:p@ss@db/x", "mongodb://app:***@db/x"),
        ("--db-password=hunter2 --port=80", "--db-password=*** --port=80"),
        ("GET http://shop:8080/checkout", "GET http://shop:8080/checkout"),
        ("duplicate key: orders_pkey", "duplicate key: orders_pkey"),
    ],
)
def test_redact(text, expected):
    assert redact(text) == expected


def test_redact_setting_keeps_missing_values():
    assert redact_setting("DB_PASSWORD", None) is None
    assert redact_setting("DB_PASSWORD", "x") == "***"
