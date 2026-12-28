import json
from types import SimpleNamespace

import pytest

from agent import agent
from agent.report import SECTIONS


def full_report(summary: str) -> str:
    return "\n".join(f"## {name}\n{summary}" for name in SECTIONS)


REPORT = full_report("Checkout pod investigation complete.")


class FakeMCP:
    def __init__(self):
        self.called_tools = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def list_tools(self):
        tool = SimpleNamespace(
            name="get_pods",
            description="List pods",
            input_schema={
                "type": "object",
                "properties": {
                    "namespace": {"type": "string"}
                },
            },
        )
        return SimpleNamespace(tools=[tool])

    async def call_tool(self, name, arguments):
        self.called_tools.append((name, arguments))

        return SimpleNamespace(
            is_error=False,
            structured_content={
                "result": [{"name": "checkout-service"}]
            },
            content=[],
        )


class FakeOpenAI:
    def __init__(self):
        self.responses = [
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="call_123",
                                    function=SimpleNamespace(
                                        name="get_pods",
                                        arguments='{"namespace": "demo"}',
                                    ),
                                )
                            ],
                            model_dump=lambda exclude_none=True: {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [],
                            },
                        )
                    )
                ]
            ),
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=REPORT,
                            tool_calls=None,
                        )
                    )
                ]
            ),
        ]

        self.requests = []

    def chat_completions_create(self, **kwargs):
        # Copy the messages, because the agent keeps adding to the same list.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


class FakeChat:
    def __init__(self, openai_client):
        self.completions = SimpleNamespace(
            create=openai_client.chat_completions_create
        )


def test_llm_client_defaults_to_local_ollama(monkeypatch):
    monkeypatch.setattr(agent, "client", None)
    for name in ("LLM_BASE_URL", "LLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    # Keys for hosted providers must not be sent to the local server.
    monkeypatch.setenv("OPENAI_API_KEY", "hosted-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "hosted-key")

    llm = agent.get_openai_client()

    assert str(llm.base_url) == "http://localhost:11434/v1/"
    assert llm.api_key == "ollama"


def test_llm_client_uses_configured_server(monkeypatch):
    monkeypatch.setattr(agent, "client", None)
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    llm = agent.get_openai_client()

    assert str(llm.base_url) == "http://llm.test/v1/"
    assert llm.api_key == "test-key"


@pytest.mark.anyio
async def test_agent_discovers_and_executes_mcp_tool(monkeypatch):
    fake_mcp = FakeMCP()
    fake_openai = FakeOpenAI()
    fake_openai.chat = FakeChat(fake_openai)

    monkeypatch.setattr(
        agent,
        "Client",
        lambda params: fake_mcp,
    )
    monkeypatch.setattr(
        agent,
        "get_openai_client",
        lambda: fake_openai,
    )

    result = await agent.ask_ai("Investigate checkout-service.")

    assert result == REPORT

    assert fake_mcp.called_tools == [
        ("get_pods", {"namespace": "demo"})
    ]

    assert len(fake_openai.requests) == 2

    second_request_messages = fake_openai.requests[1]["messages"]

    tool_messages = [
        message
        for message in second_request_messages
        if message["role"] == "tool"
    ]

    assert len(tool_messages) == 1
    assert tool_messages[0]["tool_call_id"] == "call_123"

    tool_result = json.loads(tool_messages[0]["content"])

    assert tool_result == {
        "result": [{"name": "checkout-service"}]
    }



@pytest.mark.anyio
async def test_agent_rejects_tool_not_discovered_from_mcp(monkeypatch):
    fake_mcp = FakeMCP()
    fake_openai = FakeOpenAI()
    fake_openai.chat = FakeChat(fake_openai)

    fake_openai.responses = [
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=None,
                        tool_calls=[
                            SimpleNamespace(
                                id="call_unauthorized",
                                function=SimpleNamespace(
                                    name="delete_pod",
                                    arguments='{"namespace": "demo"}',
                                ),
                            )
                        ],
                        model_dump=lambda exclude_none=True: {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [],
                        },
                    )
                )
            ]
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=full_report("The requested tool was not authorized."),
                        tool_calls=None,
                    )
                )
            ]
        ),
    ]

    monkeypatch.setattr(
        agent,
        "Client",
        lambda params: fake_mcp,
    )
    monkeypatch.setattr(
        agent,
        "get_openai_client",
        lambda: fake_openai,
    )

    result = await agent.ask_ai("Delete the checkout pod.")

    assert result == full_report("The requested tool was not authorized.")

    # No MCP tool was executed.
    assert fake_mcp.called_tools == []

    # The agent returned an error to the model.
    tool_messages = [
        message
        for message in fake_openai.requests[1]["messages"]
        if message["role"] == "tool"
    ]

    assert len(tool_messages) == 1

    error = json.loads(tool_messages[0]["content"])

    assert error["error"] is True
    assert "Tool not allowed: delete_pod" in error["details"]




