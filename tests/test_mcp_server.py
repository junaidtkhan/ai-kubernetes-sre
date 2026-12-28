import pytest
from kubernetes.client.exceptions import ApiException
from mcp import Client
from agent import tools as k8s_tools
from agent.mcp_server import server
from types import SimpleNamespace
import json



@pytest.mark.anyio
async def test_mcp_tool_discovery():
    async with Client(server) as client:
        result = await client.list_tools()

    tool_names = {tool.name for tool in result.tools}

    expected_tools = {
        "get_pods",
        "get_pod_logs",
        "describe_pod",
        "get_events",
        "get_deployment",
        "get_deployment_history",
        "get_services",
        "get_endpoints",
        "query_metrics",
        "query_logs",
    }

    assert tool_names == expected_tools




@pytest.mark.anyio
async def test_get_pods_rejects_invalid_namespace():
    async with Client(server) as client:
        for namespace in ["", "INVALID", "demo/prod"]:
            result = await client.call_tool(
                "get_pods",
                {"namespace": namespace},
            )

            assert result.is_error




@pytest.mark.anyio
async def test_describe_pod_rejects_invalid_pod_name():
    async with Client(server) as client:
        invalid_names = [
            "",
            "INVALID",
            "checkout/service",
            "checkout..service",
        ]

        for pod_name in invalid_names:
            result = await client.call_tool(
                "describe_pod",
                {
                    "namespace": "demo",
                    "pod_name": pod_name,
                },
            )

            assert result.is_error





@pytest.mark.anyio
async def test_get_pod_logs_rejects_invalid_tail_lines():
    async with Client(server) as client:
        for tail_lines in [0, 1001, -1, "200", True]:
            result = await client.call_tool(
                "get_pod_logs",
                {
                    "namespace": "demo",
                    "pod_name": "checkout-service",
                    "tail_lines": tail_lines,
                },
            )

            assert result.is_error




@pytest.mark.anyio
async def test_get_pod_logs_rejects_invalid_previous_type():
    async with Client(server) as client:
        for previous in ["false", "true", 0, 1, None]:
            result = await client.call_tool(
                "get_pod_logs",
                {
                    "namespace": "demo",
                    "pod_name": "checkout-service",
                    "previous": previous,
                },
            )

            assert result.is_error




@pytest.mark.anyio
async def test_get_pods_calls_existing_tool(monkeypatch):
    expected = [{"name": "checkout-service-test"}]

    def mock_get_pods(namespace):
        assert namespace == "demo"
        return expected

    monkeypatch.setattr(k8s_tools, "get_pods", mock_get_pods)

    async with Client(server) as client:
        result = await client.call_tool(
            "get_pods",
            {"namespace": "demo"},
        )

    assert not result.is_error


    response = json.loads(result.content[0].text)

    assert response["items"] == expected
    assert response["total"] == 1
    assert response["returned"] == 1
    assert response["truncated"] is False





@pytest.mark.anyio
async def test_get_pods_propagates_tool_error(monkeypatch):
    def mock_get_pods(namespace):
        raise RuntimeError("Kubernetes API unavailable")

    monkeypatch.setattr(k8s_tools, "get_pods", mock_get_pods)

    async with Client(server) as client:
        result = await client.call_tool(
            "get_pods",
            {"namespace": "demo"},
        )

    assert result.is_error





@pytest.mark.parametrize(
    ("status", "message"),
    [
        (404, "Not found: deployment 'app' in namespace 'demo'."),
        (403, "Access denied: deployment 'app' in namespace 'demo'."),
        (500, "Kubernetes API error (HTTP 500)"),
    ],
)
@pytest.mark.anyio
async def test_kubernetes_errors_are_explained(monkeypatch, status, message):
    def mock_get_deployment(namespace, deployment_name):
        raise ApiException(status=status, reason="raw reason")

    monkeypatch.setattr(k8s_tools, "get_deployment", mock_get_deployment)

    async with Client(server) as client:
        result = await client.call_tool(
            "get_deployment",
            {"namespace": "demo", "deployment_name": "app"},
        )

    assert result.is_error
    assert message in result.content[0].text




