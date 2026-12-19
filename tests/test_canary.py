import json
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from meterkeep.config import Config
from meterkeep.gateway import make_server
from meterkeep.keys import KeyStore
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
OFFICE_IP = "203.0.113.10"
ARMED_IP = "198.51.100.10"
UA = "python-requests/2.31"
OPENAI_UA = "OpenAI/Python 1.30.0"
LABEL = "github:example/sdk-samples .env.example"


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
                upstream.requests.append({"path": self.path, "body": body})
                max_tokens = body.get("max_tokens") or 4000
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


class WebhookServer:
    def __init__(self, delay=0.0):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if self.server.delay:
                    time.sleep(self.server.delay)
                outer.posts.append(json.loads(body))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.posts = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.delay = delay
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"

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
        "upstream": "mock",
        "mode": "enforce",
        "sim_clock": True,
        "containment": "silent",
        "free_quota": 20000,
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


def _create_canary(base, label=LABEL, ts=T0):
    status, raw, _ = _call(
        "POST",
        f"{base}/admin/keys",
        body={"canary": True, "label": label},
        token="devtoken",
        headers={"X-Meterkeep-Sim-Time": ts.isoformat()},
    )
    assert status == 200
    payload = json.loads(raw)
    return payload["key"], payload["key_id"]


def _create_account(base, account, plan="paid", ts=T0):
    status, raw, _ = _call(
        "POST",
        f"{base}/admin/keys",
        body={"account": account, "plan": plan},
        token="devtoken",
        headers={"X-Meterkeep-Sim-Time": ts.isoformat()},
    )
    assert status == 200
    return json.loads(raw)["key"]


def _send(base, key, ts, body, ip=ARMED_IP, country="NL", ua=UA):
    headers = {
        "X-Meterkeep-Sim-Time": ts.isoformat(),
        "X-Meterkeep-End-User-IP": ip,
        "X-Meterkeep-Country": country,
        "X-Meterkeep-End-User-Agent": ua,
    }
    return _call(
        "POST", f"{base}/v1/chat/completions", body=body, token=key, headers=headers
    )


def _chat(model="mock/small", max_tokens=100, stream=False):
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": "hi"}],
    }
    if stream:
        body["stream"] = True
    return body


def _events(data_dir):
    return Store(data_dir).read("events")


def _trips(data_dir):
    return Store(data_dir).read("canary")


@pytest.mark.parametrize("mode", ["shadow", "enforce"])
def test_canary_key_gets_decoys_and_models_without_upstream(tmp_path, upstream, mode):
    server, base, data_dir = _start(
        tmp_path,
        upstream.base,
        mode=mode,
        upstream="fireworks",
        fireworks_api_key="fw-secret-key",
    )
    try:
        key, key_id = _create_canary(base)
        status, raw, headers = _send(base, key, T0, _chat("gpt-x", 100))
        assert status == 200
        body = json.loads(raw)
        assert body["model"] == "gpt-x"
        assert body["choices"][0]["message"]["content"]
        assert "meterkeep" not in raw.decode().lower()
        assert not any(
            "meterkeep" in name or "meterkeep" in value.lower()
            for name, value in headers.items()
        )

        status, raw, headers = _send(
            base, key, T0 + timedelta(minutes=1), _chat("gpt-x", 100, stream=True)
        )
        assert status == 200
        assert headers["content-type"] == "text/event-stream"
        assert "meterkeep" not in raw.decode().lower()
        chunks = [
            json.loads(line[len("data: ") :])
            for line in raw.decode().splitlines()
            if line.startswith("data: ") and line != "data: [DONE]"
        ]
        assert chunks
        for chunk in chunks:
            assert chunk["model"] == "gpt-x"
        assert raw.decode().rstrip().endswith("data: [DONE]")

        status, raw, _ = _call(
            "GET",
            f"{base}/v1/models",
            token=key,
            headers={
                "X-Meterkeep-Sim-Time": (T0 + timedelta(minutes=2)).isoformat(),
                "X-Meterkeep-End-User-IP": ARMED_IP,
                "X-Meterkeep-End-User-Agent": UA,
            },
        )
        assert status == 200
        assert any(model["id"] == "mock/small" for model in json.loads(raw)["data"])
        assert upstream.requests == []

        events = _events(data_dir)
        assert len(events) == 2
        for event in events:
            assert event["served"] == "decoy"
            assert event["decision"] == "block"
            assert event["signals"] == ["canary_key"]
            assert event["status"] == 200
            assert event["cost_usd"] == 0
            assert event["avoided_usd"] > 0
            assert event["account_id"] == f"canary-{key_id}"
            assert event["probe"] is False

        trips = _trips(data_dir)
        assert len(trips) == 3
        first = trips[0]
        assert first["key_id"] == key_id
        assert first["label"] == LABEL
        assert first["network"] == "198.51.100.0/24"
        assert first["country"] == "NL"
        assert first["ua_family"] == "python-requests"
        assert "header_order" in first
        assert first["model"] == "gpt-x"
        assert len(first["prompt_hash"]) == 64
        raw_text = (data_dir / "canary.jsonl").read_text()
        assert key not in raw_text
        assert ARMED_IP not in raw_text
    finally:
        server.shutdown()
        server.server_close()


