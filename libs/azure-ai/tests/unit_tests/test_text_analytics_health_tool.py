"""Unit tests for AzureAITextAnalyticsHealthTool."""

from unittest.mock import MagicMock, patch

import pytest
from azure.ai.textanalytics import (
    AnalyzeHealthcareEntitiesResult,
    DocumentError,
    HealthcareEntity,
    TextAnalyticsError,
)
from azure.core.credentials import TokenCredential

from langchain_azure_ai.tools.services.text_analytics_health import (
    AzureAITextAnalyticsHealthTool,
)


@pytest.fixture
def tool_and_client() -> tuple[AzureAITextAnalyticsHealthTool, MagicMock]:
    with patch(
        "langchain_azure_ai.tools.services.text_analytics_health.TextAnalyticsClient"
    ) as client_class:
        tool = AzureAITextAnalyticsHealthTool(
            endpoint="https://example.com",
            credential=MagicMock(spec=TokenCredential),
        )
    return tool, client_class.return_value


def test_document_error_is_raised(
    tool_and_client: tuple[AzureAITextAnalyticsHealthTool, MagicMock],
) -> None:
    tool, client = tool_and_client
    client.begin_analyze_healthcare_entities.return_value.result.return_value = iter(
        [
            DocumentError(
                id="1",
                error=TextAnalyticsError(
                    code="InvalidDocument",
                    message="The document is too long.",
                ),
            )
        ]
    )

    with pytest.raises(
        RuntimeError,
        match=(
            "Error while running azure_ai_text_analytics_health: "
            ".*InvalidDocument.*The document is too long"
        ),
    ):
        tool.invoke("Synthetic clinical note.")

    client.begin_analyze_healthcare_entities.assert_called_once_with(
        [{"id": "1", "text": "Synthetic clinical note."}]
    )


@pytest.mark.parametrize(
    ("entities", "expected"),
    [
        ([], "The text contains the following healthcare entities: "),
        (
            [
                HealthcareEntity(text="aspirin", category="MedicationName"),
                HealthcareEntity(text="headache", category="SymptomOrSign"),
            ],
            "The text contains the following healthcare entities: "
            "aspirin is a healthcare entity of type MedicationName, "
            "headache is a healthcare entity of type SymptomOrSign",
        ),
    ],
)
def test_successful_result_preserves_output(
    tool_and_client: tuple[AzureAITextAnalyticsHealthTool, MagicMock],
    entities: list[HealthcareEntity],
    expected: str,
) -> None:
    tool, client = tool_and_client
    client.begin_analyze_healthcare_entities.return_value.result.return_value = iter(
        [
            AnalyzeHealthcareEntitiesResult(
                id="1", entities=entities, entity_relations=[], warnings=[]
            )
        ]
    )

    assert tool.invoke("Synthetic clinical note.") == expected
