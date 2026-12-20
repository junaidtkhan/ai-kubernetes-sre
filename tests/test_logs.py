import json

import pytest
import requests
from mcp import Client

from agent import logs
from agent.mcp_server import MAX_LOG_CHARS, server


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


def test_merges_pods_in_time_order(loki):
    loki["result"] = [
        make_stream("new", [(3, "third"), (1, "first")]),
        make_stream("old", [(2, "second")]),
    ]

    result = logs.query_logs("demo")

    assert [(e["pod"], e["line"]) for e in result["lines"]] == [
        ("new", "first"),
        ("old", "second"),
        ("new", "third"),
    ]
    assert result["truncated"] is False


def test_keeps_newest_lines_when_over_limit(loki):
    loki["result"] = [make_stream("app", [(i, f"line {i}") for i in range(4)])]

    result = logs.query_logs("demo", limit=3)

    assert loki["calls"][0]["params"]["limit"] == 4
    assert [e["line"] for e in result["lines"]] == ["line 1", "line 2", "line 3"]
    assert result["truncated"] is True


def test_shortens_long_lines(loki):
    loki["result"] = [make_stream("app", [(0, "x" * 5000)])]

    line = logs.query_logs("demo")["lines"][0]["line"]

    assert line == "x" * logs.MAX_LINE_CHARS + "...[TRUNCATED]"


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ((None, None), '{namespace="demo"}'),
        (("web-1", None), '{namespace="demo", pod="web-1"}'),
        ((None, "failed"), '{namespace="demo"} |~ "(?i)failed"'),
        ((None, "a.b (c)"), r'{namespace="demo"} |~ "(?i)a\\.b \\(c\\)"'),
        ((None, '" | x="'), r'{namespace="demo"} |~ "(?i)\" \\| x=\""'),
    ],
)
def test_build_query_treats_input_as_literal_text(arguments, expected):
    assert logs.build_query("demo", *arguments) == expected


@pytest.mark.anyio
async def test_total_output_is_bounded(loki):
    loki["result"] = [
        make_stream("app", [(i, f"{i:03}" + "x" * 900) for i in range(100)])
    ]

    result = await call_query_logs()
    response = json.loads(result.content[0].text)

    assert sum(len(json.dumps(e)) for e in response["lines"]) <= MAX_LOG_CHARS
    assert response["lines"][-1]["line"].startswith("099")
    assert response["returned"] == len(response["lines"])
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
