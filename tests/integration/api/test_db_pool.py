"""A request must not hold a Postgres connection while it waits on the provider.

Uses its own one-connection pool: the shared test engine is a NullPool, where a
held connection goes unnoticed.
"""

import asyncio
import os
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fixtures.adapters import StubAdapter
from fixtures.factories import AUTH_HEADERS, make_api_key, make_pricing_rows
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.accounting.pricing import build_pricing_table
from app.infra.database.session import get_session
from app.main import app
from app.models.db.usage_record import Usage_Record
from app.models.domain.chat import ChatRequest, ChatResponse, ChatStreamEvent
from app.models.domain.enums import ProviderEnum
from app.repositories.pricing_repo import load_pricing_rates

CONCURRENT_REQUESTS = 5


class GatedAdapter(StubAdapter):
    """Answers only once every concurrent request has reached the provider."""

    def __init__(self) -> None:
        super().__init__(ProviderEnum.OPENAI)
        self._barrier = asyncio.Barrier(CONCURRENT_REQUESTS)

    async def complete(self, request: ChatRequest) -> ChatResponse:
        await self._barrier.wait()
        return await super().complete(request)

    async def stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        await self._barrier.wait()
        async for event in super().stream(request):
            yield event


@pytest_asyncio.fixture
async def pooled_sessions(client):
    engine = create_async_engine(
        os.environ["DATABASE_URL"], pool_size=1, max_overflow=0, pool_timeout=1
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_session():
        async with sessions() as session:
            yield session
            await session.commit()

    async with sessions() as session:
        # a quota, so admission also reads the month's usage from Postgres
        api_key = make_api_key()
        api_key.monthly_token_quota = 1_000_000
        session.add(api_key)
        session.add_all(make_pricing_rows())
        await session.commit()
        app.state.pricing = build_pricing_table(await load_pricing_rates(session))

    app.dependency_overrides[get_session] = override_get_session
    app.state.registry.register(ProviderEnum.OPENAI, GatedAdapter())

    yield sessions

    await engine.dispose()


@pytest.mark.parametrize("stream", [False, True])
async def test_waiting_on_the_provider_holds_no_connection(client, pooled_sessions, stream):
    body = {
        "model": "default",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": stream,
    }

    async with asyncio.timeout(10):
        responses = await asyncio.gather(
            *(
                client.post("/v1/chat/completions", json=body, headers=AUTH_HEADERS)
                for _ in range(CONCURRENT_REQUESTS)
            )
        )

    assert [r.status_code for r in responses] == [200] * CONCURRENT_REQUESTS
    async with pooled_sessions() as session:
        recorded = await session.scalar(select(func.count()).select_from(Usage_Record))
    assert recorded == CONCURRENT_REQUESTS