@pytest.mark.anyio
async def test_agent_stops_after_max_iterations(monkeypatch):
    fake_mcp = FakeMCP()
    fake_openai = FakeOpenAI()
    fake_openai.chat = FakeChat(fake_openai)

    repeated_response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="call_repeat",
                            function=SimpleNamespace(
                                name="get_pods",
                                arguments='{"namespace": "demo"}',
                            ),
                        )
                    ],
                    model_dump=lambda exclude_none=True: {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [],
                    },
                )
            )
        ]
    )

    fake_openai.responses = [
        repeated_response
        for _ in range(agent.max_iterations)
    ]

    monkeypatch.setattr(
        agent,
        "Client",
        lambda params: fake_mcp,
    )
    monkeypatch.setattr(
        agent,
        "get_openai_client",
        lambda: fake_openai,
    )

    with pytest.raises(
        RuntimeError,
        match="exceeded the maximum",
    ):
        await agent.ask_ai("Investigate repeatedly.")

    assert len(fake_openai.requests) == agent.max_iterations
    assert len(fake_mcp.called_tools) == agent.max_iterations


@pytest.mark.anyio
async def test_agent_reports_on_last_iteration(monkeypatch):
    fake_mcp = FakeMCP()
    fake_openai = FakeOpenAI()
    fake_openai.chat = FakeChat(fake_openai)

    tool_call, report = fake_openai.responses
    fake_openai.responses = [tool_call] * (agent.max_iterations - 1) + [report]

    monkeypatch.setattr(agent, "Client", lambda params: fake_mcp)
    monkeypatch.setattr(agent, "get_openai_client", lambda: fake_openai)

    result = await agent.ask_ai("Investigate at length.")

    assert result == REPORT

    *earlier, last = fake_openai.requests
    assert all("tools" in request for request in earlier)
    assert "tools" not in last
    assert last["messages"][-1]["content"] == agent.FINAL_REPORT_PROMPT


def text_response(content):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))]
    )


@pytest.mark.anyio
async def test_agent_asks_once_for_missing_sections(monkeypatch):
    fake_mcp = FakeMCP()
    fake_openai = FakeOpenAI()
    fake_openai.chat = FakeChat(fake_openai)
    fake_openai.responses = [text_response("All pods are healthy."), text_response(REPORT)]

    monkeypatch.setattr(agent, "Client", lambda params: fake_mcp)
    monkeypatch.setattr(agent, "get_openai_client", lambda: fake_openai)

    record = {}
    result = await agent.investigate("Is checkout healthy?", record)

    assert result == REPORT
    assert record["draft_report"] == "All pods are healthy."
    assert len(fake_openai.requests) == 2
    assert len(record["requests"]) == 2

    rewrite_request = fake_openai.requests[1]
    assert "tools" not in rewrite_request
    assert rewrite_request["messages"][-2] == {
        "role": "assistant",
        "content": "All pods are healthy.",
    }
    assert "missing required sections: Incident, Status" in (
        rewrite_request["messages"][-1]["content"]
    )


@pytest.mark.anyio
async def test_agent_keeps_the_draft_if_the_rewrite_is_worse(monkeypatch):
    fake_mcp = FakeMCP()
    fake_openai = FakeOpenAI()
    fake_openai.chat = FakeChat(fake_openai)
    draft = "## Incident\nNone.\n## Status\nHealthy."
    fake_openai.responses = [text_response(draft), text_response("Sorry.")]

    monkeypatch.setattr(agent, "Client", lambda params: fake_mcp)
    monkeypatch.setattr(agent, "get_openai_client", lambda: fake_openai)

    assert await agent.ask_ai("Is checkout healthy?") == draft
    assert len(fake_openai.requests) == 2


def test_final_report_prompt_lists_the_sections():
    for name in SECTIONS:
        assert name in agent.FINAL_REPORT_PROMPT


@pytest.mark.anyio
async def test_agent_must_read_logs_before_it_reports(monkeypatch):
    fake_mcp = FakeMCP()
    fake_openai = FakeOpenAI()
    fake_openai.chat = FakeChat(fake_openai)
    fake_openai.responses = [text_response(REPORT), text_response(REPORT)]
    list_tools = fake_mcp.list_tools

    async def list_tools_with_logs():
        result = await list_tools()
        result.tools.append(SimpleNamespace(
            name="query_logs", description="Search logs", input_schema={}
        ))
        return result

    fake_mcp.list_tools = list_tools_with_logs
    monkeypatch.setattr(agent, "Client", lambda params: fake_mcp)
    monkeypatch.setattr(agent, "get_openai_client", lambda: fake_openai)

    # The model is asked once, and may then still decide to report.
    assert await agent.ask_ai("Is checkout healthy?") == REPORT
    assert len(fake_openai.requests) == 2
    assert fake_openai.requests[1]["messages"][-1]["content"] == agent.CHECK_LOGS_PROMPT
    assert "tools" in fake_openai.requests[1]
