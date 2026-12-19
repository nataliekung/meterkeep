import hashlib
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from meterkeep.config import Config
from meterkeep.gateway import make_server
from meterkeep.keys import KeyStore
from meterkeep.pricing import cost, estimate_tokens
from meterkeep.store import Store


class FakeUpstream:
    def __init__(self):
        self.requests = []
        self.mode = "normal"
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                upstream.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                mode = upstream.mode
                if mode == "error400":
                    data = json.dumps({"error": {"message": "bad request"}}).encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                max_tokens = body.get("max_tokens")
                if max_tokens is None:
                    max_tokens = 4000
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    if mode == "slow":
                        for index in range(50):
                            chunk = {"choices": [{"delta": {"content": f"w{index} "}}]}
                            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                            self.wfile.flush()
                            time.sleep(0.02)
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                        return
                    chunks = [
                        {"choices": [{"delta": {"content": "hello "}}]},
                        {"choices": [{"delta": {"content": "world"}}]},
                    ]
                    if mode != "no_usage":
                        chunks.append(
                            {
                                "choices": [],
                                "usage": {
                                    "prompt_tokens": 1,
                                    "completion_tokens": max_tokens,
                                    "total_tokens": 1 + max_tokens,
                                },
                            }
                        )
                    for chunk in chunks:
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    return
                if mode == "slow":
                    time.sleep(0.2)
                payload = {
                    "id": "chatcmpl-fake",
                    "model": body.get("model"),
                    "choices": [
                        {"message": {"role": "assistant", "content": "hi there"}}
                    ],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": max_tokens,
                        "total_tokens": 1 + max_tokens,
                    },
                }
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream():
    fake = FakeUpstream()
    yield fake
    fake.close()


