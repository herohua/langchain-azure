"""Unit tests for AzureAIDocumentIntelligenceTool."""

import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from azure.core.credentials import TokenCredential

from langchain_azure_ai.tools.services.document_intelligence import (
    AzureAIDocumentIntelligenceTool,
)


@pytest.fixture
def tool_and_client() -> tuple[AzureAIDocumentIntelligenceTool, MagicMock]:
    client = MagicMock()
    client.begin_analyze_document.return_value.result.return_value = SimpleNamespace(
        content="First line\nSecond line",
        tables=None,
        key_value_pairs=None,
    )
    with patch(
        "langchain_azure_ai.tools.services.document_intelligence."
        "DocumentIntelligenceClient",
        return_value=client,
    ):
        tool = AzureAIDocumentIntelligenceTool(
            endpoint="https://example.com",
            credential=MagicMock(spec=TokenCredential),
        )
    return tool, client


def test_path_source(
    tmp_path: Path, tool_and_client: tuple[AzureAIDocumentIntelligenceTool, MagicMock]
) -> None:
    tool, client = tool_and_client
    document = tmp_path / "document.pdf"
    content = b"\x00synthetic document\xff"
    document.write_bytes(content)

    output = tool.invoke({"source": str(document), "source_type": "path"})

    client.begin_analyze_document.assert_called_once()
    kwargs = client.begin_analyze_document.call_args.kwargs
    assert kwargs["model_id"] == "prebuilt-layout"
    assert kwargs["body"].bytes_source == content
    assert output == "Content: First line Second line"


@pytest.mark.parametrize("source_type", ["base64", "url"])
def test_encoded_source(
    source_type: str, tool_and_client: tuple[AzureAIDocumentIntelligenceTool, MagicMock]
) -> None:
    tool, client = tool_and_client
    content = b"\x00synthetic document\xff"
    encoded = base64.b64encode(content).decode("ascii")
    source = (
        f"data:application/pdf;base64,{encoded}" if source_type == "url" else encoded
    )

    output = tool.invoke({"source": source, "source_type": source_type})

    client.begin_analyze_document.assert_called_once()
    body = client.begin_analyze_document.call_args.kwargs["body"]
    assert body.bytes_source == content
    assert output == "Content: First line Second line"


def test_url_source(
    tool_and_client: tuple[AzureAIDocumentIntelligenceTool, MagicMock],
) -> None:
    tool, client = tool_and_client
    source = "https://example.com/document.pdf"

    output = tool.invoke({"source": source})

    client.begin_analyze_document.assert_called_once()
    assert client.begin_analyze_document.call_args.kwargs["body"].url_source == source
    assert output == "Content: First line Second line"


def test_missing_path_raises(
    tmp_path: Path, tool_and_client: tuple[AzureAIDocumentIntelligenceTool, MagicMock]
) -> None:
    tool, client = tool_and_client

    with pytest.raises(FileNotFoundError):
        tool.invoke({"source": str(tmp_path / "missing.pdf"), "source_type": "path"})

    client.begin_analyze_document.assert_not_called()
