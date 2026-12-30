"""Unit tests for AzureAISearchRetriever."""

import asyncio
import json
from collections.abc import Iterator
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from aiohttp import ClientResponse, ClientSession
from aiohttp.client_proto import ResponseHandler

from langchain_azure_ai.retrievers.azure_ai_search import AzureAISearchRetriever


def make_retriever(filter: str | None = None) -> AzureAISearchRetriever:
    return AzureAISearchRetriever(
        service_name="my-svc", index_name="my-index", api_key="k", filter=filter
    )


@pytest.fixture
def sync_request() -> Iterator[MagicMock]:
    with patch("requests.Session.request", autospec=True) as request:
        yield request


def test_build_search_url_preserves_query_with_ampersand() -> None:
    """A raw '&' in the query used to truncate everything after it."""
    retriever = make_retriever()

    url = retriever._build_search_url("cats & dogs")

    query_params = parse_qs(urlparse(url).query)
    assert query_params["search"] == ["cats & dogs"]


def test_build_search_url_preserves_query_with_percent_and_hash() -> None:
    retriever = make_retriever()

    url = retriever._build_search_url("100% #trending")

    query_params = parse_qs(urlparse(url).query)
    assert query_params["search"] == ["100% #trending"]


def test_build_search_url_does_not_allow_query_to_inject_params() -> None:
    """A query shaped like '&$filter=...' must stay part of the search text."""
    retriever = make_retriever(filter="category eq 'clothing'")

    url = retriever._build_search_url("foo&$filter=1 eq 1")

    query_params = parse_qs(urlparse(url).query)
    assert query_params["search"] == ["foo&$filter=1 eq 1"]
    assert query_params["$filter"] == ["category eq 'clothing'"]


def test_build_search_url_encodes_filter() -> None:
    retriever = make_retriever(filter="category eq 'clothing & shoes'")

    url = retriever._build_search_url("shirts")

    query_params = parse_qs(urlparse(url).query)
    assert query_params["$filter"] == ["category eq 'clothing & shoes'"]


def test_get_relevant_documents_sends_full_query(sync_request: MagicMock) -> None:
    response = MagicMock(status_code=200)
    response.text = json.dumps(
        {"value": [{"id": "1", "content": "hello world", "score": 0.9}]}
    )

    sync_request.return_value = response
    retriever = make_retriever()
    docs = retriever._get_relevant_documents("cats & dogs", run_manager=MagicMock())

    request = sync_request.call_args
    sent_url = request.kwargs.get("url") or request.args[2]
    query_params = parse_qs(urlparse(sent_url).query)
    assert query_params["search"] == ["cats & dogs"]
    assert len(docs) == 1
    assert docs[0].page_content == "hello world"
    assert docs[0].metadata == {"id": "1", "score": 0.9}


def make_async_session(status: int, body: dict) -> tuple[MagicMock, MagicMock]:
    response = AsyncMock()
    response.status = status
    response.json = AsyncMock(return_value=body)
    response_cm = MagicMock()
    response_cm.__aenter__ = AsyncMock(return_value=response)
    response_cm.__aexit__ = AsyncMock(return_value=False)

    session = MagicMock()
    session.get = MagicMock(return_value=response_cm)
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=False)
    return session_cm, session


async def test_aget_relevant_documents_sends_full_query() -> None:
    session_cm, session = make_async_session(
        200, {"value": [{"id": "1", "content": "hello world"}]}
    )

    retriever = make_retriever()
    with patch("aiohttp.ClientSession", return_value=session_cm):
        docs = await retriever._aget_relevant_documents(
            "cats & dogs", run_manager=MagicMock()
        )

    sent_url = session.get.call_args.args[0]
    query_params = parse_qs(urlparse(sent_url).query)
    assert query_params["search"] == ["cats & dogs"]
    assert len(docs) == 1
    assert docs[0].page_content == "hello world"


def test_get_relevant_documents_raises_on_error_status(sync_request: MagicMock) -> None:
    response = MagicMock(status_code=403)
    response.text = json.dumps({"error": {"message": "Access denied"}})

    sync_request.return_value = response
    with pytest.raises(Exception, match="Error in search request"):
        make_retriever()._get_relevant_documents("cats", run_manager=MagicMock())


