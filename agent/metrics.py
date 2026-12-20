import json
import math
import os
import time
from datetime import datetime, timezone

import requests


DEFAULT_PROMETHEUS_URL = "http://localhost:9090"
DEFAULT_TIMEOUT_SECONDS = 10.0

MAX_POINTS = 15
MIN_WINDOW_SECONDS = 120

# The agent picks a metric by name and never supplies PromQL.
# __SELECTOR__ and __WINDOW__ are filled in by build_query().
METRICS = {
    "cpu_usage": {
        "unit": "cores",
        "query": (
            "sum by (namespace, pod, container) (rate("
            'container_cpu_usage_seconds_total{__SELECTOR__, container!=""}'
            "[__WINDOW__]))"
        ),
    },
    "memory_usage": {
        "unit": "bytes",
        "query": (
            "max by (namespace, pod, container) (max_over_time("
            'container_memory_working_set_bytes{__SELECTOR__, container!=""}'
            "[__WINDOW__]))"
        ),
    },
    "memory_limit_percent": {
        "unit": "percent of memory limit",
        "query": (
            "100 * max by (namespace, pod, container) (max_over_time("
            'container_memory_working_set_bytes{__SELECTOR__, container!=""}'
            "[__WINDOW__])) / max by (namespace, pod, container) ("
            'kube_pod_container_resource_limits{__SELECTOR__, resource="memory"})'
        ),
    },
    "restarts": {
        "unit": "total container restarts",
        "query": (
            "max by (namespace, pod, container) ("
            "kube_pod_container_status_restarts_total{__SELECTOR__})"
        ),
    },
}


class MetricsError(RuntimeError):
    """Prometheus could not answer a metrics query."""


def build_query(
    metric: str,
    namespace: str,
    pod_name: str | None,
    window_seconds: int,
) -> str:
    selector = f"namespace={json.dumps(namespace)}"

    if pod_name is not None:
        selector += f", pod={json.dumps(pod_name)}"

    return (
        METRICS[metric]["query"]
        .replace("__SELECTOR__", selector)
        .replace("__WINDOW__", f"{window_seconds}s")
    )


def query_range(query: str, start: float, end: float, step: int) -> list[dict]:
    url = os.getenv("PROMETHEUS_URL", DEFAULT_PROMETHEUS_URL).rstrip("/")

    try:
        timeout = float(
            os.getenv("PROMETHEUS_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)
        )
    except ValueError:
        raise MetricsError(
            "PROMETHEUS_TIMEOUT_SECONDS must be a number."
        ) from None

    try:
        response = requests.get(
            f"{url}/api/v1/query_range",
            params={"query": query, "start": start, "end": end, "step": step},
            timeout=timeout,
        )
        body = response.json()
    except requests.Timeout:
        raise MetricsError(
            f"Prometheus did not respond within {timeout:g} seconds."
        ) from None
    except requests.ConnectionError:
        raise MetricsError(
            "Prometheus is unreachable. Check PROMETHEUS_URL and the port-forward."
        ) from None
    except (requests.RequestException, ValueError):
        raise MetricsError("Prometheus returned an invalid response.") from None

    if not isinstance(body, dict) or body.get("status") != "success":
        raise MetricsError(
            f"Prometheus rejected the query (HTTP {response.status_code})."
        )

    return body["data"]["result"]


def format_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def summarize_series(series: dict) -> dict | None:
    points = [
        (timestamp, float(value))
        for timestamp, value in series["values"]
        if math.isfinite(float(value))
    ]

    if not points:
        return None

    values = [value for _, value in points]
    peak_time, peak = max(points, key=lambda point: point[1])

    return {
        "pod": series["metric"].get("pod"),
        "container": series["metric"].get("container"),
        "first": round(values[0], 4),
        "last": round(values[-1], 4),
        "min": round(min(values), 4),
        "max": round(peak, 4),
        "max_at": format_time(peak_time),
        "points": [
            {"time": format_time(timestamp), "value": round(value, 4)}
            for timestamp, value in points
        ],
    }


def query_metrics(
    namespace: str,
    metric: str,
    pod_name: str | None = None,
    minutes: int = 30,
) -> dict:
    """Return one metric per container over a recent time range.

    Series are ordered by their peak value, highest first.
    """
    if metric not in METRICS:
        raise ValueError(f"Unsupported metric: {metric}")

    end = time.time()
    duration = minutes * 60
    step = math.ceil(duration / (MAX_POINTS - 1))
    # The window covers at least one step, so spikes between points are kept.
    window = max(MIN_WINDOW_SECONDS, step)

    result = query_range(
        build_query(metric, namespace, pod_name, window),
        start=end - duration,
        end=end,
        step=step,
    )

    series = [
        summary
        for summary in map(summarize_series, result)
        if summary is not None
    ]
    series.sort(key=lambda item: item["max"], reverse=True)

    return {
        "metric": metric,
        "unit": METRICS[metric]["unit"],
        "namespace": namespace,
        "minutes": minutes,
        "series": series,
    }
