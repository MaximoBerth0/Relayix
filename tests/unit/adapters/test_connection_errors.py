"""Only a request that provably never left may fail over freely.

The SDKs raise the same APIConnectionError for a refused connection and for one
lost after sending. Reading the second as "never executed" fails over and can
bill twice even under `at_most_once`.
"""

import httpx
import pytest

from app.core.exceptions import (
    UpstreamAmbiguous,
    UpstreamStreamInterrupted,
    UpstreamUnavailable,
)

MODES = pytest.mark.parametrize("mode", ["complete", "stream"])


@MODES
@pytest.mark.parametrize(
    "error", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout]
)
async def test_a_request_that_never_left_is_unavailable(call, network, mode, error):
    network.error = error("boom")

    with pytest.raises(UpstreamUnavailable):
        await call(mode)


@MODES
@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        RuntimeError,  # unknown cause: not proof that nothing was sent
    ],
)
async def test_a_connection_lost_after_connecting_is_ambiguous(
    call, network, mode, error
):
    network.error = error("boom")

    with pytest.raises(UpstreamAmbiguous):
        await call(mode)


@pytest.mark.parametrize("error", [httpx.RemoteProtocolError, httpx.ReadTimeout])
async def test_a_stream_cut_before_the_first_token_is_ambiguous(call, network, error):
    network.body_error = error("boom")

    with pytest.raises(UpstreamAmbiguous) as excinfo:
        await call("stream")

    assert not isinstance(excinfo.value, UpstreamStreamInterrupted)


@pytest.mark.parametrize("error", [httpx.RemoteProtocolError, httpx.ReadTimeout])
async def test_a_stream_cut_after_the_first_token_keeps_the_partial(
    call, network, first_token, error
):
    network.body = first_token
    network.body_error = error("boom")

    with pytest.raises(UpstreamStreamInterrupted) as excinfo:
        await call("stream")

    assert excinfo.value.partial.content == "hola"
    assert excinfo.value.partial.finish_reason == "error"
