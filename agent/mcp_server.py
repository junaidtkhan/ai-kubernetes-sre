from contextlib import contextmanager

from kubernetes.client.exceptions import ApiException
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import StrictInt
from pydantic import StrictBool
from typing import Literal
import json
import re

server = MCPServer("AI Kubernetes SRE")



MAX_LIST_ITEMS = 100
# About 2,000 tokens. Larger outputs make each step of a local model slower.
MAX_LOG_CHARS = 6_000
MAX_METRIC_SERIES = 20
MAX_QUERY_MINUTES = 360
MAX_LOG_LINES = 200
MAX_LOG_FILTER_CHARS = 200
# Lines are shortened to this when the grouped output is too large.
MAX_GROUP_LINE_CHARS = 300


def limit_list_output(items: list, limit: int = MAX_LIST_ITEMS) -> dict:
    total = len(items)
    bounded_items = items[:limit]

    return {
        "items": bounded_items,
        "total": total,
        "returned": len(bounded_items),
        "truncated": total > limit,
    }




def limit_log_output(logs: str) -> str:
    """Keep the newest whole lines, because they are closest to the failure."""
    if len(logs) <= MAX_LOG_CHARS:
        return logs

    newest = logs[-MAX_LOG_CHARS:]
    _, _, whole_lines = newest.partition("\n")

    return (
        f"[TRUNCATED: older lines removed, newest {MAX_LOG_CHARS} characters shown]\n"
        + (whole_lines or newest)
    )




def validate_minutes(minutes: int) -> None:
    if not 5 <= minutes <= MAX_QUERY_MINUTES:
        raise ToolError(
            "Invalid minutes: must be an integer between 5 and "
            f"{MAX_QUERY_MINUTES}."
        )




MAX_API_MESSAGE_CHARS = 300

# What the agent can do next, for errors a tool can explain.
DELETED_POD_HINT = (
    "The pod may have been deleted or replaced. Use get_pods for current pod "
    "names, or query_logs without pod_name to search logs of deleted pods."
)
NO_PREVIOUS_HINT = (
    "previous=true needs a container that has restarted, and this one has "
    "no earlier run. Use previous=false for its current logs."
)


def api_message(exc: ApiException) -> str | None:
    """Return the reason Kubernetes gave for a failed request, if any."""
    try:
        message = json.loads(exc.body).get("message")
    except (TypeError, ValueError, AttributeError):
        return None

    if not isinstance(message, str):
        return None

    return message[:MAX_API_MESSAGE_CHARS]


@contextmanager
def kubernetes_errors(target: str, not_found_hint: str = ""):
    """Tell the agent why a Kubernetes request failed, and what to do next."""
    try:
        yield
    except ApiException as exc:
        if exc.status == 404:
            message = f"Not found: {target}. {not_found_hint}".rstrip()
        elif exc.status == 403:
            message = f"Access denied: {target}."
        else:
            message = f"Kubernetes API error (HTTP {exc.status}): {target}."

            # A 400 says what was wrong with the request.
            reason = api_message(exc) if exc.status == 400 else None
            if reason:
                message += f" Kubernetes says: {reason.rstrip('.')}."

                if "previous terminated container" in reason:
                    message += f" {NO_PREVIOUS_HINT}"

        raise ToolError(message) from exc




# Without this, a Deployment's name used as a pod name looks like missing data.
UNKNOWN_POD_HINT = (
    "Nothing was recorded for a pod with exactly this name. Use a full pod "
    "name from get_pods, or leave pod_name out to search every pod."
)


def require_access(namespace: str, *permission: str) -> None:
    """Apply the agent's Kubernetes permissions to Prometheus and Loki.

    They may hold data from every namespace and do not check who asks.
    """
    from agent.tools import may_read

    with kubernetes_errors(f"permissions in namespace '{namespace}'"):
        allowed = may_read(namespace, *permission)

    if not allowed:
        raise ToolError(
            f"Access denied: the agent may not read namespace '{namespace}'."
        )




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
    container: str | None = None,
) -> str:
    """Retrieve logs from a Kubernetes pod. Each line starts with its UTC time.

    Long output keeps only the newest lines. To find specific text in a long
    log, use query_logs with contains. previous=true returns the run before
    the last restart, so use it only when the pod has restarts. Logs of a
    deleted pod are only available through query_logs. container is needed
    only for pods with several containers; describe_pod lists them.
    """

    validate_namespace(namespace)

    validate_resource_name(pod_name, "pod name")

    if container is not None:
        validate_resource_name(container, "container name")

    if (
        isinstance(tail_lines, bool)
        or not isinstance(tail_lines, int)
        or not 1 <= tail_lines <= 1000
    ):
        raise ToolError(
            "Invalid tail_lines: must be an integer between 1 and 1000."
        )

    from agent.tools import get_pod_logs as k8s_get_pod_logs

    with kubernetes_errors(
        f"logs of pod '{pod_name}' in namespace '{namespace}'",
        DELETED_POD_HINT,
    ):
        logs = k8s_get_pod_logs(
            namespace,
            pod_name,
            tail_lines=tail_lines,
            previous=previous,
            container=container,
        )

    return limit_log_output(logs)





@server.tool()
def describe_pod(namespace: str, pod_name: str) -> dict:
    """Describe a Kubernetes pod, including status and container details."""

    validate_namespace(namespace)

    validate_resource_name(pod_name, "pod name")

    from agent.tools import describe_pod as k8s_describe_pod

    with kubernetes_errors(
        f"pod '{pod_name}' in namespace '{namespace}'",
        DELETED_POD_HINT,
    ):
        result = k8s_describe_pod(namespace, pod_name)

    if isinstance(result, dict) and isinstance(result.get("events"), list):
        result["events"] = limit_list_output(
            result["events"],
            limit=50,
        )

    return result




