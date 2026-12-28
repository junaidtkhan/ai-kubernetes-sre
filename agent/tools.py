import re
from functools import lru_cache

from kubernetes import client

from .history import get_revisions, summarize_history
from .kubernetes_client import KubernetesClient
from .redact import redact, redact_setting


k8s = KubernetesClient()


@lru_cache
def may_read(namespace: str, verb: str, resource: str, subresource: str = "") -> bool:
    """Ask Kubernetes whether the agent's account has a permission."""
    review = client.AuthorizationV1Api(k8s.api).create_self_subject_access_review({
        "spec": {
            "resourceAttributes": {
                "namespace": namespace,
                "verb": verb,
                "resource": resource,
                "subresource": subresource,
            }
        }
    })

    return review.status.allowed


def get_deployment_name(pod) -> str | None:
    """Return the Deployment that manages a pod, if there is one.

    A Deployment names its ReplicaSets "<deployment>-<pod-template-hash>", so
    the name can be read from the pod without access to ReplicaSets.
    """
    template_hash = (pod.metadata.labels or {}).get("pod-template-hash")

    if not template_hash:
        return None

    for owner in pod.metadata.owner_references or []:
        if owner.kind == "ReplicaSet" and owner.name.endswith(f"-{template_hash}"):
            return owner.name.removesuffix(f"-{template_hash}")

    return None


def get_pods(namespace: str) -> list[dict]:
    pods = k8s.core.list_namespaced_pod(namespace=namespace)

    results = []

    for pod in pods.items:
        restart_count = sum(
            container.restart_count or 0
            for container in (pod.status.container_statuses or [])
        )

        ready = all(
            container.ready
            for container in (pod.status.container_statuses or [])
        )

        results.append(
            {
                "name": pod.metadata.name,
                "namespace": pod.metadata.namespace,
                "deployment": get_deployment_name(pod),
                "phase": pod.status.phase,
                "ready": ready,
                "restarts": restart_count,
                "node": pod.spec.node_name,
            }
        )

    return results

# Kubernetes prefixes each line with a time in nanoseconds, such as
# "2026-12-21T10:32:12.123456789Z". Seconds are enough and save space.
LOG_TIMESTAMP = re.compile(
    r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z ",
    re.M,
)


def get_pod_logs(
    namespace: str,
    pod_name: str,
    tail_lines: int = 200,
    previous: bool = False,
    container: str | None = None,
) -> str:
    """Return a container's recent logs, each line starting with its time.

    The times show whether lines are from an earlier incident or from now.
    """
    logs = k8s.core.read_namespaced_pod_log(
        name=pod_name,
        namespace=namespace,
        tail_lines=tail_lines,
        previous=previous,
        timestamps=True,
        # The API rejects an empty container name, so leave it out if not given.
        **({"container": container} if container else {}),
    )

    if isinstance(logs, bytes):
        logs = logs.decode("utf-8")

    elif isinstance(logs, str) and logs.startswith("b'") and logs.endswith("'"):
        logs = logs[2:-1].encode("utf-8").decode("unicode_escape")

    return redact(LOG_TIMESTAMP.sub(r"\1Z ", logs))

def describe_termination(terminated) -> dict | None:
    if terminated is None:
        return None

    return {
        "reason": terminated.reason,
        "exit_code": terminated.exit_code,
        "finished_at": format_event_time(terminated.finished_at),
    }


def describe_pod(namespace: str, pod_name: str) -> dict:
    pod = k8s.core.read_namespaced_pod(
        name=pod_name,
        namespace=namespace,
    )

    containers = []

    for container in pod.status.container_statuses or []:
        state = container.state

        current_state = {
            "running": state.running is not None,
            "waiting": state.waiting is not None,
            "terminated": state.terminated is not None,
        }

        last_state = container.last_state

        containers.append(
            {
                "name": container.name,
                "ready": container.ready,
                "restart_count": container.restart_count,
                "state": current_state,
                # Such as CrashLoopBackOff or ImagePullBackOff.
                "waiting_reason": state.waiting.reason if state.waiting else None,
                "terminated": describe_termination(state.terminated),
                # How the run before the last restart ended, such as OOMKilled.
                "last_terminated": describe_termination(
                    last_state.terminated if last_state else None
                ),
            }
        )

    events = k8s.core.list_namespaced_event(
        namespace=namespace,
        field_selector=f"involvedObject.name={pod_name}",
    )

    event_results = [
        {
            "type": event.type,
            "reason": event.reason,
            "message": event.message,
        }
        for event in events.items
    ]

    return {
        "name": pod.metadata.name,
        "namespace": pod.metadata.namespace,
        "status": pod.status.phase,
        "pod_ip": pod.status.pod_ip,
        "node": pod.spec.node_name,
        "containers": containers,
        "events": event_results,
    }

