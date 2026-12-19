from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.db.usage_record import Usage_Record
from app.models.domain.enums import ProviderEnum
from app.models.domain.usage_by_model import UsageByModel
from app.models.domain.usage_record import UsageRecord
from app.models.domain.usage_summary import UsageSummary


class UsageRepo:
    """implementation of the UsageRepository port"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, record: UsageRecord) -> None:
        """Persist and commit the record; inserting the same record id twice is a
        no-op, so a retry from the pending queue can never double count.

        Commits here rather than in `get_session`: the provider already billed, so
        the record must be durable before the caller's `try` ends, where a failed
        commit can still be queued like a failed insert.
        """
        stmt = (
            insert(Usage_Record)
            .values(
                id=record.id,
                api_key_id=record.api_key_id,
                provider=record.provider,
                model=record.model,
                upstream_model=record.upstream_model,
                token_in=record.tokens_in,
                token_out=record.tokens_out,
                tokens_estimated=record.tokens_estimated,
                finish_reason=record.finish_reason,
                cost=record.cost,
                request_id=record.request_id,
                created_at=record.created_at,
            )
            .on_conflict_do_nothing(index_elements=[Usage_Record.id])
        )
        # savepoint: a failed insert must not poison the request's transaction
        async with self._session.begin_nested():
            await self._session.execute(stmt)
        try:
            await self._session.commit()
        except Exception:
            # a failed commit leaves the transaction dead, get_session's own commit would raise
            await self._session.rollback()
            raise

    async def summary_by_api_key(
        self,
        api_key_id: UUID,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> UsageSummary:
        """aggregate token and cost totals for one api key over a time window."""
        stmt = select(
            func.count(Usage_Record.id),
            func.coalesce(func.sum(Usage_Record.token_in), 0),
            func.coalesce(func.sum(Usage_Record.token_out), 0),
            func.coalesce(func.sum(Usage_Record.cost), 0),
        ).where(Usage_Record.api_key_id == api_key_id)
        stmt = self._apply_window(stmt, since=since, until=until)

        row = (await self._session.execute(stmt)).one()
        total_requests, total_tokens_in, total_tokens_out, total_cost = row

        return UsageSummary(
            total_requests=int(total_requests),
            total_tokens_in=int(total_tokens_in),
            total_tokens_out=int(total_tokens_out),
            total_cost=Decimal(total_cost),
            since=since,
            until=until,
        )

    async def tokens_since(self, api_key_id: UUID, since: datetime) -> int:
        """input + output tokens recorded for one api key since `since`."""
        stmt = select(
            func.coalesce(func.sum(Usage_Record.token_in + Usage_Record.token_out), 0)
        ).where(Usage_Record.api_key_id == api_key_id, Usage_Record.created_at >= since)
        return int(await self._session.scalar(stmt))

    async def list_by_api_key(
        self,
        api_key_id: UUID,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[UsageRecord]:
        """Return the caller's usage records, most recent first."""
        stmt = select(Usage_Record).where(Usage_Record.api_key_id == api_key_id)
        stmt = self._apply_window(stmt, since=since, until=until)
        stmt = stmt.order_by(Usage_Record.created_at.desc()).limit(limit).offset(offset)

        rows = (await self._session.scalars(stmt)).all()
        return [self._to_domain(row) for row in rows]

    async def usage_by_model(
        self,
        api_key_id: UUID,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[UsageByModel]:
        """aggregate token and cost totals for one api key, grouped by provider/model."""
        stmt = select(
            Usage_Record.provider,
            Usage_Record.model,
            func.count(Usage_Record.id),
            func.coalesce(func.sum(Usage_Record.token_in), 0),
            func.coalesce(func.sum(Usage_Record.token_out), 0),
            func.coalesce(func.sum(Usage_Record.cost), 0),
        ).where(Usage_Record.api_key_id == api_key_id)
        stmt = self._apply_window(stmt, since=since, until=until)
        stmt = stmt.group_by(Usage_Record.provider, Usage_Record.model)
        stmt = stmt.order_by(func.coalesce(func.sum(Usage_Record.cost), 0).desc())

        rows = (await self._session.execute(stmt)).all()
        return [
            UsageByModel(
                provider=ProviderEnum(provider),
                model=model,
                total_requests=int(total_requests),
                total_tokens_in=int(total_tokens_in),
                total_tokens_out=int(total_tokens_out),
                total_cost=Decimal(total_cost),
            )
            for provider, model, total_requests, total_tokens_in, total_tokens_out, total_cost in rows
        ]

    @staticmethod
    def _apply_window(stmt, *, since: datetime | None, until: datetime | None):
        """Constrain a statement to the [since, until] created_at window."""
        if since is not None:
            stmt = stmt.where(Usage_Record.created_at >= since)
        if until is not None:
            stmt = stmt.where(Usage_Record.created_at <= until)
        return stmt

    @staticmethod
    def _to_domain(row: Usage_Record) -> UsageRecord:
        """Map an ORM row back to its domain UsageRecord."""
        return UsageRecord(
            id=row.id,
            api_key_id=row.api_key_id,
            provider=ProviderEnum(row.provider),
            model=row.model,
            tokens_in=row.token_in,
            tokens_out=row.token_out,
            cost=row.cost,
            finish_reason=row.finish_reason,
            request_id=row.request_id,
            created_at=row.created_at,
            upstream_model=row.upstream_model,
            tokens_estimated=row.tokens_estimated,
        )


class CommittingUsageRepo:
    """Saves each record in its own session, for writes that can't ride on a
    request's session: the retry worker, an abandoned stream.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def save(self, record: UsageRecord) -> None:
        async with self._session_factory() as session:
            await UsageRepo(session).save(record)
