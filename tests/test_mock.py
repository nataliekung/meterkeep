import json
from datetime import UTC, datetime

import pytest

from meterkeep.mock import complete, stream, validate

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
CHAT = "/v1/chat/completions"
COMPLETIONS = "/v1/completions"


def _chat_body(**extra):
    body = {"model": "mock/small", "messages": [{"role": "user", "content": "hi"}]}
    body.update(extra)
    return body


def _sse_events(raw):
    events = []
    for block in raw.decode().split("\n\n"):
        block = block.strip()
        if block:
            assert block.startswith("data: ")
            events.append(block[len("data: ") :])
    return events


def test_validate_accepts_valid_bodies():
    assert validate(CHAT, _chat_body()) is None
    assert validate(COMPLETIONS, {"model": "mock/small", "prompt": "hi"}) is None
    assert (
        validate(CHAT, _chat_body(max_tokens=16, temperature=0.7, stream=True)) is None
    )


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (CHAT, {"messages": [{"role": "user", "content": "hi"}]}),
        (CHAT, {"model": 5, "messages": [{"role": "user", "content": "hi"}]}),
        (CHAT, {"model": "mock/small"}),
        (CHAT, {"model": "mock/small", "messages": []}),
        (CHAT, {"model": "mock/small", "messages": "hi"}),
        (COMPLETIONS, {"model": "mock/small"}),
        (CHAT, _chat_body(temperature=5)),
        (CHAT, _chat_body(temperature=-0.1)),
        (CHAT, _chat_body(max_tokens=0)),
        (CHAT, _chat_body(max_tokens=8193)),
        (CHAT, _chat_body(max_tokens="10")),
        (CHAT, _chat_body(stream="yes")),
    ],
)
def test_validate_rejects(path, body):
    assert isinstance(validate(path, body), str)


def test_complete_is_deterministic_and_has_usage():
    body = _chat_body(max_tokens=12)
    first = complete(CHAT, body, NOW)
    second = complete(CHAT, body, NOW)
    assert first == second
    assert first["object"] == "chat.completion"
    assert first["model"] == "mock/small"
    assert first["created"] == int(NOW.timestamp())
    assert first["id"].startswith("chatcmpl-")
    assert len(first["id"]) == len("chatcmpl-") + 24
    content = first["choices"][0]["message"]["content"]
    assert len(content.split()) == 12
    assert first["choices"][0]["finish_reason"] == "length"
    usage = first["usage"]
    assert usage["completion_tokens"] == 12
    assert usage["total_tokens"] == usage["prompt_tokens"] + 12


def test_complete_defaults_to_64_tokens_and_echoes_model():
    result = complete(CHAT, _chat_body(model="mock/large"), NOW)
    assert result["model"] == "mock/large"
    assert result["usage"]["completion_tokens"] == 64
    assert len(result["choices"][0]["message"]["content"].split()) == 64


def test_complete_completions_shape():
    body = {"model": "mock/small", "prompt": "once upon", "max_tokens": 5}
    result = complete(COMPLETIONS, body, NOW)
    assert result["object"] == "text_completion"
    assert result["choices"][0]["text"]
    assert "message" not in result["choices"][0]
    assert len(result["choices"][0]["text"].split()) == 5


def test_stream_matches_non_stream_and_ends_with_done():
    body = _chat_body(max_tokens=10)
    full = complete(CHAT, body, NOW)
    raw = b"".join(stream(CHAT, body, NOW))
    events = _sse_events(raw)
    assert events[-1] == "[DONE]"
    chunks = [json.loads(e) for e in events[:-1]]
    pieces = [c["choices"][0]["delta"]["content"] for c in chunks[:-1]]
    assert len(pieces) == 3
    assert "".join(pieces) == full["choices"][0]["message"]["content"]
    assert chunks[-1]["choices"][0]["finish_reason"] == "length"
    assert chunks[-1]["usage"] == full["usage"]


def test_stream_completions_uses_text_field():
    body = {"model": "mock/small", "prompt": "hi", "max_tokens": 6}
    full = complete(COMPLETIONS, body, NOW)
    events = _sse_events(b"".join(stream(COMPLETIONS, body, NOW)))
    chunks = [json.loads(e) for e in events[:-1]]
    pieces = [c["choices"][0]["text"] for c in chunks[:-1]]
    assert "".join(pieces) == full["choices"][0]["text"]