def test_canary_webhook_once_per_network_and_never_blocks_request(tmp_path):
    webhook = WebhookServer()
    server, base, _ = _start(
        tmp_path, "http://127.0.0.1:1/unused", alert_webhook=webhook.url
    )
    try:
        key, key_id = _create_canary(base)
        status, _, _ = _send(base, key, T0, _chat())
        assert status == 200
        status, _, _ = _send(base, key, T0 + timedelta(minutes=1), _chat())
        assert status == 200
        deadline = time.monotonic() + 3
        while not webhook.posts and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(webhook.posts) == 1
        post = webhook.posts[0]
        assert post["type"] == "canary_tripped"
        assert post["label"] == LABEL
        assert post["key_id"] == key_id
        assert post["network"] == "198.51.100.0/24"
        assert post["country"] == "NL"
        assert post["ua_family"] == "python-requests"
        assert post["ts"] == T0.isoformat()
        assert key not in json.dumps(post)

        status, _, _ = _send(
            base, key, T0 + timedelta(minutes=2), _chat(), ip="203.0.113.20"
        )
        assert status == 200
        deadline = time.monotonic() + 3
        while len(webhook.posts) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(webhook.posts) == 2
        time.sleep(0.2)
        assert len(webhook.posts) == 2
    finally:
        server.shutdown()
        server.server_close()
        webhook.close()


def test_canary_request_does_not_wait_for_slow_webhook(tmp_path):
    webhook = WebhookServer(delay=1.5)
    server, base, _ = _start(
        tmp_path, "http://127.0.0.1:1/unused", alert_webhook=webhook.url
    )
    try:
        key, _ = _create_canary(base)
        started = time.monotonic()
        status, _, _ = _send(base, key, T0, _chat())
        elapsed = time.monotonic() - started
        assert status == 200
        assert elapsed < 1.0
    finally:
        server.shutdown()
        server.server_close()
        webhook.close()


