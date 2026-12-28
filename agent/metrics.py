import json
import math
import time
from datetime import datetime, timezone

from agent.query_api import get_query_result


DEFAULT_PROMETHEUS_URL = "http://localhost:9090"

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
    "request_rate": {
        "unit": "requests per second",
        "query": (
            "sum by (namespace, pod, container) (rate("
            "http_requests_total{__SELECTOR__}[__WINDOW__]))"
        ),
    },
    "error_percent": {
        "unit": "percent of requests with a 5xx response",
        # The "or" reports 0 when there were requests but no errors.
        "query": (
            "100 * (sum by (namespace, pod, container) (rate("
            'http_requests_total{__SELECTOR__, status=~"5.."}[__WINDOW__]))'
            " or 0 * sum by (namespace, pod, container) (rate("
            "http_requests_total{__SELECTOR__}[__WINDOW__])))"
            " / sum by (namespace, pod, container) (rate("
            "http_requests_total{__SELECTOR__}[__WINDOW__]))"
        ),
    },
    "latency_p95": {
        "unit": "seconds (95th percentile)",
        "query": (
            "histogram_quantile(0.95, sum by (namespace, pod, container, le) (rate("
            "http_request_duration_seconds_bucket{__SELECTOR__}[__WINDOW__])))"
        ),
    },
}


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
        "first_at": format_time(points[0][0]),
        "last_at": format_time(points[-1][0]),
        "points": [
            [format_time(timestamp), round(value, 4)]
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

    Series are ordered by their peak value, highest first. Individual points
    are included only for a single pod, to keep namespace overviews small.
    """
    if metric not in METRICS:
        raise ValueError(f"Unsupported metric: {metric}")

    end = time.time()
    duration = minutes * 60
    step = math.ceil(duration / (MAX_POINTS - 1))
    # The window covers at least one step, so spikes between points are kept.
    window = max(MIN_WINDOW_SECONDS, step)

    result = get_query_result(
        "Prometheus",
        DEFAULT_PROMETHEUS_URL,
        "/api/v1/query_range",
        {
            "query": build_query(metric, namespace, pod_name, window),
            # Count back from the end. Prometheus steps forward from the start,
            # so otherwise the newest data could fall after the last point.
            "start": end - step * (MAX_POINTS - 1),
            "end": end,
            "step": step,
        },
    )

    series = [
        summary
        for summary in map(summarize_series, result)
        if summary is not None
    ]
    series.sort(key=lambda item: item["max"], reverse=True)

    if pod_name is None:
        for item in series:
            del item["points"]

    # The data may start well after the requested start, for example when a
    # pod or Prometheus itself started recently. Say so, so that the start
    # of the data is not mistaken for the start of a problem.
    requested_from = format_time(end - duration)
    data_from = min((item["first_at"] for item in series), default=None)

    return {
        "metric": metric,
        "unit": METRICS[metric]["unit"],
        "namespace": namespace,
        "minutes": minutes,
        "requested_from": requested_from,
        "data_from": data_from,
        # Times are ISO 8601 in UTC, so they compare correctly as text.
        "covers_requested_range": (
            data_from is not None
            and data_from <= format_time(end - duration + step)
        ),
        "series": series,
    }
