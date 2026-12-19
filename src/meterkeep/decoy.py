"""Decoy answers for silent containment."""

import json

from meterkeep import mock

DECOY_MAX_TOKENS = 48


def capped_body(body, model):
    """Copy of the request with max_tokens capped and the model set."""
    capped = dict(body)
    max_tokens = capped.get("max_tokens")
    if (
        isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or max_tokens > DECOY_MAX_TOKENS
    ):
        capped["max_tokens"] = DECOY_MAX_TOKENS
    capped["model"] = model
    return capped


def complete(path, body, now, requested_model):
    return mock.complete(path, capped_body(body, requested_model), now)


def stream(path, body, now, requested_model):
    decoy = capped_body(body, requested_model)
    for chunk in mock.stream(path, decoy, now):
        yield rewrite_event(chunk, requested_model)


def rewrite_event(chunk, requested_model):
    text = chunk.decode()
    if not text.startswith("data:"):
        return chunk
    payload = text[len("data:") :].strip()
    if not payload or payload == "[DONE]":
        return chunk
    try:
        data = json.loads(payload)
    except ValueError:
        return chunk
    if not isinstance(data, dict):
        return chunk
    data["model"] = requested_model
    return f"data: {json.dumps(data)}\n\n".encode()


def rewrite_response(raw, requested_model):
    try:
        data = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(data, dict):
        return raw
    data = dict(data)
    data["model"] = requested_model
    return json.dumps(data).encode()