async def test_aget_relevant_documents_raises_on_error_status() -> None:
    """The sync path raises on a non-200 status; the async path must too."""
    session_cm, _ = make_async_session(403, {"error": {"message": "Access denied"}})

    with patch("aiohttp.ClientSession", return_value=session_cm):
        with pytest.raises(Exception, match="Error in search request"):
            await make_retriever()._aget_relevant_documents(
                "cats", run_manager=MagicMock()
            )


NEXT_PAGE_URL = (
    "https://my-svc.search.windows.net/indexes/my-index/docs"
    "?api-version=2023-11-01&search=cats&$skip=1"
)


def search_pages() -> list[dict]:
    return [
        {
            "value": [{"id": "1", "content": "first", "score": 0.9}],
            "@odata.nextLink": NEXT_PAGE_URL,
        },
        {
            "value": [
                {"id": "2", "content": "second", "score": 0.8},
                {"id": "3", "content": "third", "score": 0.7},
            ],
            "@odata.nextLink": NEXT_PAGE_URL + "&page=3",
        },
        {"value": [{"id": "4", "content": "fourth", "score": 0.6}]},
    ]


@pytest.mark.parametrize(
    ("top_k", "contents", "request_count"),
    [
        (None, ["first", "second", "third", "fourth"], 3),
        (1, ["first"], 1),
        (2, ["first", "second"], 2),
        (3, ["first", "second", "third"], 2),
        (5, ["first", "second", "third", "fourth"], 3),
    ],
)
def test_invoke_follows_continuation_until_limit(
    top_k: int | None, contents: list[str], request_count: int, sync_request: MagicMock
) -> None:
    sync_request.side_effect = [
        MagicMock(status_code=200, text=json.dumps(page)) for page in search_pages()
    ]
    retriever = make_retriever()
    retriever.top_k = top_k

    with patch("requests.Session.close", autospec=True) as mock_close:
        docs = retriever.invoke("cats")

    assert [doc.page_content for doc in docs] == contents
    assert [doc.metadata["id"] for doc in docs] == [
        str(i + 1) for i in range(len(contents))
    ]
    assert sync_request.call_count == request_count
    sessions = {request.args[0] for request in sync_request.call_args_list}
    assert len(sessions) == 1
    assert mock_close.call_count == 1
    assert mock_close.call_args.args[0] in sessions
    for request, page in zip(sync_request.call_args_list[1:], search_pages()):
        assert (request.kwargs.get("url") or request.args[2]) == page["@odata.nextLink"]
        assert request.kwargs["headers"] == retriever._headers


