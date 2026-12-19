"""Call a Meterkeep gateway with the official OpenAI Python SDK.

Run against a local gateway:
    uv run --with openai python examples/openai_sdk.py

Environment:
    MK_BASE_URL  gateway base URL (default http://127.0.0.1:8787/v1)
    MK_KEY       a Meterkeep key from `meterkeep keys create` or POST /admin/keys
"""

import os
import sys

import openai
from openai import OpenAI

METERKEEP_ERROR_TYPES = ("meterkeep_quota_exceeded", "meterkeep_challenge")


def meterkeep_error(exc):
    """Return (status_code, error_type) for a Meterkeep refusal, else None.

    The SDK raises APIStatusError (for example RateLimitError for 429) on a
    non-2xx response. The status is exc.status_code and exc.body is the parsed
    JSON error object, which carries "type": "meterkeep_quota_exceeded" or
    "meterkeep_challenge".
    """
    if not isinstance(exc, openai.APIStatusError):
        return None
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else body
    error_type = error.get("type")
    if error_type in METERKEEP_ERROR_TYPES:
        return exc.status_code, error_type
    return None


def main():
    base_url = os.environ.get("MK_BASE_URL", "http://127.0.0.1:8787/v1")
    key = os.environ.get("MK_KEY")
    if not key:
        print("Set MK_KEY to a Meterkeep key.", file=sys.stderr)
        return 1
    client = OpenAI(api_key=key, base_url=base_url)
    messages = [{"role": "user", "content": "Say hello in one short sentence."}]
    try:
        reply = client.chat.completions.create(model="mock/small", messages=messages)
        choice = reply.choices[0]
        text = choice.message.content or ""
        print(f"non-streaming: {len(text)} chars, finish_reason={choice.finish_reason}")

        pieces = []
        finish_reason = None
        stream = client.chat.completions.create(
            model="mock/small", messages=messages, stream=True
        )
        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta is not None and delta.content:
                pieces.append(delta.content)
            if chunk.choices[0].finish_reason:
                finish_reason = chunk.choices[0].finish_reason
        print(f"streaming: {len(''.join(pieces))} chars, finish_reason={finish_reason}")
    except openai.APIStatusError as exc:
        found = meterkeep_error(exc)
        if found is None:
            raise
        status_code, error_type = found
        print(
            "Meterkeep refused the request: "
            f"status_code={status_code}, error_type={error_type}"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
