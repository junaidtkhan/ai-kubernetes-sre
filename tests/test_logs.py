import json

import pytest
import requests
from mcp import Client

from agent import logs
from agent.mcp_server import MAX_GROUP_LINE_CHARS, MAX_LOG_CHARS, server


def make_stream(pod, entries):
    return {
        "stream": {"namespace": "demo", "pod": pod, "container": "app"},
        "values": [
            [str(1_800_000_000_000_000_000 + second * 1_000_000_000), line]
            for second, line in entries
        ],
    }


class FakeResponse:
    status_code = 200

    def __init__(self, result):
        self.result = result

    def json(self):
        return {"status": "success", "data": {"result": self.result}}


@pytest.fixture
def loki(monkeypatch):
    """Replace the HTTP call and record the requests that were sent."""
    state = {"result": [], "calls": []}

    def fake_get(url, params, timeout):
        state["calls"].append({"url": url, "params": params, "timeout": timeout})
        return FakeResponse(state["result"])

    monkeypatch.setattr(requests, "get", fake_get)
    return state


async def call_query_logs(**arguments):
    async with Client(server) as client:
        return await client.call_tool(
            "query_logs", {"namespace": "demo", **arguments}
        )


def test_groups_are_ordered_by_first_appearance(loki):
    loki["result"] = [
        make_stream("new", [(3, "third"), (1, "first")]),
        make_stream("old", [(2, "second")]),
    ]

    result = logs.query_logs("demo")

    assert [(g["pod"], g["line"], g["count"]) for g in result["groups"]] == [
        ("new", "first", 1),
        ("old", "second", 1),
        ("new", "third", 1),
    ]
    assert result["scanned_lines"] == 3
    assert result["oldest_line_at"] == result["groups"][0]["first"]
    assert result["truncated"] is False
    assert result["scan_limit_reached"] is False


def test_repeated_lines_do_not_hide_a_rare_line(loki):
    # Seen in the evaluation: traffic errors pushed the crash line out.
    noise = [(i, f"Checkout request failed: refused {i}") for i in range(10, 400)]
    loki["result"] = [
        make_stream("traffic", noise),
        make_stream("crashed", [(1, "Database connection failed: wrong-host")]),
    ]

    groups = logs.query_logs("demo", limit=5)["groups"]

    assert [(g["pod"], g["count"]) for g in groups] == [("crashed", 1), ("traffic", 390)]
    assert groups[1]["line"] == "Checkout request failed: refused 399"
    assert groups[1]["first"] < groups[1]["last"]


def test_lines_differing_only_in_numbers_are_grouped_per_container(loki):
    loki["result"] = [
        make_stream("a", [(1, "attempt 1/3 failed"), (2, "attempt 2/3 failed")]),
        make_stream("b", [(3, "attempt 1/3 failed")]),
    ]

    groups = logs.query_logs("demo")["groups"]

    assert [(g["pod"], g["count"]) for g in groups] == [("a", 2), ("b", 1)]


def test_keeps_most_recently_seen_groups_when_over_limit(loki):
    loki["result"] = [make_stream("app", [(i, f"line {'x' * i}") for i in range(4)])]

    result = logs.query_logs("demo", limit=3)

    assert loki["calls"][0]["params"]["limit"] == logs.SCAN_LINES
    assert [g["line"] for g in result["groups"]] == ["line x", "line xx", "line xxx"]
    assert result["truncated"] is True


def test_reports_when_the_scan_limit_is_reached(loki, monkeypatch):
    monkeypatch.setattr(logs, "SCAN_LINES", 2)
    loki["result"] = [make_stream("app", [(1, "a"), (2, "b")])]

    assert logs.query_logs("demo")["scan_limit_reached"] is True


def test_shortens_long_lines(loki):
    loki["result"] = [make_stream("app", [(0, "x" * 5000)])]

    line = logs.query_logs("demo")["groups"][0]["line"]

    assert line == "x" * logs.MAX_LINE_CHARS + "...[TRUNCATED]"


def test_split_terms_ignores_empty_alternatives():
    assert logs.split_terms(" failed | | Error") == ["failed", "Error"]
    assert logs.split_terms(" | ") == []


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ((None, None), '{namespace="demo"}'),
        (("web-1", None), '{namespace="demo", pod="web-1"}'),
        ((None, "failed"), '{namespace="demo"} |~ "(?i)(failed)"'),
        ((None, "failed|refused"), '{namespace="demo"} |~ "(?i)(failed|refused)"'),
        ((None, "a.b (c)"), r'{namespace="demo"} |~ "(?i)(a\\.b \\(c\\))"'),
        ((None, '"} x="'), r'{namespace="demo"} |~ "(?i)(\"\\} x=\")"'),
    ],
)
def test_build_query_treats_input_as_literal_text(arguments, expected):
    assert logs.build_query("demo", *arguments) == expected


@pytest.mark.anyio
async def test_total_output_is_bounded(loki):
    loki["result"] = [
        make_stream("app", [(i, f"line {'y' * i} " + "x" * 900) for i in range(60)])
    ]

    result = await call_query_logs()
    response = json.loads(result.content[0].text)

    groups = response["groups"]
    assert sum(len(json.dumps(g)) for g in groups) <= MAX_LOG_CHARS
    assert all(len(g["line"]) <= MAX_GROUP_LINE_CHARS + 20 for g in groups)
    # The groups seen most recently are kept.
    assert groups[-1]["line"].startswith("line " + "y" * 59)
    assert response["returned"] == len(groups)
    assert response["truncated"] is True


@pytest.mark.parametrize(
    "arguments",
    [
        {"namespace": "INVALID"},
        {"namespace": 'demo"} or {namespace="x'},
        {"pod_name": 'x"}'},
        {"contains": ""},
        {"contains": "x" * 201},
        {"contains": "a\nb"},
        {"contains": " | "},
        {"minutes": 4},
        {"minutes": 361},
        {"minutes": True},
        {"limit": 0},
        {"limit": 201},
        {"limit": "10"},
    ],
)
@pytest.mark.anyio
async def test_invalid_input_never_reaches_loki(loki, arguments):
    result = await call_query_logs(**arguments)

    assert result.is_error
    assert loki["calls"] == []


@pytest.mark.anyio
async def test_loki_failure_reaches_the_agent(monkeypatch):
    def fake_get(*args, **kwargs):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(requests, "get", fake_get)

    result = await call_query_logs()

    assert result.is_error
    assert "Loki is unreachable" in result.content[0].text