@pytest.mark.parametrize("reuse_session", [False, True])
@pytest.mark.parametrize(
    ("top_k", "contents", "request_count"),
    [
        (None, ["first", "second", "third", "fourth"], 3),
        (1, ["first"], 1),
        (2, ["first", "second"], 2),
        (3, ["first", "second", "third"], 2),
        (5, ["first", "second", "third", "fourth"], 3),
    ],
)
async def test_ainvoke_follows_continuation_until_limit(
    reuse_session: bool,
    top_k: int | None,
    contents: list[str],
    request_count: int,
) -> None:
    session_cm, session = make_async_session(200, search_pages()[0])
    session.get.side_effect = [
        make_async_session(200, page)[1].get.return_value for page in search_pages()
    ]
    retriever = make_retriever()
    retriever.top_k = top_k
    if reuse_session:
        retriever.aiosession = session

    with patch("aiohttp.ClientSession", return_value=session_cm) as mock_session:
        docs = await retriever.ainvoke("cats")

    assert [doc.page_content for doc in docs] == contents
    assert [doc.metadata["id"] for doc in docs] == [
        str(i + 1) for i in range(len(contents))
    ]
    assert session.get.call_count == request_count
    assert mock_session.call_count == (0 if reuse_session else 1)
    for request, page in zip(session.get.call_args_list[1:], search_pages()):
        assert request.args[0] == page["@odata.nextLink"]
        assert request.kwargs["headers"] == retriever._headers


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("top_k", [None, 6])
@pytest.mark.parametrize("repeated_page", [0, 1], ids=["cycle", "self-loop"])
async def test_invoke_rejects_repeated_continuation(
    asynchronous: bool,
    top_k: int | None,
    repeated_page: int,
    sync_request: MagicMock,
) -> None:
    first, second, last = search_pages()
    pages = [first, second, deepcopy((first, second)[repeated_page]), last]
    retriever = make_retriever()
    retriever.top_k = top_k
    with pytest.raises(ValueError, match="Search continuation repeats"):
        if asynchronous:
            session_cm, session = make_async_session(200, first)
            session.get.side_effect = [
                make_async_session(200, page)[1].get.return_value for page in pages
            ]
            with patch("aiohttp.ClientSession", return_value=session_cm):
                await retriever.ainvoke("cats")
        else:
            sync_request.side_effect = [
                MagicMock(status_code=200, text=json.dumps(page)) for page in pages
            ]
            retriever.invoke("cats")

    requests = session.get if asynchronous else sync_request
    assert requests.call_count == 3


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("top_k", [4, 5])
@pytest.mark.parametrize("repeated_page", [0, 1], ids=["cycle", "self-loop"])
async def test_invoke_returns_satisfied_limit_before_repeated_continuation(
    asynchronous: bool,
    top_k: int,
    repeated_page: int,
    sync_request: MagicMock,
) -> None:
    first, second, last = search_pages()
    repeated = deepcopy((first, second)[repeated_page])
    repeated["value"] = [
        {"id": "4", "content": "fourth"},
        {"id": "5", "content": "fifth"},
    ]
    pages = [first, second, repeated, last]
    retriever = make_retriever()
    retriever.top_k = top_k
    if asynchronous:
        session_cm, session = make_async_session(200, first)
        session.get.side_effect = [
            make_async_session(200, page)[1].get.return_value for page in pages
        ]
        with patch("aiohttp.ClientSession", return_value=session_cm):
            try:
                docs = await retriever.ainvoke("cats")
            except ValueError as error:
                raise AssertionError(
                    f"Expected {top_k} documents; actual ValueError: {error}"
                ) from error
    else:
        sync_request.side_effect = [
            MagicMock(status_code=200, text=json.dumps(page)) for page in pages
        ]
        try:
            docs = retriever.invoke("cats")
        except ValueError as error:
            raise AssertionError(
                f"Expected {top_k} documents; actual ValueError: {error}"
            ) from error

    assert [doc.page_content for doc in docs] == [
        "first",
        "second",
        "third",
        "fourth",
        "fifth",
    ][:top_k]
    assert [doc.metadata["id"] for doc in docs] == [str(i + 1) for i in range(top_k)]
    requests = session.get if asynchronous else sync_request
    assert requests.call_count == 3


def test_invoke_raises_on_continuation_error(sync_request: MagicMock) -> None:
    sync_request.side_effect = [
        MagicMock(status_code=200, text=json.dumps(search_pages()[0])),
        MagicMock(status_code=403),
    ]
    with patch("requests.Session.close", autospec=True) as mock_close:
        with pytest.raises(Exception, match="Error in search request"):
            make_retriever().invoke("cats")

    assert mock_close.call_count == 1
    assert mock_close.call_args.args[0] is sync_request.call_args.args[0]


@pytest.mark.parametrize("reuse_session", [False, True])
async def test_ainvoke_raises_on_continuation_error(reuse_session: bool) -> None:
    session_cm, session = make_async_session(200, search_pages()[0])
    session.get.side_effect = [
        make_async_session(200, search_pages()[0])[1].get.return_value,
        make_async_session(403, {"error": {"message": "Access denied"}})[
            1
        ].get.return_value,
    ]
    retriever = make_retriever()
    if reuse_session:
        retriever.aiosession = session

    with patch("aiohttp.ClientSession", return_value=session_cm):
        with pytest.raises(Exception, match="Error in search request"):
            await retriever.ainvoke("cats")


@pytest.mark.parametrize("status", [302, 403])
async def test_ainvoke_continuation_error_reports_status_without_response_details(
    status: int,
) -> None:
    session_cm, session = make_async_session(200, search_pages()[0])
    error_cm = make_async_session(status, {})[1].get.return_value
    response = error_cm.__aenter__.return_value
    response.url = NEXT_PAGE_URL
    response.reason = "Gateway response"
    response.headers = {
        "Location": "https://redirect.example/docs",
        "X-Gateway-Context": "synthetic-response-detail",
    }
    response.__str__.side_effect = lambda: ClientResponse.__repr__(response)
    session.get.side_effect = [session.get.return_value, error_cm]

    with patch("aiohttp.ClientSession", return_value=session_cm):
        with pytest.raises(Exception, match="Error in search request:") as error:
            await make_retriever().ainvoke("cats")

    assert str(error.value) == f"Error in search request: {status}"


