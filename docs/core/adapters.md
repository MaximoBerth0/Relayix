# adapters

Per-provider clients hidden behind one interface. Everything above this module talks to providers through `ProviderAdapter` and never imports the OpenAI or Anthropic SDKs directly.

## Files

| File | What it does |
|------|--------------|
| `base.py` | The `ProviderAdapter` contract. |
| `openai_adapter.py` | Talks to OpenAI chat completions, normalizes the result. |
| `anthropic_adapter.py` | Talks to Anthropic messages, normalizes the result. |
| `registry.py` | Holds one adapter per provider and wires in resilience. |

## The contract

```python
class ProviderAdapter(ABC):
    async def complete(self, request: ChatRequest) -> ChatResponse: ...
```

One method. A concrete adapter takes the normalized `ChatRequest`, translates it into the provider's own API shape, calls the provider, and translates the raw response back into a `ChatResponse`. Callers get the same request and response types regardless of which provider served them.

## Normalization

Each adapter maps the provider's finish/stop vocabulary into one shared set (`stop`, `length`, `tool_use`, `content_filter`), so downstream code never branches on provider-specific strings. Anthropic requires `max_tokens`, so both adapters fall back to `_DEFAULT_MAX_TOKENS = 4096` when the request leaves it unset.

The Anthropic adapter also splits `system` messages out of the message list, because Anthropic takes the system prompt as a separate `system` argument rather than a message role.

## Errors

Any SDK-level failure (`OpenAIError`, `AnthropicError`) is caught and re-raised as a subclass of `UpstreamError`. Nothing below this line leaks a provider SDK exception upward. The subclass answers one question, "could the provider have run and billed this?", because that decides failover:

| Error | Meaning | Raised for |
|---|---|---|
| `UpstreamUnavailable` | Provably never executed, always safe to fail over | could not connect, 401/403/404/429 |
| `UpstreamAmbiguous` | May have executed and billed, failover gated by `failover_policy` | connection lost after connecting, response timeouts, 5xx, malformed responses |
| `UpstreamRejected` | The caller's request is the problem, returned with the provider's status and message | 400, 413, 422 |

`status_error()` in `app/core/exceptions.py` classifies every provider HTTP status once, for both adapters. `UpstreamRejected` never fails over (another provider would reject it too) and never counts against the breaker (the provider is healthy), so one caller sending bad requests can't take a provider out of rotation for everyone.

`connection_error()`, next to it, does the same for connection failures. The SDKs raise one `APIConnectionError` (timeouts included) whether the connection was never made or was lost after the request was sent, so the `httpx` error behind it decides:

| `httpx` cause | Error |
|---|---|
| `ConnectError`, `ConnectTimeout`, `PoolTimeout` | `UpstreamUnavailable`, nothing was sent |
| anything else (`ReadError`, `WriteError`, `RemoteProtocolError`, `ReadTimeout`, unknown) | `UpstreamAmbiguous` |

A connection lost while reading a stream is not wrapped by the SDK, so `stream` also catches `httpx.HTTPError`. Before the first token it raises `UpstreamAmbiguous`, after it `UpstreamStreamInterrupted` with the partial usage.

## No SDK retries

Both clients are built with `max_retries=0`. The SDKs default to 2 retries on 408, 409, 429, 5xx and connection errors, underneath `failover_policy`, so one ambiguous failure could run and bill three times and the breaker would count it once. One adapter call is one HTTP request, and only `GatewayService` decides whether to try again. The cost is that a transient failure is no longer hidden: under `at_most_once` a single 5xx reaches the caller as a 502.

## Registry and wiring

`AdapterRegistry` is a plain `dict[ProviderEnum, ProviderAdapter]` with `register` / `get`. A missing provider raises `AdapterNotRegistered`.

`build_registry(config)` constructs it from configured credentials:

- A provider is registered only when its API key is set. A deployment can run with just one provider.
- Every adapter is wrapped by `_with_resilience`, which gives it its own `CircuitBreaker` and a hard timeout before it goes into the registry. So `registry.get(provider)` always returns a `ResilientAdapter`, never a bare SDK client.

See [resilience](resilience.md) for what that wrapper adds.