def _start(tmp_path, upstream_base, **overrides):
    data_dir = tmp_path / "data"
    values = {
        "data_dir": str(data_dir),
        "fireworks_api_key": "fw-secret-key",
        "upstream": "fireworks",
        "mode": "shadow",
        "daily_budget_usd": 5.0,
    }
    values.update(overrides)
    config = Config(**values)
    server = make_server(
        config,
        data_dir,
        host="127.0.0.1",
        port=0,
        upstream_base=upstream_base,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", data_dir


def _key(data_dir, account="acct1", plan="free"):
    return KeyStore(Store(data_dir)).create(account, plan)


def _post(url, body, key=None, headers=None):
    data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    if key is not None:
        request.add_header("Authorization", f"Bearer {key}")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as error:
        return error.code, error.read(), dict(error.headers)


def _get(url, key=None):
    request = urllib.request.Request(url, method="GET")
    if key is not None:
        request.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as error:
        return error.code, error.read(), dict(error.headers)


def _events(data_dir):
    return Store(data_dir).read("events")


def _chat(content="hi", **extra):
    body = {
        "model": "gpt-x",
        "messages": [{"role": "user", "content": content}],
    }
    body.update(extra)
    return body


def test_non_streaming_passthrough_bills_usage(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        key = _key(data_dir)
        status, raw, headers = _post(
            f"{base}/v1/chat/completions",
            _chat("secret words", max_tokens=20),
            key=key,
        )
        assert status == 200
        body = json.loads(raw)
        assert body["choices"][0]["message"]["content"] == "hi there"
        assert headers["Content-Type"] == "application/json"

        sent = upstream.requests[-1]
        assert sent["path"] == "/v1/chat/completions"
        assert sent["headers"]["authorization"] == "Bearer fw-secret-key"
        assert sent["body"]["max_tokens"] == 20
        assert not any(name.startswith("x-meterkeep") for name in sent["headers"])

        events = _events(data_dir)
        assert len(events) == 1
        event = events[0]
        assert event["model"] == "gpt-x"
        assert event["prompt_tokens"] == 1
        assert event["completion_tokens"] == 20
        assert event["cost_usd"] == pytest.approx(cost("gpt-x", 1, 20))
        assert event["usage_estimated"] is False
        assert event["simulated"] is False
        assert event["served"] == "upstream"
        assert event["status"] == 200
        assert event["upstream_status"] == 200
        assert event["error_type"] is None
        assert event["client_disconnected"] is False
        assert event["max_tokens"] == 20
        assert event["mode"] == "shadow"
        assert event["decision"] == "allow"
        assert event["signals"] == ["young"]
        assert event["score"] == pytest.approx(0.1)
        assert event["would_save_usd"] == 0
        assert event["avoided_usd"] == 0
        assert event["off_home"] is False
        assert event["probe"] is False
        assert event["account_id"] == "acct1"
        assert event["key_id"] == hashlib.sha256(key.encode()).hexdigest()[:8]
        assert event["prompt_hash"] == hashlib.sha256(b"secret words").hexdigest()
        assert event["ts"].endswith("+00:00")
        assert event["wall_ts"].endswith("+00:00")
    finally:
        server.shutdown()
        server.server_close()


def test_completions_path_maps_to_upstream(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        key = _key(data_dir)
        status, raw, _ = _post(
            f"{base}/v1/completions",
            {"model": "gpt-x", "prompt": ["first prompt", "second"], "max_tokens": 5},
            key=key,
        )
        assert status == 200
        assert json.loads(raw)["choices"][0]["message"]["content"] == "hi there"
        assert upstream.requests[-1]["path"] == "/v1/completions"
        event = _events(data_dir)[0]
        assert event["prompt_hash"] == hashlib.sha256(b"first prompt").hexdigest()
    finally:
        server.shutdown()
        server.server_close()


def test_streaming_passthrough_bills_final_usage(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        key = _key(data_dir)
        status, raw, headers = _post(
            f"{base}/v1/chat/completions",
            _chat("secret words", max_tokens=15, stream=True),
            key=key,
        )
        assert status == 200
        assert headers["Content-Type"] == "text/event-stream"
        assert headers["Cache-Control"] == "no-cache"
        text = raw.decode()
        assert text.rstrip().endswith("data: [DONE]")
        assert "hello " in text and "world" in text
        assert upstream.requests[-1]["body"]["stream"] is True
        event = _events(data_dir)[0]
        assert event["prompt_tokens"] == 1
        assert event["completion_tokens"] == 15
        assert event["usage_estimated"] is False
        assert event["cost_usd"] == pytest.approx(cost("gpt-x", 1, 15))
        assert event["served"] == "upstream"
        assert event["status"] == 200
    finally:
        server.shutdown()
        server.server_close()


def test_streaming_without_usage_estimates_tokens(tmp_path, upstream):
    upstream.mode = "no_usage"
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        key = _key(data_dir)
        status, raw, _ = _post(
            f"{base}/v1/chat/completions",
            _chat("secret words", max_tokens=10, stream=True),
            key=key,
        )
        assert status == 200
        assert raw.decode().rstrip().endswith("data: [DONE]")
        event = _events(data_dir)[0]
        assert event["usage_estimated"] is True
        assert event["prompt_tokens"] == estimate_tokens("secret words")
        assert event["completion_tokens"] == estimate_tokens("hello world")
    finally:
        server.shutdown()
        server.server_close()


def test_client_disconnect_sets_flag(tmp_path, upstream):
    upstream.mode = "slow"
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        key = _key(data_dir)
        payload = json.dumps(_chat("secret words", max_tokens=10, stream=True)).encode()
        port = int(base.rsplit(":", 1)[1])
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        request = (
            "POST /v1/chat/completions HTTP/1.0\r\n"
            "Host: 127.0.0.1\r\n"
            f"Authorization: Bearer {key}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(payload)}\r\n\r\n"
        ).encode()
        sock.sendall(request + payload)
        received = b""
        while received.count(b"data: ") < 3:
            chunk = sock.recv(4096)
            assert chunk
            received += chunk
        sock.close()

        deadline = time.monotonic() + 5
        events = []
        while time.monotonic() < deadline:
            events = _events(data_dir)
            if events:
                break
            time.sleep(0.05)
        assert len(events) == 1
        assert events[0]["client_disconnected"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_budget_lowers_max_tokens_then_refuses(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base, daily_budget_usd=0.005)
    try:
        key = _key(data_dir)
        body = _chat("hi", max_tokens=4000)
        status, _, _ = _post(f"{base}/v1/chat/completions", body, key=key)
        assert status == 200
        assert upstream.requests[-1]["body"]["max_tokens"] == 4000

        status, _, _ = _post(f"{base}/v1/chat/completions", body, key=key)
        assert status == 200
        lowered = upstream.requests[-1]["body"]["max_tokens"]
        assert 0 < lowered < 4000

        count = len(upstream.requests)
        status, raw, _ = _post(f"{base}/v1/chat/completions", body, key=key)
        assert status == 429
        assert json.loads(raw)["error"]["type"] == "meterkeep_budget_exceeded"
        assert len(upstream.requests) == count

        events = _events(data_dir)
        assert events[-1]["status"] == 429
        assert events[-1]["served"] == "refused"
        assert events[-1]["error_type"] == "meterkeep_budget_exceeded"
        assert events[-1]["cost_usd"] == 0
        assert events[-1]["upstream_status"] is None
        assert sum(event["cost_usd"] for event in events) <= 0.005 + 1e-9

        mock_status, _, _ = _post(
            f"{base}/v1/chat/completions",
            {"model": "mock/small", "messages": [{"role": "user", "content": "hi"}]},
            key=key,
        )
        assert mock_status == 200
    finally:
        server.shutdown()
        server.server_close()


def test_concurrent_budget_never_settles_above_cap(tmp_path, upstream):
    upstream.mode = "slow"
    server, base, data_dir = _start(tmp_path, upstream.base, daily_budget_usd=0.005)
    try:
        key = _key(data_dir)
        body = _chat("hi", max_tokens=4000)
        with ThreadPoolExecutor(max_workers=10) as pool:
            statuses = list(
                pool.map(
                    lambda _i: _post(f"{base}/v1/chat/completions", body, key=key)[0],
                    range(10),
                )
            )
        assert 200 in statuses
        assert 429 in statuses
        events = _events(data_dir)
        assert len(events) == 10
        assert sum(event["cost_usd"] for event in events) <= 0.005 + 1e-9
    finally:
        server.shutdown()
        server.server_close()


def test_trusted_peer_headers_and_cidr(tmp_path, upstream):
    server, base, data_dir = _start(
        tmp_path,
        upstream.base,
        upstream="mock",
        trusted_peer=["127.0.0.0/8"],
        sim_clock=True,
    )
    try:
        key = _key(data_dir)
        headers = {
            "X-Meterkeep-End-User-IP": "203.0.113.5, 198.51.100.7",
            "X-Meterkeep-Country": "br",
            "X-Meterkeep-Sim-Time": "2026-12-01T09:00:00Z",
            "X-Meterkeep-End-User-Agent": "curl/8.0",
        }
        status, _, _ = _post(
            f"{base}/v1/chat/completions",
            {"model": "mock/small", "messages": [{"role": "user", "content": "hi"}]},
            key=key,
            headers=headers,
        )
        assert status == 200
        event = _events(data_dir)[0]
        assert event["ts"] == "2026-12-01T09:00:00+00:00"
        assert event["network"] == "198.51.100.0/24"
        assert event["country"] == "BR"
        assert event["ua_family"] == "curl"
        assert event["header_order"] == ""
    finally:
        server.shutdown()
        server.server_close()


def test_untrusted_peer_cannot_spoof_identity_or_time(tmp_path, upstream):
    server, base, data_dir = _start(
        tmp_path,
        upstream.base,
        upstream="mock",
        trusted_peer=[],
        sim_clock=True,
    )
    try:
        key = _key(data_dir)
        headers = {
            "X-Meterkeep-End-User-IP": "203.0.113.5",
            "X-Meterkeep-Country": "br",
            "X-Meterkeep-Sim-Time": "2026-12-01T09:00:00Z",
            "X-Meterkeep-End-User-Agent": "curl/8.0",
        }
        before = datetime.now(UTC)
        status, _, _ = _post(
            f"{base}/v1/chat/completions",
            {"model": "mock/small", "messages": [{"role": "user", "content": "hi"}]},
            key=key,
            headers=headers,
        )
        assert status == 200
        event = _events(data_dir)[0]
        assert event["ts"] != "2026-12-01T09:00:00+00:00"
        ts = datetime.fromisoformat(event["ts"])
        assert abs((ts - before).total_seconds()) < 10
        assert event["network"] == "127.0.0.0/24"
        assert event["country"] == "??"
        assert len(event["header_order"]) == 12
    finally:
        server.shutdown()
        server.server_close()


def test_auth_healthz_unknown_path_and_models(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        key = _key(data_dir)
        status, raw, _ = _post(f"{base}/v1/chat/completions", _chat(), key="mk_bogus")
        assert status == 401
        assert json.loads(raw)["error"]["type"] == "invalid_api_key"
        assert _events(data_dir) == []

        status, raw, _ = _get(f"{base}/healthz")
        assert status == 200
        assert json.loads(raw) == {"status": "ok"}

        status, raw, _ = _get(f"{base}/nope")
        assert status == 404
        error = json.loads(raw)["error"]
        assert "message" in error and "type" in error

        status, raw, _ = _post(f"{base}/healthz", {})
        assert status == 405
        error = json.loads(raw)["error"]
        assert "message" in error and "type" in error

        status, _, _ = _get(f"{base}/v1/chat/completions", key=key)
        assert status == 405

        status, _, _ = _get(f"{base}/v1/models")
        assert status == 401

        status, raw, _ = _get(f"{base}/v1/models", key=key)
        assert status == 200
        data = json.loads(raw)
        assert data["object"] == "list"
        ids = [item["id"] for item in data["data"]]
        assert "mock/small" in ids
        assert _events(data_dir) == []
    finally:
        server.shutdown()
        server.server_close()


def test_upstream_400_passthrough_and_missing_key(tmp_path, upstream):
    upstream.mode = "error400"
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        key = _key(data_dir)
        status, raw, _ = _post(f"{base}/v1/chat/completions", _chat(), key=key)
        assert status == 400
        assert "bad request" in raw.decode()
        event = _events(data_dir)[0]
        assert event["status"] == 400
        assert event["upstream_status"] == 400
        assert event["prompt_tokens"] == 0
        assert event["completion_tokens"] == 0
        assert event["cost_usd"] == 0
        assert event["served"] == "upstream"
    finally:
        server.shutdown()
        server.server_close()

    upstream.requests.clear()
    server, base, data_dir = _start(
        tmp_path / "missing", upstream.base, fireworks_api_key=None
    )
    try:
        key = _key(data_dir)
        status, raw, _ = _post(f"{base}/v1/chat/completions", _chat(), key=key)
        assert status == 502
        assert json.loads(raw)["error"]["type"] == "meterkeep_upstream_error"
        assert upstream.requests == []
        event = _events(data_dir)[0]
        assert event["status"] == 502
        assert event["upstream_status"] is None
        assert event["served"] == "refused"
        assert event["error_type"] == "meterkeep_upstream_error"
        assert event["cost_usd"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_mock_models_and_validation_error(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base, fireworks_api_key=None)
    try:
        key = _key(data_dir)
        body = {"model": "mock/small", "messages": [{"role": "user", "content": "hi"}]}
        status, raw, _ = _post(f"{base}/v1/chat/completions", body, key=key)
        assert status == 200
        assert json.loads(raw)["model"] == "mock/small"
        assert upstream.requests == []
        event = _events(data_dir)[-1]
        assert event["served"] == "mock"
        assert event["simulated"] is True
        assert event["cost_usd"] > 0
        assert event["upstream_status"] == 200
        assert event["status"] == 200

        status, raw, _ = _post(
            f"{base}/v1/chat/completions", dict(body, stream=True), key=key
        )
        assert status == 200
        assert raw.decode().rstrip().endswith("data: [DONE]")
        event = _events(data_dir)[-1]
        assert event["served"] == "mock"
        assert event["simulated"] is True

        status, raw, _ = _post(
            f"{base}/v1/chat/completions", dict(body, temperature=5), key=key
        )
        assert status == 400
        assert json.loads(raw)["error"]["type"] == "invalid_request_error"
        event = _events(data_dir)[-1]
        assert event["status"] == 400
        assert event["upstream_status"] == 400
    finally:
        server.shutdown()
        server.server_close()


def test_no_prompt_or_api_key_in_events_or_stderr(tmp_path, upstream, capsys):
    server, base, data_dir = _start(
        tmp_path, upstream.base, fireworks_api_key="fw-secret-value-123"
    )
    try:
        key = _key(data_dir)
        status, _, _ = _post(
            f"{base}/v1/chat/completions", _chat("secret words", max_tokens=5), key=key
        )
        assert status == 200
        status, _, _ = _post(
            f"{base}/v1/chat/completions",
            {
                "model": "mock/small",
                "messages": [{"role": "user", "content": "secret words"}],
            },
            key=key,
        )
        assert status == 200
        stderr = capsys.readouterr().err
        event_text = (data_dir / "events.jsonl").read_text()
        for secret in ("secret words", "fw-secret-value-123", key):
            assert secret not in event_text
            assert secret not in stderr
        assert "POST /v1/chat/completions 200" in stderr
    finally:
        server.shutdown()
        server.server_close()


def test_body_limits_and_bad_json(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        key = _key(data_dir)
        port = int(base.rsplit(":", 1)[1])

        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        sock.sendall(
            (
                "POST /v1/chat/completions HTTP/1.0\r\n"
                "Host: 127.0.0.1\r\n"
                f"Authorization: Bearer {key}\r\n\r\n"
            ).encode()
        )
        response = sock.recv(4096)
        sock.close()
        assert response.startswith(b"HTTP/1.0 411")

        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        sock.sendall(
            (
                "POST /v1/chat/completions HTTP/1.0\r\n"
                "Host: 127.0.0.1\r\n"
                f"Authorization: Bearer {key}\r\n"
                f"Content-Length: {1_100_000}\r\n\r\n"
            ).encode()
        )
        response = sock.recv(4096)
        sock.close()
        assert response.startswith(b"HTTP/1.0 413")

        request = urllib.request.Request(
            f"{base}/v1/chat/completions",
            data=b"{not json",
            method="POST",
        )
        request.add_header("Authorization", f"Bearer {key}")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(request, timeout=10)
        assert exc.value.code == 400
        assert json.loads(exc.value.read())["error"]["type"] == "invalid_request_error"
    finally:
        server.shutdown()
        server.server_close()


def test_budget_day_uses_wall_clock_with_sim_time(tmp_path, upstream):
    server, base, data_dir = _start(
        tmp_path, upstream.base, daily_budget_usd=0.005, sim_clock=True
    )
    try:
        key = _key(data_dir)
        body = _chat("hi", max_tokens=4000)
        status, _, _ = _post(
            f"{base}/v1/chat/completions",
            body,
            key=key,
            headers={"X-Meterkeep-Sim-Time": "2026-12-01T09:00:00Z"},
        )
        assert status == 200
        assert upstream.requests[-1]["body"]["max_tokens"] == 4000

        status, _, _ = _post(
            f"{base}/v1/chat/completions",
            body,
            key=key,
            headers={"X-Meterkeep-Sim-Time": "2026-12-05T09:00:00Z"},
        )
        assert status == 200
        lowered = upstream.requests[-1]["body"]["max_tokens"]
        assert 0 < lowered < 4000

        count = len(upstream.requests)
        status, raw, _ = _post(
            f"{base}/v1/chat/completions",
            body,
            key=key,
            headers={"X-Meterkeep-Sim-Time": "2026-12-09T09:00:00Z"},
        )
        assert status == 429
        assert json.loads(raw)["error"]["type"] == "meterkeep_budget_exceeded"
        assert len(upstream.requests) == count
    finally:
        server.shutdown()
        server.server_close()


def test_budget_survives_restart(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base, daily_budget_usd=0.005)
    try:
        key = _key(data_dir)
        body = _chat("hi", max_tokens=4000)
        statuses = [
            _post(f"{base}/v1/chat/completions", body, key=key)[0] for _ in range(3)
        ]
        assert statuses[-1] == 429
    finally:
        server.shutdown()
        server.server_close()

    server, base, _ = _start(tmp_path, upstream.base, daily_budget_usd=0.005)
    try:
        count = len(upstream.requests)
        status, raw, _ = _post(f"{base}/v1/chat/completions", body, key=key)
        assert status == 429
        assert json.loads(raw)["error"]["type"] == "meterkeep_budget_exceeded"
        assert len(upstream.requests) == count
    finally:
        server.shutdown()
        server.server_close()