@pytest.mark.parametrize(
    ("raise_for_status", "status", "content_type", "expected_type", "expected_message"),
    [
        (
            True,
            "403 Forbidden",
            "application/json",
            Exception,
            "Error in search request: 403",
        ),
        (
            False,
            "200 OK",
            "text/plain",
            ValueError,
            "Error decoding search response: expected JSON content.",
        ),
    ],
    ids=["auto-raise", "wrong-content-type"],
)
async def test_ainvoke_sanitizes_aiohttp_continuation_errors(
    raise_for_status: bool,
    status: str,
    content_type: str,
    expected_type: type[Exception],
    expected_message: str,
) -> None:
    retriever = make_retriever()
    retriever.api_key = uuid4().hex
    loop = asyncio.get_running_loop()
    pages = iter(
        [
            ("200 OK", "application/json", json.dumps(search_pages()[0]).encode()),
            (status, content_type, b"{}"),
        ]
    )

    def connect(*args: object, **kwargs: object) -> ResponseHandler:
        page_status, page_type, body = next(pages)
        protocol = ResponseHandler(loop)
        transport = MagicMock(spec=asyncio.Transport)
        transport.is_closing.return_value = False
        protocol.connection_made(transport)
        response = (
            f"HTTP/1.1 {page_status}\r\n"
            f"Content-Type: {page_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + body
        loop.call_soon(protocol.data_received, response)
        return protocol

    with (
        patch(
            "aiohttp.TCPConnector._create_connection",
            autospec=True,
            side_effect=connect,
        ) as create_connection,
        pytest.raises(Exception) as caught,
    ):
        if raise_for_status:
            async with ClientSession(raise_for_status=True) as session:
                retriever.aiosession = session
                await retriever.ainvoke("cats")
        else:
            await retriever.ainvoke("cats")

    assert create_connection.call_count == 2
    request = create_connection.call_args.args[1]
    assert str(request.url) == NEXT_PAGE_URL

    error = caught.value
    observed = (type(error).__name__, retriever.api_key in repr(error))
    assert observed == (expected_type.__name__, False)
    safe_message = str(error) == expected_message
    safe_repr = repr(error) == f"{expected_type.__name__}({expected_message!r})"
    assert safe_message and safe_repr, "The error must contain the sanitized message."
    chained_types = (type(error.__cause__).__name__, type(error.__context__).__name__)
    assert chained_types == ("NoneType", "NoneType")


UNSAFE_NEXT_PAGE_URLS = [
    "https://other.example/docs",
    "http://my-svc.search.windows.net/docs",
    "//other.example/docs",
    "/indexes/my-index/docs",
    "https://my-svc.search.windows.net:8443/docs",
    "https://my-svc.search.windows.net.other.example/docs",
    "https://user@my-svc.search.windows.net/docs",
    "https://my-svc.search.windows.net\\@other.example/docs",
    "https://my-svc.search.windows.net/docs\\page",
    "https://my-svc.search.windows.net:invalid/docs",
    "https://[invalid/docs",
    "https://my-svc.search.windows.net/\n/docs",
]


@pytest.mark.parametrize("next_url", UNSAFE_NEXT_PAGE_URLS)
@pytest.mark.parametrize("use_token", [False, True])
def test_invoke_rejects_unsafe_continuation(
    next_url: str, use_token: bool, sync_request: MagicMock
) -> None:
    page = {"value": [], "@odata.nextLink": next_url}
    response = MagicMock(status_code=200, text=json.dumps(page))
    retriever = make_retriever()
    if use_token:
        retriever.azure_ad_token = str(123)

    sync_request.side_effect = [
        response,
        MagicMock(status_code=200, text='{"value": []}'),
    ]
    with pytest.raises(ValueError, match="configured HTTPS origin"):
        retriever.invoke("cats")

    assert sync_request.call_count == 1


@pytest.mark.parametrize("next_url", UNSAFE_NEXT_PAGE_URLS)
@pytest.mark.parametrize("use_token", [False, True])
@pytest.mark.parametrize("reuse_session", [False, True])
async def test_ainvoke_rejects_unsafe_continuation(
    next_url: str, use_token: bool, reuse_session: bool
) -> None:
    session_cm, session = make_async_session(
        200, {"value": [], "@odata.nextLink": next_url}
    )
    session.get.side_effect = [
        session.get.return_value,
        make_async_session(200, {"value": []})[1].get.return_value,
    ]
    retriever = make_retriever()
    if use_token:
        retriever.azure_ad_token = str(123)
    if reuse_session:
        retriever.aiosession = session

    with patch("aiohttp.ClientSession", return_value=session_cm):
        with pytest.raises(ValueError, match="configured HTTPS origin"):
            await retriever.ainvoke("cats")

    assert session.get.call_count == 1


@pytest.mark.parametrize("on_continuation", [False, True])
def test_invoke_rejects_redirect_without_following(
    on_continuation: bool, sync_request: MagicMock
) -> None:
    responses = [
        MagicMock(status_code=302, headers={"Location": "https://other.example"})
    ]
    if on_continuation:
        responses.insert(
            0, MagicMock(status_code=200, text=json.dumps(search_pages()[0]))
        )

    sync_request.side_effect = responses
    with pytest.raises(Exception, match="Error in search request"):
        make_retriever().invoke("cats")

    assert sync_request.call_count == len(responses)
    for request in sync_request.call_args_list:
        assert request.kwargs.get("allow_redirects") is False


@pytest.mark.parametrize("on_continuation", [False, True])
@pytest.mark.parametrize("reuse_session", [False, True])
async def test_ainvoke_rejects_redirect_without_following(
    on_continuation: bool, reuse_session: bool
) -> None:
    session_cm, session = make_async_session(302, {})
    responses = [session.get.return_value]
    if on_continuation:
        responses.insert(
            0, make_async_session(200, search_pages()[0])[1].get.return_value
        )
    session.get.side_effect = responses
    retriever = make_retriever()
    if reuse_session:
        retriever.aiosession = session

    with patch("aiohttp.ClientSession", return_value=session_cm):
        with pytest.raises(Exception, match="Error in search request"):
            await retriever.ainvoke("cats")

    assert session.get.call_count == len(responses)
    for request in session.get.call_args_list:
        assert request.kwargs.get("allow_redirects") is False


@pytest.mark.parametrize(
    ("service_name", "next_url"),
    [
        (
            "my-svc",
            NEXT_PAGE_URL.replace("my-svc", "MY-SVC").replace(
                "/indexes", ":443/indexes"
            ),
        ),
        (
            "https://my-svc.search.windows.net:8443",
            NEXT_PAGE_URL.replace("/indexes", ":8443/indexes"),
        ),
    ],
)
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_invoke_accepts_same_https_origin(
    service_name: str, next_url: str, asynchronous: bool, sync_request: MagicMock
) -> None:
    pages: list[dict] = [
        {"value": [], "@odata.nextLink": next_url},
        {"value": [{"content": "second"}]},
    ]
    retriever = make_retriever()
    retriever.service_name = service_name
    if asynchronous:
        session_cm, session = make_async_session(200, pages[0])
        session.get.side_effect = [
            make_async_session(200, page)[1].get.return_value for page in pages
        ]
        with patch("aiohttp.ClientSession", return_value=session_cm):
            docs = await retriever.ainvoke("cats")
        assert session.get.call_args_list[1].args[0] == next_url
    else:
        sync_request.side_effect = [
            MagicMock(status_code=200, text=json.dumps(page)) for page in pages
        ]
        docs = retriever.invoke("cats")
        request = sync_request.call_args_list[1]
        assert (request.kwargs.get("url") or request.args[2]) == next_url

    assert [doc.page_content for doc in docs] == ["second"]


@pytest.mark.parametrize(
    "initial_url",
    [
        "http://my-svc.search.windows.net/docs",
        "https://user@my-svc.search.windows.net/docs",
    ],
)
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_invoke_rejects_unsafe_initial_url(
    initial_url: str, asynchronous: bool, sync_request: MagicMock
) -> None:
    retriever = make_retriever()
    session_cm, session = make_async_session(200, {"value": []})
    sync_request.return_value = MagicMock(status_code=200, text='{"value": []}')
    with (
        patch.object(
            AzureAISearchRetriever, "_build_search_url", return_value=initial_url
        ),
        patch("aiohttp.ClientSession", return_value=session_cm),
    ):
        with pytest.raises(ValueError, match="configured HTTPS origin"):
            if asynchronous:
                await retriever.ainvoke("cats")
            else:
                retriever.invoke("cats")

    sync_request.assert_not_called()
    session.get.assert_not_called()
