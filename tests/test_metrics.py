import json

import pytest
import requests
from mcp import Client

from agent import metrics
from agent.mcp_server import MAX_METRIC_SERIES, server


def make_series(pod, values):
    return {
        "metric": {"namespace": "demo", "pod": pod, "container": "app"},
        "values": [[1_800_000_000 + i * 60, v] for i, v in enumerate(values)],
    }


class FakeResponse:
    def __init__(self, body, status_code=200):
        self.body = body
        self.status_code = status_code

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


@pytest.fixture
def prometheus(monkeypatch):
    """Replace the HTTP call and record the requests that were sent."""
    calls = []
    state = {"result": []}

    def fake_get(url, params, timeout):
        calls.append({"url": url, "params": params, "timeout": timeout})
        return FakeResponse(
            {"status": "success", "data": {"result": state["result"]}}
        )

    monkeypatch.setattr(requests, "get", fake_get)
    state["calls"] = calls
    return state


async def call_query_metrics(**arguments):
    async with Client(server) as client:
        return await client.call_tool("query_metrics", arguments)


def test_summarizes_and_orders_series_by_peak(prometheus):
    prometheus["result"] = [
        make_series("quiet", ["1", "1"]),
        make_series("busy", ["2", "9", "4"]),
    ]

    result = metrics.query_metrics("demo", "restarts", pod_name="any")

    assert [item["pod"] for item in result["series"]] == ["busy", "quiet"]

    busy = result["series"][0]
    assert (busy["first"], busy["last"]) == (2, 4)
    assert (busy["min"], busy["max"]) == (2, 9)
    assert busy["points"][1] == [busy["max_at"], 9]
    assert busy["first_at"] == busy["points"][0][0]
    assert busy["last_at"] == busy["points"][-1][0]


def test_namespace_overview_leaves_out_points(prometheus):
    prometheus["result"] = [make_series("busy", ["2", "9", "4"])]

    series = metrics.query_metrics("demo", "restarts")["series"][0]

    assert "points" not in series
    assert series["max"] == 9


def test_ignores_non_finite_values(prometheus):
    prometheus["result"] = [
        make_series("partial", ["NaN", "3", "+Inf"]),
        make_series("empty", ["NaN"]),
    ]

    result = metrics.query_metrics("demo", "memory_limit_percent")

    assert [item["pod"] for item in result["series"]] == ["partial"]
    assert result["series"][0]["max"] == 3


@pytest.mark.parametrize(
    ("data_start", "covers"),
    [(1_800_000_000, True), (1_800_000_000 + 1_500, False)],
)
def test_reports_when_the_data_starts(prometheus, monkeypatch, data_start, covers):
    # 30 minutes requested, ending 1,800 seconds after 1_800_000_000.
    monkeypatch.setattr(metrics.time, "time", lambda: 1_800_001_800)
    series = make_series("late", ["1", "2"])
    series["values"] = [[data_start + i * 60, v] for i, (_, v) in enumerate(series["values"])]
    prometheus["result"] = [series]

    result = metrics.query_metrics("demo", "restarts", minutes=30)

    assert result["requested_from"] == metrics.format_time(1_800_000_000)
    assert result["data_from"] == metrics.format_time(data_start)
    assert result["covers_requested_range"] is covers


@pytest.mark.parametrize("minutes", [5, 30, 60, 360])
def test_the_last_point_is_now(prometheus, monkeypatch, minutes):
    # An incident that started a minute ago must not fall after the last point.
    monkeypatch.setattr(metrics.time, "time", lambda: 1_800_000_000)

    metrics.query_metrics("demo", "error_percent", minutes=minutes)

    [call] = prometheus["calls"]
    start, end, step = (call["params"][key] for key in ("start", "end", "step"))
    assert end == 1_800_000_000
    assert (end - start) % step == 0
    assert start <= end - minutes * 60


def test_no_data_does_not_cover_the_range(prometheus):
    result = metrics.query_metrics("demo", "restarts")

    assert result["data_from"] is None
    assert result["covers_requested_range"] is False


@pytest.mark.parametrize("metric", metrics.METRICS)
def test_every_metric_is_scoped_to_namespace_and_pod(prometheus, metric):
    metrics.query_metrics("demo", metric, pod_name="checkout-1")

    query = prometheus["calls"][0]["params"]["query"]

    assert query.count("{") == query.count('namespace="demo", pod="checkout-1"')
    assert "__" not in query


@pytest.mark.parametrize("minutes", [5, 30, 360])
def test_number_of_points_is_bounded(prometheus, minutes):
    metrics.query_metrics("demo", "cpu_usage", minutes=minutes)

    params = prometheus["calls"][0]["params"]
    points = (params["end"] - params["start"]) // params["step"] + 1

    assert points <= metrics.MAX_POINTS


def test_uses_configured_url_and_timeout(prometheus, monkeypatch):
    monkeypatch.setenv("PROMETHEUS_URL", "http://prometheus.test:9090/")
    monkeypatch.setenv("PROMETHEUS_TIMEOUT_SECONDS", "3")

    metrics.query_metrics("demo", "cpu_usage")

    call = prometheus["calls"][0]
    assert call["url"] == "http://prometheus.test:9090/api/v1/query_range"
    assert call["timeout"] == 3


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        (requests.ConnectionError("refused"), "unreachable"),
        (requests.Timeout("slow"), "did not respond"),
        (requests.TooManyRedirects("loop"), "request to Prometheus failed"),
        (FakeResponse(ValueError("not json")), "invalid response"),
        (FakeResponse({"status": "success"}), "invalid response"),
        (FakeResponse({"status": "error"}, 400), "HTTP 400"),
    ],
)
@pytest.mark.anyio
async def test_prometheus_failures_reach_the_agent(monkeypatch, outcome, message):
    def fake_get(*args, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(requests, "get", fake_get)

    result = await call_query_metrics(namespace="demo", metric="cpu_usage")

    assert result.is_error
    assert message in result.content[0].text


@pytest.mark.parametrize(
    "arguments",
    [
        {"namespace": "INVALID"},
        {"namespace": 'demo"} or vector(1)'},
        {"pod_name": 'x"} or up{job="y'},
        {"pod_name": ""},
        {"metric": "up"},
        {"metric": "sum(container_memory_working_set_bytes)"},
        {"minutes": 4},
        {"minutes": 361},
        {"minutes": "30"},
        {"minutes": True},
    ],
)
@pytest.mark.anyio
async def test_invalid_input_never_reaches_prometheus(prometheus, arguments):
    result = await call_query_metrics(
        **{"namespace": "demo", "metric": "cpu_usage", **arguments}
    )

    assert result.is_error
    assert prometheus["calls"] == []


@pytest.mark.anyio
async def test_truncates_series(prometheus):
    prometheus["result"] = [
        make_series(f"pod-{i}", [str(i)]) for i in range(MAX_METRIC_SERIES + 5)
    ]

    result = await call_query_metrics(namespace="demo", metric="restarts")
    series = json.loads(result.content[0].text)["series"]

    assert series["total"] == MAX_METRIC_SERIES + 5
    assert series["returned"] == MAX_METRIC_SERIES
    assert series["truncated"] is True


@pytest.mark.anyio
async def test_schema_lists_every_supported_metric():
    async with Client(server) as client:
        tools = (await client.list_tools()).tools

    schema = next(t for t in tools if t.name == "query_metrics").input_schema

    assert schema["properties"]["metric"]["enum"] == list(metrics.METRICS)
