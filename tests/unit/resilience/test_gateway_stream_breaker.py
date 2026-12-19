"""GatewayService + ResilientAdapter together: the gateway stops reading at the
terminal event, so the breaker must have its success recorded by then.
"""

from uuid import uuid4

import pytest
from fixtures.adapters import FailingAdapter, StubAdapter

from app.core.accounting.registry import build_registry as build_counter_registry
from app.core.adapters.registry import AdapterRegistry
from app.core.exceptions import UpstreamUnavailable
from app.core.resilience.circuit_breaker import CircuitBreaker, CircuitState
from app.core.resilience.resilient_adapter import ResilientAdapter
from app.core.routing.router import build_router
from app.core.routing.strategies import Candidate
from app.infra.global_exceptions import ProviderNotAvailable
from app.models.domain.chat import ChatRequest, ChatResponse, Message
from app.models.domain.enums import ProviderEnum
from app.services.gateway_service import GatewayService

OPENAI = ProviderEnum.OPENAI
REQUEST = ChatRequest(model="default", messages=[Message(role="user", content="hi")])


class NullRecorder:
    async def record(self, api_key_id, response, model) -> None:
        pass


def build_gateway(inner, breaker: CircuitBreaker) -> GatewayService:
    registry = AdapterRegistry()
    registry.register(OPENAI, ResilientAdapter(inner, OPENAI, breaker, timeout_s=1))
    router = build_router(catalog={"default": [Candidate(OPENAI, "gpt-4o")]})
    recorder = NullRecorder()
    return GatewayService(registry, router, recorder, recorder, build_counter_registry())


async def stream_ok(breaker: CircuitBreaker) -> None:
    gateway = build_gateway(StubAdapter(OPENAI), breaker)
    events = [event async for event in await gateway.stream(REQUEST, uuid4())]
    assert isinstance(events[-1], ChatResponse)


async def stream_failure(breaker: CircuitBreaker) -> None:
    gateway = build_gateway(FailingAdapter(UpstreamUnavailable("down")), breaker)
    with pytest.raises(ProviderNotAvailable):
        await gateway.stream(REQUEST, uuid4())


async def test_a_successful_stream_resets_the_failure_count():
    breaker = CircuitBreaker(fail_threshold=5, reset_timeout_s=30)

    for _ in range(4):
        await stream_failure(breaker)
    await stream_ok(breaker)
    await stream_failure(breaker)

    assert breaker.state is CircuitState.CLOSED


async def test_a_successful_trial_stream_closes_the_circuit():
    breaker = CircuitBreaker(fail_threshold=1, reset_timeout_s=0)
    await stream_failure(breaker)
    assert breaker.state is CircuitState.OPEN

    await stream_ok(breaker)

    assert breaker.state is CircuitState.CLOSED