def logs_error(status, message):
    def fake_logs(*args, **kwargs):
        exc = ApiException(status=status, reason="raw reason")
        exc.body = json.dumps({"message": message}) if message else None
        raise exc

    return fake_logs


@pytest.mark.parametrize(
    ("status", "body", "previous", "expected"),
    [
        (
            400,
            'previous terminated container "app" in pod "web-1" not found',
            True,
            [
                'Kubernetes says: previous terminated container "app" '
                'in pod "web-1" not found. previous=true needs',
                "Use previous=false",
            ],
        ),
        (404, None, True, ["Not found", "query_logs without pod_name"]),
        (404, None, False, ["Not found", "query_logs without pod_name"]),
        (400, None, False, ["Kubernetes API error (HTTP 400)"]),
        (
            400,
            "a container name must be specified for pod web-1, "
            "choose one of: [app proxy]",
            False,
            ["choose one of: [app proxy]"],
        ),
    ],
)
@pytest.mark.anyio
async def test_pod_log_errors_say_what_to_do(
    monkeypatch, status, body, previous, expected
):
    monkeypatch.setattr(k8s_tools, "get_pod_logs", logs_error(status, body))

    async with Client(server) as client:
        result = await client.call_tool(
            "get_pod_logs",
            {"namespace": "demo", "pod_name": "web-1", "previous": previous},
        )

    assert result.is_error
    for text in expected:
        assert text in result.content[0].text
    if not previous:
        assert "previous=false" not in result.content[0].text


def make_pod(labels, owners):
    return SimpleNamespace(
        metadata=SimpleNamespace(
            labels=labels,
            owner_references=[
                SimpleNamespace(kind=kind, name=name) for kind, name in owners
            ],
        )
    )


@pytest.mark.parametrize(
    ("labels", "owners", "expected"),
    [
        (
            {"pod-template-hash": "67878964d6"},
            [("ReplicaSet", "checkout-service-67878964d6")],
            "checkout-service",
        ),
        ({"app": "web"}, [("ReplicaSet", "web-abc")], None),
        ({"app": "db"}, [("StatefulSet", "db")], None),
        (None, [], None),
    ],
)
def test_get_deployment_name(labels, owners, expected):
    assert k8s_tools.get_deployment_name(make_pod(labels, owners)) == expected




@pytest.mark.anyio
async def test_get_deployment_preserves_secret_redaction(monkeypatch):
    expected = {
        "name": "checkout-service",
        "env": {
            "DATABASE_URL": "postgresql://postgres:***@postgres:5432/orders",
            "API_TOKEN": "***",
        },
    }

    def mock_get_deployment(namespace, deployment_name):
        return expected

    monkeypatch.setattr(
        k8s_tools,
        "get_deployment",
        mock_get_deployment,
    )

    async with Client(server) as client:
        result = await client.call_tool(
            "get_deployment",
            {
                "namespace": "demo",
                "deployment_name": "checkout-service",
            },
        )

    assert not result.is_error
    assert "***" in str(result)
    assert "password123" not in str(result)
    assert "secret-token" not in str(result)




@pytest.mark.anyio
async def test_get_pod_logs_calls_existing_tool(monkeypatch):
    expected = "Application started successfully"

    def mock_get_pod_logs(
        namespace,
        pod_name,
        tail_lines=200,
        previous=False,
        container=None,
    ):
        assert container == "checkout"
        assert namespace == "demo"
        assert pod_name == "checkout-service"
        assert tail_lines == 50
        assert previous is True
        return expected

    monkeypatch.setattr(
        k8s_tools,
        "get_pod_logs",
        mock_get_pod_logs,
    )

    async with Client(server) as client:
        result = await client.call_tool(
            "get_pod_logs",
            {
                "namespace": "demo",
                "pod_name": "checkout-service",
                "tail_lines": 50,
                "previous": True,
                "container": "checkout",
            },
        )

    assert not result.is_error
    assert expected in str(result)