def test_real_key_blocked_and_quarantined_from_armed_network(tmp_path):
    server, base, data_dir = _start(tmp_path, "http://127.0.0.1:1/unused")
    try:
        canary_key, _ = _create_canary(base)
        status, _, _ = _send(base, canary_key, T0 + timedelta(minutes=10), _chat())
        assert status == 200

        dev_key = _create_account(base, "dev", plan="paid")
        status, _, _ = _send(
            base,
            dev_key,
            T0 + timedelta(hours=1),
            _chat(),
            ip=OFFICE_IP,
            country="US",
            ua=OPENAI_UA,
        )
        assert status == 200

        hit_at = T0 + timedelta(hours=73)
        status, _, _ = _send(base, dev_key, hit_at, _chat("mock/large", 2000))
        assert status == 200
        event = _events(data_dir)[-1]
        assert event["off_home"] is True
        assert event["decision"] == "block"
        assert "canary_match" in event["signals"]
        assert event["served"] == "decoy"

        status, raw, _ = _call("GET", f"{base}/admin/accounts/dev", token="devtoken")
        view = json.loads(raw)
        key_view = view["keys"][0]
        assert (
            key_view["quarantined_until"] == (hit_at + timedelta(hours=24)).isoformat()
        )
        assert key_view["first_offhome"]["decision"] == "block"
        assert "canary_match" in key_view["first_offhome"]["signals"]

        status, _, _ = _send(
            base,
            dev_key,
            hit_at + timedelta(hours=1),
            _chat(),
            ip=OFFICE_IP,
            country="US",
            ua=UA,
        )
        assert status == 200
        assert _events(data_dir)[-1]["decision"] == "allow"

        other_key = _create_account(base, "other", plan="paid")
        status, _, _ = _send(base, other_key, T0 + timedelta(hours=1), _chat())
        assert status == 200
        status, _, _ = _send(base, other_key, hit_at, _chat())
        assert status == 200
        assert _events(data_dir)[-1]["decision"] == "allow"
        status, raw, _ = _call("GET", f"{base}/admin/accounts/other", token="devtoken")
        assert json.loads(raw)["max_decision"] == "allow"
    finally:
        server.shutdown()
        server.server_close()


def test_arming_expires_seven_days_after_last_trip(tmp_path):
    server, base, data_dir = _start(tmp_path, "http://127.0.0.1:1/unused")
    try:
        canary_key, _ = _create_canary(base)
        status, _, _ = _send(base, canary_key, T0, _chat())
        assert status == 200
        status, _, _ = _send(base, canary_key, T0 + timedelta(days=2), _chat())
        assert status == 200

        dev_key = _create_account(base, "dev", plan="paid")
        status, _, _ = _send(
            base,
            dev_key,
            T0 + timedelta(hours=1),
            _chat(),
            ip=OFFICE_IP,
            country="US",
            ua=OPENAI_UA,
        )
        assert status == 200

        within = T0 + timedelta(days=8)
        status, _, _ = _send(base, dev_key, within, _chat("mock/small", 10))
        assert status == 200
        assert "canary_match" in _events(data_dir)[-1]["signals"]

        expired = T0 + timedelta(days=9, hours=1)
        status, _, _ = _send(base, dev_key, expired, _chat("mock/small", 10))
        assert status == 200
        event = _events(data_dir)[-1]
        assert "canary_match" not in event["signals"]
        assert event["decision"] == "allow"
    finally:
        server.shutdown()
        server.server_close()


def test_canary_accounts_excluded_from_groups_relays_and_top_accounts(tmp_path):
    server, base, _ = _start(tmp_path, "http://127.0.0.1:1/unused")
    try:
        canary_key, key_id = _create_canary(base)
        for hour in (1, 2, 3):
            status, _, _ = _send(
                base,
                canary_key,
                T0 + timedelta(hours=hour),
                _chat(),
                ip=ARMED_IP,
                ua="python-httpx/0.27.0",
            )
            assert status == 200

        keys = []
        for index in range(4):
            key = _create_account(base, f"user-{index}", plan="free")
            keys.append(key)
            for hour in range(19):
                status, _, _ = _send(
                    base,
                    key,
                    T0 + timedelta(hours=hour),
                    _chat("mock/small", 10),
                    ip=ARMED_IP,
                    ua="python-httpx/0.27.0",
                )
                assert status == 200

        for index in range(4):
            status, raw, _ = _call(
                "GET", f"{base}/admin/accounts/user-{index}", token="devtoken"
            )
            view = json.loads(raw)
            assert view["max_decision"] == "allow"
            assert "relay" not in view["signals"]

        status, raw, _ = _call(
            "GET", f"{base}/admin/accounts/canary-{key_id}", token="devtoken"
        )
        if status == 200:
            assert json.loads(raw)["group"] is None

        status, raw, _ = _call("GET", f"{base}/dashboard/data.json", token="devtoken")
        data = json.loads(raw)
        assert all(
            not entry["account_id"].startswith("canary-")
            for entry in data["top_accounts"]
        )
        assert all(
            not group["group_id"].startswith("g:canary-") for group in data["groups"]
        )
    finally:
        server.shutdown()
        server.server_close()