def format_event_time(value) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def summarize_events(events: list) -> list[dict]:
    """Group events, with warnings first and then the most recent.

    Warnings are grouped only when the object and message are the same. Routine
    events are grouped by reason, and show the latest object and message.
    """
    groups = {}

    for event in events:
        target = event.involved_object
        first = event.first_timestamp or event.event_time
        last = event.last_timestamp or event.event_time or first
        key = (event.type, event.reason, target.kind)

        if event.type != "Normal":
            key += (target.name, event.message)

        groups.setdefault(key, []).append((event, first, last))

    results = []

    for group in groups.values():
        first_times = [first for _, first, _ in group if first]
        last_times = [last for _, _, last in group if last]
        latest = max(group, key=lambda item: format_event_time(item[2]) or "")[0]

        results.append(
            {
                "type": latest.type,
                "reason": latest.reason,
                "count": sum(event.count or 1 for event, _, _ in group),
                "first_seen": format_event_time(min(first_times, default=None)),
                "last_seen": format_event_time(max(last_times, default=None)),
                "object": f"{latest.involved_object.kind}/{latest.involved_object.name}",
                "message": latest.message,
            }
        )

    results.sort(key=lambda item: item["last_seen"] or "", reverse=True)
    results.sort(key=lambda item: item["type"] == "Normal")

    return results


def get_events(namespace: str) -> list[dict]:
    events = k8s.core.list_namespaced_event(
        namespace=namespace,
    )

    return summarize_events(events.items)

def describe_variable(variable) -> dict:
    """Return a variable with its value redacted, or where the value is from."""
    result = {
        "name": variable.name,
        "value": redact_setting(variable.name, variable.value),
    }
    source = variable.value_from

    # Without this, a value taken from a Secret would look like it is not set.
    if source and source.secret_key_ref:
        result["value_from"] = (
            f"Secret {source.secret_key_ref.name}, key {source.secret_key_ref.key}"
        )
    elif source and source.config_map_key_ref:
        result["value_from"] = (
            f"ConfigMap {source.config_map_key_ref.name}, "
            f"key {source.config_map_key_ref.key}"
        )
    elif source:
        result["value_from"] = "pod field"

    return result


def describe_env_source(source) -> str:
    if source.secret_ref:
        return f"all keys of Secret {source.secret_ref.name}"

    return f"all keys of ConfigMap {source.config_map_ref.name}"


def get_deployment(namespace: str, deployment_name: str) -> dict:
    deployment = k8s.apps.read_namespaced_deployment(
        name=deployment_name,
        namespace=namespace,
    )

    containers = []

    for container in deployment.spec.template.spec.containers:
        containers.append(
            {
                "name": container.name,
                "image": container.image,
                "ports": [
                    port.container_port
                    for port in (container.ports or [])
                ],
                "env": [describe_variable(variable) for variable in container.env or []],
                "env_from": [describe_env_source(source) for source in container.env_from or []],
            }
        )

    return {
        "name": deployment.metadata.name,
        "namespace": deployment.metadata.namespace,
        "replicas": deployment.spec.replicas,
        "ready_replicas": deployment.status.ready_replicas or 0,
        "available_replicas": deployment.status.available_replicas or 0,
        "containers": containers,
    }

def get_deployment_history(namespace: str, deployment_name: str) -> dict:
    deployment = k8s.apps.read_namespaced_deployment(
        name=deployment_name,
        namespace=namespace,
    )

    return summarize_history(deployment, get_revisions(k8s.apps, deployment))


def get_services(namespace: str) -> list[dict]:
    services = k8s.core.list_namespaced_service(
        namespace=namespace,
    )

    return [
        {
            "name": service.metadata.name,
            "namespace": service.metadata.namespace,
            "type": service.spec.type,
            "cluster_ip": service.spec.cluster_ip,
            "ports": [
                {
                    "port": port.port,
                    "target_port": port.target_port,
                    "protocol": port.protocol,
                }
                for port in (service.spec.ports or [])
            ],
            "selector": service.spec.selector or {},
        }
        for service in services.items
    ]

def get_endpoints(namespace: str) -> list[dict]:
    endpoints = k8s.core.list_namespaced_endpoints(
        namespace=namespace,
    )

    results = []

    for endpoint in endpoints.items:
        addresses = []

        for subset in endpoint.subsets or []:
            for address in subset.addresses or []:
                addresses.append(
                    {
                        "ip": address.ip,
                        "pod": (
                            address.target_ref.name
                            if address.target_ref
                            else None
                        ),
                    }
                )

        ports = []

        for subset in endpoint.subsets or []:
            for port in subset.ports or []:
                ports.append(
                    {
                        "port": port.port,
                        "protocol": port.protocol,
                    }
                )

        results.append(
            {
                "name": endpoint.metadata.name,
                "namespace": endpoint.metadata.namespace,
                "addresses": addresses,
                "ports": ports,
            }
        )

    return results