@pytest.mark.anyio
async def test_get_pod_logs_keeps_newest_lines(monkeypatch):
    from agent.mcp_server import MAX_LOG_CHARS

    lines = [f"line {i:05}" for i in range(MAX_LOG_CHARS)]

    monkeypatch.setattr(
        k8s_tools,
        "get_pod_logs",
        lambda *args, **kwargs: "\n".join(lines),
    )

    async with Client(server) as client:
        result = await client.call_tool(
            "get_pod_logs",
            {
                "namespace": "demo",
                "pod_name": "checkout-service",
            },
        )

    assert not result.is_error

    notice, *kept = result.content[0].text.split("\n")

    assert notice.startswith("[TRUNCATED:")
    assert kept == lines[-len(kept):]
    assert MAX_LOG_CHARS - 20 < len("\n".join(kept)) <= MAX_LOG_CHARS




@pytest.mark.parametrize("end", ["", "\n"])
def test_limit_log_output_keeps_end_of_single_long_line(end):
    from agent.mcp_server import MAX_LOG_CHARS, limit_log_output

    logs = "a" * MAX_LOG_CHARS + "the error" + end

    assert limit_log_output(logs).endswith("the error" + end)




@pytest.mark.anyio
async def test_get_pods_truncates_large_output(monkeypatch):
    expected = [{"name": f"pod-{i}"} for i in range(150)]

    monkeypatch.setattr(
        k8s_tools,
        "get_pods",
        lambda namespace: expected,
    )

    async with Client(server) as client:
        result = await client.call_tool(
            "get_pods",
            {"namespace": "demo"},
        )

    assert not result.is_error

    response = json.loads(result.content[0].text)

    assert len(response["items"]) == 100
    assert response["total"] == 150
    assert response["returned"] == 100
    assert response["truncated"] is True




@pytest.mark.anyio
async def test_describe_pod_truncates_events(monkeypatch):
    expected_events = [
        {"reason": f"Event-{i}"}
        for i in range(75)
    ]

    monkeypatch.setattr(
        k8s_tools,
        "describe_pod",
        lambda namespace, pod_name: {
            "name": pod_name,
            "events": expected_events,
        },
    )

    async with Client(server) as client:
        result = await client.call_tool(
            "describe_pod",
            {
                "namespace": "demo",
                "pod_name": "checkout-service",
            },
        )

    assert not result.is_error

    response = json.loads(result.content[0].text)

    assert len(response["events"]["items"]) == 50
    assert response["events"]["total"] == 75
    assert response["events"]["returned"] == 50
    assert response["events"]["truncated"] is True


@pytest.mark.parametrize(
    ("tool", "arguments", "permission"),
    [
        ("query_logs", {}, ("payments", "get", "pods", "log")),
        ("query_metrics", {"metric": "restarts"}, ("payments", "list", "pods")),
    ],
)
@pytest.mark.anyio
async def test_other_namespaces_cannot_be_read_through_loki_or_prometheus(
    monkeypatch, tool, arguments, permission
):
    asked = []

    def deny(*permission):
        asked.append(permission)
        return False

    monkeypatch.setattr(k8s_tools, "may_read", deny)
    monkeypatch.setattr(
        "requests.get", lambda *args, **kwargs: pytest.fail("The query was sent")
    )

    async with Client(server) as client:
        result = await client.call_tool(tool, {"namespace": "payments", **arguments})

    assert result.is_error
    assert "Access denied" in result.content[0].text
    assert asked == [permission]


@pytest.mark.parametrize(
    ("tool", "arguments", "hinted"),
    [
        ("query_metrics", {"metric": "restarts", "pod_name": "web"}, True),
        ("query_metrics", {"metric": "restarts"}, False),
        ("query_logs", {"pod_name": "web"}, True),
        # With a filter, no result can simply mean that nothing matched.
        ("query_logs", {"pod_name": "web", "contains": "error"}, False),
        ("query_logs", {}, False),
    ],
)
@pytest.mark.anyio
async def test_says_that_the_pod_name_may_be_wrong(monkeypatch, tool, arguments, hinted):
    monkeypatch.setattr("agent.metrics.get_query_result", lambda *args: [])
    monkeypatch.setattr("agent.logs.get_query_result", lambda *args: [])

    async with Client(server) as client:
        result = await client.call_tool(tool, {"namespace": "demo", **arguments})

    assert not result.is_error
    assert ("hint" in json.loads(result.content[0].text)) is hinted
