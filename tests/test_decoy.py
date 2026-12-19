import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from meterkeep.config import Config
from meterkeep.gateway import make_server
from meterkeep.pricing import cost
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
UA = "python-requests/2.31"


class FakeUpstream:
    def __init__(self):
        self.requests = []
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
                max_tokens = body.get("max_tokens")
                if max_tokens is None:
                    max_tokens = 4000
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    chunks = [
                        {
                            "model": body.get("model"),
                            "choices": [{"delta": {"content": "hello "}}],
                        },
                        {
                            "model": body.get("model"),
                            "choices": [{"delta": {"content": "world"}}],
                        },
                        {
                            "model": body.get("model"),
                            "choices": [],
                            "usage": {
                                "prompt_tokens": 1,
                                "completion_tokens": max_tokens,
                                "total_tokens": 1 + max_tokens,
                            },
                        },
                    ]
                    for chunk in chunks:
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    return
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
        "admin_token": "devtoken",
        "fireworks_api_key": "fw-secret-key",
        "upstream": "fireworks",
        "mode": "enforce",
        "sim_clock": True,
        "containment": "silent",
        "free_quota": 100,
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


def _call(method, url, body=None, token=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return (
                response.status,
                response.read(),
                {k.lower(): v for k, v in response.headers.items()},
            )
    except urllib.error.HTTPError as error:
        return (
            error.code,
            error.read(),
            {k.lower(): v for k, v in error.headers.items()},
        )


def _create(base, account, device_id=None, ts=T0):
    payload = {"account": account, "plan": "free"}
    if device_id is not None:
        payload["device_id"] = device_id
    status, raw, _ = _call(
        "POST",
        f"{base}/admin/keys",
        body=payload,
        token="devtoken",
        headers={"X-Meterkeep-Sim-Time": ts.isoformat()},
    )
    assert status == 200
    return json.loads(raw)["key"]


def _send(base, key, ts, body, ip="203.0.113.10", country="US", ua=UA):
    headers = {
        "X-Meterkeep-Sim-Time": ts.isoformat(),
        "X-Meterkeep-End-User-IP": ip,
        "X-Meterkeep-Country": country,
        "X-Meterkeep-End-User-Agent": ua,
    }
    return _call(
        "POST", f"{base}/v1/chat/completions", body=body, token=key, headers=headers
    )


def _chat(model="mock/small", max_tokens=120, stream=False):
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": "hi"}],
    }
    if stream:
        body["stream"] = True
    return body


def _confirmed_farm(base):
    """Three free accounts sharing a device id each use half their quota, so
    the group becomes a farm and the next request is a confirmed refusal."""
    keys = []
    for index in range(3):
        account = f"farm-{index}"
        key = _create(base, account, device_id="dev-farm")
        status, _, _ = _send(base, key, T0 + timedelta(minutes=1), _chat())
        assert status == 200
        keys.append(key)
    return keys


def _events(data_dir):
    return Store(data_dir).read("events")


