from contextlib import contextmanager

from kubernetes.client.exceptions import ApiException
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import StrictInt
from pydantic import StrictBool
from typing import Literal
import re

server = MCPServer("AI Kubernetes SRE")



MAX_LIST_ITEMS = 100
MAX_LOG_CHARS = 20_000
MAX_METRIC_SERIES = 20
MAX_METRIC_MINUTES = 360


def limit_list_output(items: list, limit: int = MAX_LIST_ITEMS) -> dict:
    total = len(items)
    bounded_items = items[:limit]

    return {
        "items": bounded_items,
        "total": total,
        "returned": len(bounded_items),
        "truncated": total > limit,
    }




@contextmanager
def kubernetes_errors(target: str):
    """Tell the agent why a Kubernetes request failed."""
    try:
        yield
    except ApiException as exc:
        if exc.status == 404:
            message = f"Not found: {target}."
        elif exc.status == 403:
            message = f"Access denied: {target}."
        else:
            message = f"Kubernetes API error (HTTP {exc.status}): {target}."

        raise ToolError(message) from exc




def validate_namespace(namespace: str) -> None:
    if (
        not isinstance(namespace, str)
        or not namespace
        or len(namespace) > 63
        or not re.fullmatch(
            r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?",
            namespace,
        )
    ):
        raise ToolError(
            "Invalid namespace: must be a valid Kubernetes "
            "namespace name (lowercase alphanumeric characters "
            "or hyphens, maximum 63 characters)."
        )

def validate_resource_name(name: str, resource_type: str) -> None:
    if (
        not isinstance(name, str)
        or not 1 <= len(name) <= 253
        or not all(
            label
            and len(label) <= 63
            and re.fullmatch(
                r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?",
                label,
            )
            for label in name.split(".")
        )
    ):
        raise ToolError(
            f"Invalid {resource_type}: must be a valid Kubernetes "
            "resource name."
        )








@server.tool()
def get_pods(namespace: str) -> dict:
    """List pods in a Kubernetes namespace, with the Deployment that manages each."""

    validate_namespace(namespace)

    from agent.tools import get_pods as k8s_get_pods

    with kubernetes_errors(f"pods in namespace '{namespace}'"):
        return limit_list_output(k8s_get_pods(namespace))




@server.tool()
def get_pod_logs(
    namespace: str,
    pod_name: str,
    tail_lines: StrictInt = 200,
    previous: StrictBool = False,
) -> str:
    """Retrieve logs from a Kubernetes pod."""

    validate_namespace(namespace)

    validate_resource_name(pod_name, "pod name")

    if (
        isinstance(tail_lines, bool)
        or not isinstance(tail_lines, int)
        or not 1 <= tail_lines <= 1000
    ):
        raise ToolError(
            "Invalid tail_lines: must be an integer between 1 and 1000."
        )

    from agent.tools import get_pod_logs as k8s_get_pod_logs

    with kubernetes_errors(f"logs of pod '{pod_name}' in namespace '{namespace}'"):
        logs = k8s_get_pod_logs(
            namespace,
            pod_name,
            tail_lines=tail_lines,
            previous=previous,
        )

    if len(logs) > MAX_LOG_CHARS:
        logs = (
            logs[:MAX_LOG_CHARS]
            + "\n...[TRUNCATED: log output exceeded 20000 characters]"
        )

    return logs





@server.tool()
def describe_pod(namespace: str, pod_name: str) -> dict:
    """Describe a Kubernetes pod, including status and container details."""

    validate_namespace(namespace)

    validate_resource_name(pod_name, "pod name")

    from agent.tools import describe_pod as k8s_describe_pod

    with kubernetes_errors(f"pod '{pod_name}' in namespace '{namespace}'"):
        result = k8s_describe_pod(namespace, pod_name)

    if isinstance(result, dict) and isinstance(result.get("events"), list):
        result["events"] = limit_list_output(
            result["events"],
            limit=50,
        )

    return result




@server.tool()
def get_events(namespace: str) -> dict:
    """Retrieve Kubernetes events from a namespace."""

    validate_namespace(namespace)

    from agent.tools import get_events as k8s_get_events

    with kubernetes_errors(f"events in namespace '{namespace}'"):
        return limit_list_output(k8s_get_events(namespace))




@server.tool()
def get_deployment(namespace: str, deployment_name: str) -> dict:
    """Retrieve details about a Kubernetes deployment.

    Use the deployment name reported by get_pods.
    """

    validate_namespace(namespace)

    validate_resource_name(deployment_name, "deployment name")

    from agent.tools import get_deployment as k8s_get_deployment

    with kubernetes_errors(
        f"deployment '{deployment_name}' in namespace '{namespace}'"
    ):
        return k8s_get_deployment(namespace, deployment_name)




@server.tool()
def get_services(namespace: str) -> dict:
    """List Kubernetes services in a namespace."""

    validate_namespace(namespace)

    from agent.tools import get_services as k8s_get_services

    with kubernetes_errors(f"services in namespace '{namespace}'"):
        return limit_list_output(k8s_get_services(namespace))





@server.tool()
def get_endpoints(namespace: str) -> dict:
    """Retrieve Kubernetes service endpoints in a namespace."""

    validate_namespace(namespace)

    from agent.tools import get_endpoints as k8s_get_endpoints

    with kubernetes_errors(f"endpoints in namespace '{namespace}'"):
        return limit_list_output(k8s_get_endpoints(namespace))




@server.tool()
def query_metrics(
    namespace: str,
    metric: Literal[
        "cpu_usage",
        "memory_usage",
        "memory_limit_percent",
        "restarts",
    ],
    pod_name: str | None = None,
    minutes: StrictInt = 30,
) -> dict:
    """Query recent Prometheus metrics for the containers in a namespace.

    Use this to see how a value changed over time, such as when restarts
    began or whether memory approached its limit. Optionally filter by pod.
    minutes is how far back to look (5 to 360). An empty series list means
    no data was recorded; it does not mean the value was zero.
    """

    validate_namespace(namespace)

    if pod_name is not None:
        validate_resource_name(pod_name, "pod name")

    if not 5 <= minutes <= MAX_METRIC_MINUTES:
        raise ToolError(
            "Invalid minutes: must be an integer between 5 and "
            f"{MAX_METRIC_MINUTES}."
        )

    from agent import metrics

    try:
        result = metrics.query_metrics(
            namespace,
            metric,
            pod_name=pod_name,
            minutes=minutes,
        )
    except metrics.MetricsError as exc:
        raise ToolError(str(exc)) from exc

    result["series"] = limit_list_output(
        result["series"],
        limit=MAX_METRIC_SERIES,
    )

    return result




if __name__ == "__main__":
    server.run(transport="stdio")
