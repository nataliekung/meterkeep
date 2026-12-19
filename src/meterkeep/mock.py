import hashlib
import json

from meterkeep.pricing import estimate_tokens

CHAT_PATH = "/v1/chat/completions"
COMPLETIONS_PATH = "/v1/completions"

_SENTENCES = (
    "The morning light fell across the quiet street.",
    "A small boat moved slowly along the river.",
    "She read the note twice before folding it.",
    "The garden needs water after a warm day.",
    "They walked to the corner and waited for the bus.",
    "The old clock on the wall kept steady time.",
    "A fresh breeze came through the open window.",
    "The library was calm and full of soft light.",
    "He wrote a short list and checked it again.",
    "The train arrived right on schedule.",
    "Rain tapped gently on the roof all afternoon.",
    "The market was busy with people and bright colors.",
    "A map lay open on the wooden table.",
    "The kettle whistled and she poured the tea.",
    "Birds gathered near the fence in the early hours.",
    "The path wound through tall green trees.",
    "She sorted the papers into two neat piles.",
    "The shop closed early on Sunday evening.",
    "A gentle wind carried the scent of pine.",
    "The meeting ended with a simple plan.",
)
_WORDS = " ".join(_SENTENCES).split()


def validate(path, body):
    if not isinstance(body, dict):
        return "request body must be a JSON object"
    if not isinstance(body.get("model"), str):
        return "model must be a string"
    if path == CHAT_PATH:
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            return "messages must be a non-empty list"
    elif path == COMPLETIONS_PATH:
        if body.get("prompt") is None:
            return "prompt is required"
    else:
        return f"unknown path {path}"
    max_tokens = body.get("max_tokens")
    if max_tokens is not None and (
        isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or not 1 <= max_tokens <= 8192
    ):
        return "max_tokens must be an integer between 1 and 8192"
    temperature = body.get("temperature")
    if temperature is not None and (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or not 0 <= temperature <= 2
    ):
        return "temperature must be a number between 0 and 2"
    stream = body.get("stream")
    if stream is not None and not isinstance(stream, bool):
        return "stream must be a boolean"
    return None


def _prompt_text(path, body):
    if path == CHAT_PATH:
        parts = []
        for message in body.get("messages", []):
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, str):
                        parts.append(item)
                    elif isinstance(item, dict) and isinstance(item.get("text"), str):
                        parts.append(item["text"])
        return "\n".join(parts)
    prompt = body.get("prompt")
    if isinstance(prompt, list):
        return "\n".join(item for item in prompt if isinstance(item, str))
    return prompt if isinstance(prompt, str) else ""


def _generate(path, body):
    model = body["model"]
    n = body.get("max_tokens") or 64
    prompt = _prompt_text(path, body)
    digest = hashlib.sha256(f"{model}\n{prompt}\n{n}".encode()).hexdigest()
    offset = int(digest, 16) % len(_WORDS)
    words = [_WORDS[(offset + i) % len(_WORDS)] for i in range(n)]
    text = " ".join(words)
    usage = {
        "prompt_tokens": estimate_tokens(prompt),
        "completion_tokens": n,
        "total_tokens": estimate_tokens(prompt) + n,
    }
    return {
        "id": "chatcmpl-" + digest[:24],
        "model": model,
        "text": text,
        "words": words,
        "usage": usage,
    }


def complete(path, body, now):
    data = _generate(path, body)
    chat = path == CHAT_PATH
    choice = {"index": 0, "finish_reason": "length"}
    if chat:
        choice["message"] = {"role": "assistant", "content": data["text"]}
    else:
        choice["text"] = data["text"]
    return {
        "id": data["id"],
        "object": "chat.completion" if chat else "text_completion",
        "created": int(now.timestamp()),
        "model": data["model"],
        "choices": [choice],
        "usage": data["usage"],
    }


def stream(path, body, now):
    data = _generate(path, body)
    chat = path == CHAT_PATH
    created = int(now.timestamp())
    words = data["words"]
    for start in range(0, len(words), 4):
        group = words[start : start + 4]
        piece = " ".join(group) + (" " if start + 4 < len(words) else "")
        choice = {"index": 0, "finish_reason": None}
        if chat:
            choice["delta"] = {"content": piece}
        else:
            choice["text"] = piece
        event = {
            "id": data["id"],
            "object": "chat.completion.chunk" if chat else "text_completion",
            "created": created,
            "model": data["model"],
            "choices": [choice],
        }
        yield f"data: {json.dumps(event)}\n\n".encode()
    final_choice = {"index": 0, "finish_reason": "length"}
    if chat:
        final_choice["delta"] = {}
    else:
        final_choice["text"] = ""
    final = {
        "id": data["id"],
        "object": "chat.completion.chunk" if chat else "text_completion",
        "created": created,
        "model": data["model"],
        "choices": [final_choice],
        "usage": data["usage"],
    }
    yield f"data: {json.dumps(final)}\n\n".encode()
    yield b"data: [DONE]\n\n"
