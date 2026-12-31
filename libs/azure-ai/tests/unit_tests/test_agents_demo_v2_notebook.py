"""Offline regression tests for the v2 router notebook."""

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import HumanMessage
from openai import OpenAI

from langchain_azure_ai.agents import ResponsesAgentNode

pytestmark = pytest.mark.usefixtures("socket_disabled")


def _router_graph() -> tuple[Any, MagicMock]:
    client = MagicMock()
    agent = client.agents.get_version.return_value
    agent.name = "my-echo-agent"
    agent.version = "1"
    agent.definition = {"model": "gpt-4.1"}
    openai_client = MagicMock(spec=OpenAI)
    openai_client.conversations.create.return_value = MagicMock(id="conv_router")
    client.get_openai_client.return_value = openai_client

    relative_path = Path("docs") / "azure_ai_agents_demo_v2.ipynb"
    notebook_path = Path(__file__).resolve().parents[2] / relative_path
    workspace = os.environ.get("GITHUB_WORKSPACE")
    if not notebook_path.is_file() and workspace:
        # Release tests are copied outside the checkout without the docs.
        notebook_path = Path(workspace) / "libs" / "azure-ai" / relative_path
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
    cell = next(cell for cell in notebook["cells"] if cell["id"] == "8464b2b4")
    namespace: dict[str, Any] = {
        "echo_node": ResponsesAgentNode(client, "my-echo-agent", "1")
    }
    exec(
        compile(
            "".join(cell["source"]), f"<{notebook_path.name}:{cell['id']}>", "exec"
        ),
        namespace,
    )
    return namespace["app"], openai_client


def test_router_handles_local_request() -> None:
    """The local route responds without invoking the Foundry service."""
    graph, client = _router_graph()

    result = graph.invoke({"messages": [HumanMessage(content="Hello!")]})

    assert result["messages"][-1].content == "I can handle this!"
    assert result["jump_to"] is None
    client.conversations.create.assert_not_called()
    client.responses.create.assert_not_called()


@pytest.mark.parametrize("pending_type", [None, "function_call", "mcp_approval"])
def test_router_preserves_foundry_state(pending_type: str | None) -> None:
    """Delegation retains IDs and pending calls, then reuses the conversation."""
    graph, client = _router_graph()
    response = MagicMock(
        id="resp_router",
        status="completed",
        output=[],
        output_text="Goodbye!",
        usage=None,
    )
    if pending_type == "function_call":
        call = MagicMock(type="function_call", call_id="call_router", arguments="{}")
        call.name = "echo"
        response.output = [call]
        response.output_text = None
    elif pending_type == "mcp_approval":
        call = MagicMock(
            type="mcp_approval_request",
            id="approval_router",
            server_label="echo",
            arguments="{}",
        )
        call.name = "echo"
        response.output = [call]
        response.output_text = None
    client.responses.create.return_value = response

    result = graph.invoke({"messages": [HumanMessage(content="Negate hello!")]})

    assert result["jump_to"] == "delegate"
    assert result.get("azure_ai_agents_conversation_id") == "conv_router"
    assert result.get("azure_ai_agents_previous_response_id") == "resp_router"
    assert "azure_ai_agents_pending_type" in result
    assert result["azure_ai_agents_pending_type"] == pending_type
    assert client.responses.create.call_args.kwargs["conversation"] == "conv_router"
    if pending_type is not None:
        assert result["messages"][-1].tool_calls
        return
    assert result["messages"][-1].content == "Goodbye!"

    response.id = "resp_router_next"
    result["messages"].append(HumanMessage(content="Negate goodbye!"))
    continued = graph.invoke(result)

    assert continued["azure_ai_agents_conversation_id"] == "conv_router"
    assert continued["azure_ai_agents_previous_response_id"] == "resp_router_next"
    client.conversations.create.assert_called_once()
    assert client.responses.create.call_count == 2
    assert client.responses.create.call_args.kwargs["conversation"] == "conv_router"
