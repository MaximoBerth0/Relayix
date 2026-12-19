"""One adapter call must be exactly one HTTP request.

The provider SDKs retry on their own by default, underneath `failover_policy`,
so an ambiguous 500 could run and bill several times. These tests keep the real
SDK client and replace only the network, since a fake adapter would hide it.
"""

import httpx
import pytest

from app.core.exceptions import UpstreamAmbiguous, UpstreamError, UpstreamUnavailable


@pytest.mark.parametrize("mode", ["complete", "stream"])
@pytest.mark.parametrize(
    ("status", "expected"),
    [(500, UpstreamAmbiguous), (429, UpstreamUnavailable)],
)
async def test_an_error_status_sends_a_single_request(
    call, network, mode, status, expected
):
    network.status = status

    with pytest.raises(expected):
        await call(mode)

    assert len(network.requests) == 1


@pytest.mark.parametrize("mode", ["complete", "stream"])
async def test_a_connection_error_sends_a_single_request(call, network, mode):
    network.error = httpx.ConnectError("refused")

    with pytest.raises(UpstreamError):
        await call(mode)

    assert len(network.requests) == 1
