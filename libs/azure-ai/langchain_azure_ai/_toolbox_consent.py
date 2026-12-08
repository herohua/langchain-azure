"""Share a request-local Toolbox consent signal with the Responses host."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final

from langgraph.runtime import RunControl

_OAUTH_DRAIN_REASON: Final = "toolbox_oauth_consent"


class _ToolboxConsent:
    def __init__(self) -> None:
        self.requests: dict[tuple[str, str], None] = {}
        self.control = RunControl()

    def add(self, server_label: str, url: str) -> None:
        self.requests[server_label, url] = None
        self.control.request_drain(_OAUTH_DRAIN_REASON)

    @contextmanager
    def bind(self) -> Iterator[None]:
        token = _toolbox_consent.set(self)
        try:
            yield
        finally:
            _toolbox_consent.reset(token)


_toolbox_consent: ContextVar[_ToolboxConsent | None] = ContextVar(
    "toolbox_consent", default=None
)


class _ToolboxDiscoveryConsent(Exception):
    """Stop this request's graph construction while it needs authorization."""