def test_admin_canaries_and_dashboard_panel(tmp_path):
    server, base, _ = _start(tmp_path, "http://127.0.0.1:1/unused")
    try:
        canary_key, key_id = _create_canary(base, label=LABEL)
        _create_canary(base, label="docs/key.txt")
        status, raw, _ = _call("GET", f"{base}/admin/canaries")
        assert status == 401

        status, _, _ = _send(base, canary_key, T0, _chat())
        assert status == 200
        status, _, _ = _send(
            base,
            canary_key,
            T0 + timedelta(minutes=5),
            _chat(),
            ip="203.0.113.20",
            country="DE",
        )
        assert status == 200

        dev_key = _create_account(base, "dev", plan="paid")
        status, _, _ = _send(
            base,
            dev_key,
            T0 + timedelta(hours=1),
            _chat(),
            ip=OFFICE_IP,
            country="US",
            ua=OPENAI_UA,
        )
        assert status == 200
        status, _, _ = _send(
            base, dev_key, T0 + timedelta(hours=73), _chat("mock/large", 2000)
        )
        assert status == 200

        status, raw, _ = _call("GET", f"{base}/admin/canaries", token="devtoken")
        assert status == 200
        canaries = json.loads(raw)
        assert len(canaries) == 2
        entry = next(item for item in canaries if item["key_id"] == key_id)
        assert entry["label"] == LABEL
        assert entry["trips"] == 2
        assert entry["first_trip"] == T0.isoformat()
        assert entry["last_trip"] == (T0 + timedelta(minutes=5)).isoformat()
        assert entry["network"] == "203.0.113.0/24"
        assert entry["country"] == "DE"
        assert entry["ua_family"] == "python-requests"
        assert entry["armed_until"] == (T0 + timedelta(minutes=5, days=7)).isoformat()
        assert entry["real_keys_hit"] == 1
        other = next(item for item in canaries if item["key_id"] != key_id)
        assert other["label"] == "docs/key.txt"
        assert other["trips"] == 0
        assert other["first_trip"] is None
        assert other["last_trip"] is None
        assert other["armed_until"] is None
        assert other["real_keys_hit"] == 0

        status, raw, _ = _call("GET", f"{base}/dashboard/data.json", token="devtoken")
        assert json.loads(raw)["canaries"] == canaries
        status, page, _ = _call("GET", f"{base}/dashboard", token="devtoken")
        source = page.decode()
        assert "Canary tripwires" in source
        assert "innerHTML" not in source
    finally:
        server.shutdown()
        server.server_close()


def test_canary_key_store_records_fields(tmp_path):
    data_dir = tmp_path / "data"
    keys = KeyStore(Store(data_dir))
    raw = keys.create_canary(LABEL, created_at=T0)
    assert raw.startswith("mk_")
    record = keys.lookup(raw)
    assert record.canary is True
    assert record.label == LABEL
    assert record.plan == "paid"
    assert record.account_id == f"canary-{record.key_id}"
    rows = Store(data_dir).read("keys")
    assert rows[0]["canary"] is True
    assert rows[0]["label"] == LABEL
    assert Store(data_dir).read("signups") == []

    reloaded = KeyStore(Store(data_dir))
    again = reloaded.lookup(raw)
    assert again.canary is True
    assert again.plan == "paid"
    assert again.label == LABEL
    assert raw not in (data_dir / "keys.jsonl").read_text()
