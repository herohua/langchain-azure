"""Retriever classes for Azure AI Search and Azure Cognitive Search.

This module provides retrievers for integrating with Azure AI Search and
Azure Cognitive Search services.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlsplit

import aiohttp
import requests
from langchain_core.callbacks import (
    AsyncCallbackManagerForRetrieverRun,
    CallbackManagerForRetrieverRun,
)
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from langchain_core.utils import get_from_dict_or_env, get_from_env
from pydantic import ConfigDict, model_validator

DEFAULT_URL_SUFFIX = "search.windows.net"
"""Default URL Suffix for endpoint connection - commercial cloud"""


class AzureAISearchRetriever(BaseRetriever):
    r"""`Azure AI Search` service retriever.

    **Setup:**

    See here for more detail: https://python.langchain.com/docs/integrations/retrievers/azure_ai_search/

    We will need to install the below dependencies and set the required
    environment variables:

    ```bash
    pip install -U azure-search-documents
    export AZURE_AI_SEARCH_SERVICE_NAME="<YOUR_SEARCH_SERVICE_NAME>"
    export AZURE_AI_SEARCH_INDEX_NAME="<YOUR_SEARCH_INDEX_NAME>"
    export AZURE_AI_SEARCH_API_KEY="<YOUR_API_KEY>"
    ```

    or

    ```bash
    export AZURE_AI_SEARCH_BEARER_TOKEN="<YOUR_BEARER_TOKEN>"
    ```

    Key init args:
        content_key: str
        top_k: int
        index_name: str

    **Instantiate:**

    ```python
    from langchain_community.retrievers import AzureAISearchRetriever

    retriever = AzureAISearchRetriever(
        content_key="content", top_k=1, index_name="langchain-vector-demo"
    )
    ```

    **Usage:**

    ```python
    retriever.invoke("here is my unstructured query string")
    ```

    Async HTTP status errors report the numeric status without request or
    response details. An unexpected response media type raises `ValueError`
    without those details when decoding JSON.

    **Use within a chain:**

    ```python
    from langchain_core.output_parsers import StrOutputParser
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_core.runnables import RunnablePassthrough
    from langchain_openai import AzureChatOpenAI

    prompt = ChatPromptTemplate.from_template(
        \"\"\"Answer the question based only on the context provided.

        Context: {context}

        Question: {question}\"\"\"
    )

    llm = AzureChatOpenAI(azure_deployment="gpt-35-turbo")

    def format_docs(docs):
        return "\\n\\n".join(doc.page_content for doc in docs)

    chain = (
        {"context": retriever | format_docs, "question": RunnablePassthrough()}
        | prompt
        | llm
        | StrOutputParser()
    )

    chain.invoke("...")
    ```
    """

    service_name: str = ""
    """Name of Azure AI Search service"""
    index_name: str = ""
    """Name of Index inside Azure AI Search service"""
    api_key: str = ""
    """API Key. Both Admin and Query keys work, but for reading data it's
    recommended to use a Query key."""
    api_version: str = "2023-11-01"
    """API version"""
    aiosession: Optional[aiohttp.ClientSession] = None
    """ClientSession, in case we want to reuse connection for better performance."""
    azure_ad_token: str = ""
    """Your Azure Active Directory token.

        Automatically inferred from env var `AZURE_AI_SEARCH_AD_TOKEN` if not provided.

        For more:
        https://www.microsoft.com/en-us/security/business/identity-access/microsoft-entra-id.
    """
    content_key: str = "content"
    """Key in a retrieved result to set as the Document page_content."""
    top_k: Optional[int] = None
    """Number of results to retrieve across pages. Set to None to retrieve all
    results, following continuations until exhausted. A positive limit stops
    paging as soon as that many results have been retrieved. A continuation
    that repeats a previously requested URL raises ValueError only if more
    results are needed. Continuations must use absolute URLs on the configured
    HTTPS origin; invalid destinations raise ValueError. HTTP redirects are not
    followed and raise a search-request error."""
    filter: Optional[str] = None
    """OData $filter expression to apply to the search query."""

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        extra="forbid",
    )

    @model_validator(mode="before")
    @classmethod
    def validate_environment(cls, values: Dict) -> Any:
        """Validate that service name, index name and api key exists in environment."""
        values["service_name"] = get_from_dict_or_env(
            values, "service_name", "AZURE_AI_SEARCH_SERVICE_NAME"
        )
        values["index_name"] = get_from_dict_or_env(
            values, "index_name", "AZURE_AI_SEARCH_INDEX_NAME"
        )
        values["azure_ad_token"] = get_from_dict_or_env(
            values, "azure_ad_token", "AZURE_AI_SEARCH_AD_TOKEN", default=""
        )
        values["api_key"] = get_from_dict_or_env(
            values, "api_key", "AZURE_AI_SEARCH_API_KEY", default=""
        )
        if values["azure_ad_token"] == "" and values["api_key"] == "":
            raise ValueError(
                "Missing credentials. Please pass one of `api_key`, `azure_ad_token`, "
                "or the `AZURE_AI_SEARCH_API_KEY` or `AZURE_AI_SEARCH_AD_TOKEN` "
                "environment variables."
            )

        return values

    def _build_search_url(self, query: str) -> str:
        url_suffix = get_from_env("", "AZURE_AI_SEARCH_URL_SUFFIX", DEFAULT_URL_SUFFIX)
        if url_suffix in self.service_name and "https://" in self.service_name:
            base_url = f"{self.service_name}/"
        elif url_suffix in self.service_name and "https://" not in self.service_name:
            base_url = f"https://{self.service_name}/"
        elif url_suffix not in self.service_name and "https://" in self.service_name:
            base_url = f"{self.service_name}.{url_suffix}/"
        elif (
            url_suffix not in self.service_name and "https://" not in self.service_name
        ):
            base_url = f"https://{self.service_name}.{url_suffix}/"
        else:
            # pass to Azure to throw a specific error
            base_url = self.service_name
        endpoint_path = f"indexes/{self.index_name}/docs?api-version={self.api_version}"
        top_param = f"&$top={self.top_k}" if self.top_k else ""
        filter_param = f"&$filter={quote(self.filter, safe='')}" if self.filter else ""
        search_param = f"&search={quote(query, safe='')}"
        return base_url + endpoint_path + search_param + top_param + filter_param

    @property
    def _headers(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
        }
        if self.azure_ad_token:
            headers["Authorization"] = f"Bearer {self.azure_ad_token}"
        elif self.api_key:
            headers["api-key"] = f"{self.api_key}"
        return headers

    @staticmethod
    def _validate_search_url(search_url: str, initial_url: str) -> None:
        """Reject destinations outside the configured HTTPS origin."""
        error = "Search URL must use the configured HTTPS origin without userinfo."
        if (
            not isinstance(search_url, str)
            or "\\" in search_url
            or any(ord(char) <= 32 or ord(char) == 127 for char in search_url)
        ):
            raise ValueError(error)
        try:
            initial = urlsplit(initial_url)
            destination = urlsplit(search_url)
            initial_port = initial.port if initial.port is not None else 443
            destination_port = destination.port if destination.port is not None else 443
        except ValueError:
            raise ValueError(error) from None
        if (
            initial.scheme != "https"
            or destination.scheme != "https"
            or not destination.hostname
            or destination.hostname != initial.hostname
            or destination_port != initial_port
            or destination.username is not None
            or destination.password is not None
        ):
            raise ValueError(error)

    @staticmethod
    def _reject_repeated_continuation(
        next_url: object, requested_urls: set[str]
    ) -> None:
        if isinstance(next_url, str) and next_url in requested_urls:
            raise ValueError("Search continuation repeats a previously requested URL.")

    def _search(self, query: str) -> List[dict]:
        initial_url = self._build_search_url(query)
        search_url = initial_url
        results: List[dict] = []
        requested_urls: set[str] = set()
        with requests.Session() as session:
            while search_url:
                self._validate_search_url(search_url, initial_url)
                requested_urls.add(search_url)
                response = session.get(
                    search_url, headers=self._headers, allow_redirects=False
                )
                if response.status_code != 200:
                    raise Exception(f"Error in search request: {response}")
                response_json = json.loads(response.text)
                search_url = response_json.get("@odata.nextLink")
                results.extend(response_json["value"])
                if (
                    self.top_k is not None
                    and self.top_k > 0
                    and len(results) >= self.top_k
                ):
                    return results[: self.top_k]
                self._reject_repeated_continuation(search_url, requested_urls)

        return results

    async def _asearch(self, query: str) -> List[dict]:
        if not self.aiosession:
            async with aiohttp.ClientSession() as session:
                return await self._asearch_with_session(query, session)
        return await self._asearch_with_session(query, self.aiosession)

    async def _aget_search_page(
        self, search_url: str, session: aiohttp.ClientSession
    ) -> dict[str, Any]:
        try:
            async with session.get(
                search_url, headers=self._headers, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise Exception(f"Error in search request: {response.status}")
                return await response.json()
        except aiohttp.ContentTypeError:
            error: Exception = ValueError(
                "Error decoding search response: expected JSON content."
            )
        except aiohttp.ClientResponseError as exc:
            error = Exception(f"Error in search request: {exc.status}")

        # Raise outside the handlers to avoid chaining credential-bearing errors.
        raise error

    async def _asearch_with_session(
        self, query: str, session: aiohttp.ClientSession
    ) -> List[dict]:
        initial_url = self._build_search_url(query)
        search_url: str | None = initial_url
        results: List[dict] = []
        requested_urls: set[str] = set()
        while search_url:
            self._validate_search_url(search_url, initial_url)
            requested_urls.add(search_url)
            response_json = await self._aget_search_page(search_url, session)
            search_url = response_json.get("@odata.nextLink")
            results.extend(response_json["value"])
            if self.top_k is not None and self.top_k > 0 and len(results) >= self.top_k:
                return results[: self.top_k]
            self._reject_repeated_continuation(search_url, requested_urls)

        return results

    def _get_relevant_documents(
        self, query: str, *, run_manager: CallbackManagerForRetrieverRun
    ) -> List[Document]:
        search_results = self._search(query)

        return [
            Document(page_content=result.pop(self.content_key), metadata=result)
            for result in search_results
        ]

    async def _aget_relevant_documents(
        self, query: str, *, run_manager: AsyncCallbackManagerForRetrieverRun
    ) -> List[Document]:
        search_results = await self._asearch(query)

        return [
            Document(page_content=result.pop(self.content_key), metadata=result)
            for result in search_results
        ]


# For backwards compatibility
class AzureCognitiveSearchRetriever(AzureAISearchRetriever):
    """`Azure Cognitive Search` service retriever.

    This version of the retriever will soon be
    depreciated. Please switch to AzureAISearchRetriever.
    """
