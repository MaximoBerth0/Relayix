"""The real provider SDKs over a fake network, for tests about what the adapters
put on the wire and how they classify what comes back.
"""

import json
from collections.abc import AsyncIterator

import httpx
import pytest

from app.core.adapters.anthropic_adapter import AnthropicAdapter
from app.core.adapters.openai_adapter import OpenAIAdapter
from app.models.domain.chat import ChatRequest, Message

REQUEST = ChatRequest(model="any-model", messages=[Message(role="user", content="hi")])


def _sse(*payloads: dict) -> bytes:
    return b"".join(
        f"event: {p.get('type', 'chunk')}\ndata: {json.dumps(p)}\n\n".encode()
        for p in payloads
    )


# one "hola" token, in each provider's own stream format.
FIRST_TOKEN = {
    OpenAIAdapter: _sse(
        {
            "id": "req-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "any-model",
            "choices": [{"index": 0, "delta": {"content": "hola"}, "finish_reason": None}],
        }
    ),
    AnthropicAdapter: _sse(
        {
            "type": "message_start",
            "message": {
                "id": "req-1",
                "type": "message",
                "role": "assistant",
                "model": "any-model",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "hola"},
        },
    ),
}


class BrokenBody(httpx.AsyncByteStream):
    def __init__(self, content: bytes, error: Exception) -> None:
        self._content = content
        self._error = error

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self._content:
            yield self._content
        raise self._error


class FakeNetwork:
    """Answers with `status`, raises `error` instead of answering, or starts a
    200 stream that sends `body` and then breaks with `body_error`."""

    def __init__(self) -> None:
        self.status = 500
        self.error: Exception | None = None
        self.body = b""
        self.body_error: Exception | None = None
        self.requests: list[httpx.Request] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if self.body_error is not None:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=BrokenBody(self.body, self.body_error),
                request=request,
            )
        return httpx.Response(
            self.status, json={"error": {"message": "boom"}}, request=request
        )


@pytest.fixture
def network(monkeypatch) -> FakeNetwork:
    fake = FakeNetwork()

    async def handle_async_request(_transport, request):
        return await fake.handle(request)

    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request
    )
    return fake


@pytest.fixture(params=[OpenAIAdapter, AnthropicAdapter])
def adapter(request, network):
    return request.param(api_key="test-key", timeout=5.0)


@pytest.fixture
def first_token(adapter) -> bytes:
    return FIRST_TOKEN[type(adapter)]


@pytest.fixture
def call(adapter):
    """Run one request through the adapter, `mode` is "complete" or "stream"."""

    async def _call(mode: str) -> None:
        if mode == "complete":
            await adapter.complete(REQUEST)
        else:
            async for _ in adapter.stream(REQUEST):
                pass

    return _call