def test_confirmed_farm_gets_silent_decoy_without_upstream(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        keys = _confirmed_farm(base)
        clean = _create(base, "clean", device_id="dev-clean")
        status, _, normal_headers = _send(
            base, clean, T0 + timedelta(minutes=2), _chat("mock/small", 10)
        )
        assert status == 200
        status, _, normal_stream_headers = _send(
            base, clean, T0 + timedelta(minutes=2), _chat("mock/small", 10, stream=True)
        )
        assert status == 200
        assert upstream.requests == []

        sent_at = T0 + timedelta(minutes=2)
        status, raw, headers = _send(base, keys[0], sent_at, _chat("gpt-x", 100))
        assert status == 200
        assert set(headers) == set(normal_headers)
        body = json.loads(raw)
        assert body["model"] == "gpt-x"
        assert body["choices"][0]["message"]["content"]
        assert body["usage"]["completion_tokens"] == 48
        assert "meterkeep" not in raw.decode().lower()
        assert not any(
            "meterkeep" in name or "meterkeep" in value.lower()
            for name, value in headers.items()
        )

        status, raw, headers = _send(
            base, keys[0], sent_at, _chat("gpt-x", 100, stream=True)
        )
        assert status == 200
        assert set(headers) == set(normal_stream_headers)
        assert headers["content-type"] == "text/event-stream"
        assert "meterkeep" not in raw.decode().lower()
        chunks = [
            line[len("data: ") :]
            for line in raw.decode().splitlines()
            if line.startswith("data: ") and line != "data: [DONE]"
        ]
        assert chunks
        for payload in chunks:
            assert json.loads(payload)["model"] == "gpt-x"
        assert raw.decode().rstrip().endswith("data: [DONE]")
        assert upstream.requests == []

        events = _events(data_dir)
        decoys = [event for event in events if event["served"] == "decoy"]
        assert len(decoys) == 2
        for event in decoys:
            assert event["decision"] == "challenge"
            assert event["status"] == 200
            assert event["upstream_status"] == 200
            assert event["cost_usd"] == 0
            assert event["avoided_usd"] > 0
            assert event["simulated"] is False
            assert event["probe"] is False

        status, raw, _ = _call("GET", f"{base}/admin/accounts/farm-0", token="devtoken")
        assert status == 200
        assert json.loads(raw)["decoys"] == 2

        status, raw, _ = _call("GET", f"{base}/dashboard/data.json", token="devtoken")
        assert status == 200
        containment = json.loads(raw)["containment"]
        assert containment["mode"] == "silent"
        assert containment["decoys"] == 2
        assert containment["avoided_usd"] > 0
        assert containment["accounts"] == 1
    finally:
        server.shutdown()
        server.server_close()


def test_decoy_model_goes_upstream_and_rewrites_model(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base, decoy_model="decoy-cheap")
    try:
        keys = _confirmed_farm(base)
        sent_at = T0 + timedelta(minutes=2)

        status, raw, _ = _send(base, keys[0], sent_at, _chat("gpt-x", 100))
        assert status == 200
        assert json.loads(raw)["model"] == "gpt-x"
        sent = upstream.requests[-1]["body"]
        assert sent["model"] == "decoy-cheap"
        assert sent["max_tokens"] <= 48
        event = _events(data_dir)[-1]
        assert event["served"] == "decoy"
        assert event["cost_usd"] == pytest.approx(cost("decoy-cheap", 1, 48))
        assert event["simulated"] is False
        assert event["avoided_usd"] > 0
        assert event["upstream_status"] == 200

        status, raw, headers = _send(
            base, keys[0], sent_at, _chat("gpt-x", 100, stream=True)
        )
        assert status == 200
        assert headers["content-type"] == "text/event-stream"
        sent = upstream.requests[-1]["body"]
        assert sent["model"] == "decoy-cheap"
        assert sent["max_tokens"] <= 48
        chunks = [
            json.loads(line[len("data: ") :])
            for line in raw.decode().splitlines()
            if line.startswith("data: ") and line != "data: [DONE]"
        ]
        assert chunks
        for chunk in chunks:
            assert chunk["model"] == "gpt-x"
        assert raw.decode().rstrip().endswith("data: [DONE]")
        event = _events(data_dir)[-1]
        assert event["served"] == "decoy"
        assert event["cost_usd"] > 0
    finally:
        server.shutdown()
        server.server_close()


def test_decoy_model_falls_back_to_mock_on_budget_refusal(tmp_path, upstream):
    server, base, data_dir = _start(
        tmp_path,
        upstream.base,
        decoy_model="decoy-cheap",
        daily_budget_usd=0.0,
    )
    try:
        keys = _confirmed_farm(base)
        status, raw, _ = _send(
            base, keys[0], T0 + timedelta(minutes=2), _chat("mock/small", 100)
        )
        assert status == 200
        assert json.loads(raw)["model"] == "mock/small"
        assert upstream.requests == []
        event = _events(data_dir)[-1]
        assert event["served"] == "decoy"
        assert event["cost_usd"] == 0
        assert event["simulated"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_decoy_model_falls_back_to_mock_when_upstream_unavailable(tmp_path, upstream):
    server, base, data_dir = _start(
        tmp_path,
        upstream.base,
        decoy_model="decoy-cheap",
        fireworks_api_key=None,
    )
    try:
        keys = _confirmed_farm(base)
        status, raw, _ = _send(
            base, keys[0], T0 + timedelta(minutes=2), _chat("gpt-x", 100)
        )
        assert status == 200
        assert json.loads(raw)["model"] == "gpt-x"
        assert upstream.requests == []
        event = _events(data_dir)[-1]
        assert event["served"] == "decoy"
        assert event["cost_usd"] == 0
        assert event["simulated"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_decoy_invalid_body_matches_working_key_400(tmp_path, upstream):
    server, base, data_dir = _start(tmp_path, upstream.base)
    try:
        farm_keys = _confirmed_farm(base)
        clean_key = _create(base, "clean", device_id="dev-clean")
        status, raw, _ = _call(
            "POST",
            f"{base}/admin/keys",
            body={"canary": True, "label": "test"},
            token="devtoken",
            headers={"X-Meterkeep-Sim-Time": T0.isoformat()},
        )
        assert status == 200
        canary_payload = json.loads(raw)
        canary_key = canary_payload["key"]

        invalid = {"model": "mock/small"}
        sent_at = T0 + timedelta(minutes=2)
        clean_status, clean_raw, _ = _send(base, clean_key, sent_at, invalid)
        assert clean_status == 400
        for key in (canary_key, farm_keys[0]):
            status, raw, _ = _send(base, key, sent_at, invalid)
            assert status == 400
            assert raw == clean_raw
        assert upstream.requests == []

        events = _events(data_dir)
        canary_id = f"canary-{canary_payload['key_id']}"
        canary_events = [event for event in events if event["account_id"] == canary_id]
        assert len(canary_events) == 1
        assert canary_events[0]["served"] == "decoy"
        assert canary_events[0]["status"] == 400
        assert canary_events[0]["cost_usd"] == 0
        assert len(Store(data_dir).read("canary")) == 1

        farm_event = events[-1]
        assert farm_event["account_id"] == "farm-0"
        assert farm_event["served"] == "decoy"
        assert farm_event["status"] == 400
        assert farm_event["cost_usd"] == 0
    finally:
        server.shutdown()
        server.server_close()
