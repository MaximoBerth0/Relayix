"""Token counters: the money-critical input to pricing. Get this wrong and
every bill is wrong.
"""

import pytest
import tiktoken

from app.core.accounting.anthropic_counter import AnthropicCounter
from app.core.accounting.openai_counter import OpenAICounter
from app.core.accounting.registry import CounterRegistry, build_registry
from app.core.exceptions import CounterNotRegistered
from app.models.domain.chat import ChatRequest, Message
from app.models.domain.enums import ProviderEnum

_ENC = tiktoken.get_encoding("o200k_base")


def request(*messages: Message, model: str = "gpt-4o") -> ChatRequest:
    return ChatRequest(model=model, messages=list(messages))


# AnthropicCounter: a local heuristic, Anthropic ships no tokenizer


def test_anthropic_counter_of_no_messages_is_just_the_reply_overhead():
    counter = AnthropicCounter()

    assert counter.count(request()) == 3  # _TOKENS_PER_REPLY


def test_anthropic_counter_of_an_empty_message_is_just_the_per_message_overhead():
    counter = AnthropicCounter()
    # role "user" is 4 chars -> ceil(4/3.5) = 2, content "" -> 0
    expected = 3 + 2 + 0 + 3  # per-message + role + content + reply overhead

    assert counter.count(request(Message(role="user", content=""))) == expected


def test_anthropic_counter_grows_with_content_length():
    counter = AnthropicCounter()

    short = counter.count(request(Message(role="user", content="hi")))
    long = counter.count(request(Message(role="user", content="hi" * 100)))

    assert long > short


def test_anthropic_counter_sums_every_message():
    counter = AnthropicCounter()
    one = counter.count(request(Message(role="user", content="hello")))
    two = counter.count(
        request(
            Message(role="user", content="hello"),
            Message(role="assistant", content="hello"),
        )
    )

    assert two > one


# OpenAICounter: real tiktoken-based counting


def test_openai_counter_of_no_messages_is_just_the_reply_overhead():
    counter = OpenAICounter()

    assert counter.count(request(model="gpt-4o")) == 3  # _TOKENS_PER_REPLY


def test_openai_counter_matches_tiktoken_plus_overhead_for_a_known_model():
    counter = OpenAICounter()
    message = Message(role="user", content="hello there")
    expected = 3 + len(_ENC.encode("user")) + len(_ENC.encode("hello there")) + 3

    assert counter.count(request(message, model="gpt-4o")) == expected


def test_openai_counter_falls_back_to_o200k_base_for_an_unknown_model():
    """tiktoken.encoding_for_model raises KeyError for a model it doesn't
    recognize, the counter must not propagate that, and must count the same
    either way since gpt-4o also resolves to the o200k_base fallback.
    """
    counter = OpenAICounter()
    message = Message(role="user", content="hello there")

    known = counter.count(request(message, model="gpt-4o"))
    unknown = counter.count(request(message, model="not-a-real-model-xyz"))

    assert known == unknown


def test_openai_counter_grows_with_content_length():
    counter = OpenAICounter()

    short = counter.count(request(Message(role="user", content="hi")))
    long = counter.count(request(Message(role="user", content="hi " * 200)))

    assert long > short


def test_openai_counter_of_empty_content_adds_no_content_tokens():
    counter = OpenAICounter()
    expected = 3 + len(_ENC.encode("user")) + 0 + 3

    assert counter.count(request(Message(role="user", content=""))) == expected


@pytest.mark.parametrize("special", ["<|endoftext|>", "<|endofprompt|>"])
def test_openai_counter_counts_special_token_text_as_plain_text(special):
    """tiktoken raises on this text by default, which admitted the prompt at 0."""
    counter = OpenAICounter()
    plain = counter.count(request(Message(role="user", content="hello")))

    assert counter.count(request(Message(role="user", content=f"hello{special}"))) > plain
    assert counter.count_completion("gpt-4o", f"hello{special}") > counter.count_completion("gpt-4o", "hello")


# CounterRegistry


def test_registry_returns_the_counter_registered_for_a_provider():
    registry = CounterRegistry()
    counter = OpenAICounter()
    registry.register(ProviderEnum.OPENAI, counter)

    assert registry.get(ProviderEnum.OPENAI) is counter


def test_registry_raises_for_an_unregistered_provider():
    registry = CounterRegistry()

    with pytest.raises(CounterNotRegistered):
        registry.get(ProviderEnum.ANTHROPIC)


def test_build_registry_wires_a_counter_for_every_provider():
    registry = build_registry()

    assert isinstance(registry.get(ProviderEnum.OPENAI), OpenAICounter)
    assert isinstance(registry.get(ProviderEnum.ANTHROPIC), AnthropicCounter)


# count_completion: output tokens of a stream cut before the provider reported usage


def test_openai_completion_count_is_the_tiktoken_length_of_the_content():
    assert OpenAICounter().count_completion("gpt-4o", "hello world") == len(
        _ENC.encode("hello world")
    )


def test_openai_completion_count_falls_back_for_an_unknown_model():
    assert OpenAICounter().count_completion("not-a-model", "hello") == len(_ENC.encode("hello"))


def test_anthropic_completion_count_rounds_characters_up_to_tokens():
    # 8 chars / 3.5 -> ceil(2.29) = 3
    assert AnthropicCounter().count_completion("claude-sonnet-5", "abcdefgh") == 3


def test_an_empty_completion_counts_zero():
    assert OpenAICounter().count_completion("gpt-4o", "") == 0
    assert AnthropicCounter().count_completion("claude-sonnet-5", "") == 0
