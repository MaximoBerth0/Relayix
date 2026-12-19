"""/v1/usage/records: what a caller reads back about each request."""

from decimal import Decimal

import pytest
from fixtures.factories import AUTH_HEADERS

from app.models.domain.enums import ProviderEnum
from app.models.domain.usage_record import UsageRecord
from app.repositories.usage_repo import UsageRepo


@pytest.mark.parametrize("estimated", [True, False])
async def test_a_record_shows_whether_its_tokens_were_estimated(client, db_session, seed_api_key, estimated):
    """The flag used to be stored but dropped on the way back to the caller."""
    await UsageRepo(db_session).save(
        UsageRecord.create(
            api_key_id=seed_api_key.id,
            provider=ProviderEnum.OPENAI,
            model="gpt-4o",
            tokens_in=10,
            tokens_out=5,
            cost=Decimal("0.1"),
            finish_reason="error",
            request_id="",
            tokens_estimated=estimated,
        )
    )

    response = await client.get("/v1/usage/records", headers=AUTH_HEADERS)

    assert response.status_code == 200
    [record] = response.json()
    assert record["tokens_estimated"] is estimated