@server.tool()
def get_events(namespace: str) -> dict:
    """Summarize Kubernetes events in a namespace, warnings first.

    Routine events are grouped by reason: count is how many occurred, and
    object and message show only the latest one.
    """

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
def get_deployment_history(namespace: str, deployment_name: str) -> dict:
    """Show what changed in a Deployment, newest revision first.

    Use this to check whether a change caused an incident, and whether a
    recovery came from another change. Kubernetes restarts containers, but it
    never changes a Deployment's settings: a new revision means that a person
    or a deployment tool changed it.

    last_change says when, and with which program, the Deployment was last
    changed. changes_from_previous lists each changed setting with its value
    before and after. An empty list means the pods were only restarted, and
    null means that no older revision is stored to compare with.
    same_as_earlier_revision means the settings were returned to that earlier
    revision. Changes inside ConfigMaps and Secrets are not shown.
    """

    validate_namespace(namespace)

    validate_resource_name(deployment_name, "deployment name")

    from agent.tools import get_deployment_history as k8s_get_deployment_history

    with kubernetes_errors(
        f"history of deployment '{deployment_name}' in namespace '{namespace}'"
    ):
        return k8s_get_deployment_history(namespace, deployment_name)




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
        "request_rate",
        "error_percent",
        "latency_p95",
    ],
    pod_name: str | None = None,
    minutes: StrictInt = 30,
) -> dict:
    """Query recent Prometheus metrics for the containers in a namespace.

    Use this to see how a value changed over time, such as when restarts
    began or whether memory approached its limit. request_rate, error_percent
    and latency_p95 show whether an application is failing or slow, even when
    its pod is healthy. Optionally filter by pod.
    minutes is how far back to look (5 to 360). An empty series list means
    no data was recorded; it does not mean the value was zero.

    first_at and last_at show when data exists, so a pod whose last_at is in
    the past has probably been replaced. first_at is when the data begins,
    such as when the pod or monitoring started, not when a problem began: if
    a series' first value is already high, the problem began earlier.
    data_from is the earliest data in the result; if covers_requested_range
    is false, nothing is known before data_from. Set pod_name to also get the
    individual [time, value] points.
    """

    validate_namespace(namespace)

    if pod_name is not None:
        validate_resource_name(pod_name, "pod name")

    validate_minutes(minutes)

    require_access(namespace, "list", "pods")

    from agent import metrics
    from agent.query_api import QueryError

    try:
        result = metrics.query_metrics(
            namespace,
            metric,
            pod_name=pod_name,
            minutes=minutes,
        )
    except QueryError as exc:
        raise ToolError(str(exc)) from exc

    if pod_name is not None and not result["series"]:
        result["hint"] = UNKNOWN_POD_HINT

    result["series"] = limit_list_output(
        result["series"],
        limit=MAX_METRIC_SERIES,
    )

    return result




@server.tool()
def query_logs(
    namespace: str,
    pod_name: str | None = None,
    contains: str | None = None,
    minutes: StrictInt = 30,
    limit: StrictInt = 100,
) -> dict:
    """Search recent log history from Loki across all pods in a namespace.

    Unlike get_pod_logs, this covers every earlier restart and pods that have
    been deleted. To investigate a past failure or a replaced pod, leave
    pod_name out so that every pod is searched.

    contains filters by literal text, ignoring case. Separate alternatives
    with |, such as "failed|error|refused|timeout". It is not a regex.
    minutes is how far back to look (5 to 360).

    Lines that repeat, differing only in numbers, are grouped into one entry
    with a count and the first and last time seen, so rare lines are not
    hidden. limit is the number of groups (1 to 200). Groups are ordered by
    when they first appeared. oldest_line_at shows how far back the logs
    actually go. No groups means nothing matched, not that a pod is healthy.
    """

    validate_namespace(namespace)

    if pod_name is not None:
        validate_resource_name(pod_name, "pod name")

    from agent import logs

    if contains is not None and (
        not 1 <= len(contains) <= MAX_LOG_FILTER_CHARS
        or not contains.isprintable()
        or not logs.split_terms(contains)
    ):
        raise ToolError(
            "Invalid contains: must be 1 to "
            f"{MAX_LOG_FILTER_CHARS} printable characters."
        )

    validate_minutes(minutes)

    if not 1 <= limit <= MAX_LOG_LINES:
        raise ToolError(
            f"Invalid limit: must be an integer between 1 and {MAX_LOG_LINES}."
        )

    require_access(namespace, "get", "pods", "log")

    from agent.query_api import QueryError

    try:
        result = logs.query_logs(
            namespace,
            pod_name=pod_name,
            contains=contains,
            minutes=minutes,
            limit=limit,
        )
    except QueryError as exc:
        raise ToolError(str(exc)) from exc

    groups = result["groups"]

    if pod_name is not None and contains is None and not groups:
        result["hint"] = UNKNOWN_POD_HINT

    def output_size() -> int:
        return sum(len(json.dumps(group)) for group in groups)

    # If the output is too large, shorten the lines first, then drop the
    # groups that were last seen longest ago.
    if output_size() > MAX_LOG_CHARS:
        for group in groups:
            group["line"] = logs.shorten(group["line"], MAX_GROUP_LINE_CHARS)

    while groups and output_size() > MAX_LOG_CHARS:
        groups.remove(min(groups, key=lambda group: group["last"]))
        result["truncated"] = True

    result["returned"] = len(groups)

    return result




if __name__ == "__main__":
    server.run(transport="stdio")
