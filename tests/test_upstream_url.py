import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from meterkeep.cli import _build_parser
from meterkeep.config import DEFAULT_UPSTREAM_URL, Config
from meterkeep.gateway import make_server
from meterkeep.keys import KeyStore
from meterkeep.store import Store

UPSTREAM_KEY = "mk-upstream-secret-value"
FIREWORKS_KEY = "fw-fallback-secret-value"
MODEL = "accounts/fireworks/models/llama-v3p1-8b-instruct"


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
                        "authorization": self.headers.get("Authorization"),
                        "body": body,
                    }
                )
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
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream():
    fake = FakeUpstream()
    yield fake
    fake.close()


def _post(url, body, key):
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    request.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def _chat(model, max_tokens):
    return {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": "hi"}],
    }


def test_upstream_url_default_and_env(monkeypatch):
    monkeypatch.delenv("MK_UPSTREAM_URL", raising=False)
    parser = _build_parser()
    config = Config.from_args(parser.parse_args(["serve", "--upstream", "mock"]))
    assert config.upstream_url == DEFAULT_UPSTREAM_URL
    monkeypatch.setenv("MK_UPSTREAM_URL", "http://127.0.0.1:9/v1")
    config = Config.from_args(parser.parse_args(["serve", "--upstream", "mock"]))
    assert config.upstream_url == "http://127.0.0.1:9/v1"
    args = parser.parse_args(
        ["serve", "--upstream-url", "http://127.0.0.1:8/v1", "--upstream", "mock"]
    )
    assert Config.from_args(args).upstream_url == "http://127.0.0.1:8/v1"


def test_upstream_key_precedence(monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", FIREWORKS_KEY)
    monkeypatch.delenv("MK_UPSTREAM_API_KEY", raising=False)
    parser = _build_parser()
    config = Config.from_args(parser.parse_args(["serve"]))
    assert config.upstream_api_key == FIREWORKS_KEY
    monkeypatch.setenv("MK_UPSTREAM_API_KEY", UPSTREAM_KEY)
    config = Config.from_args(parser.parse_args(["serve"]))
    assert config.upstream_api_key == UPSTREAM_KEY
    assert config.fireworks_api_key == FIREWORKS_KEY


def test_cli_upstream_url_forwards_with_key_and_budget(tmp_path, monkeypatch, upstream):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MK_UPSTREAM_API_KEY", UPSTREAM_KEY)
    monkeypatch.setenv("FIREWORKS_API_KEY", FIREWORKS_KEY)
    args = _build_parser().parse_args(
        [
            "serve",
            "--upstream-url",
            upstream.base,
            "--daily-budget-usd",
            "0.001",
            "--port",
            "0",
        ]
    )
    config = Config.from_args(args)
    assert config.upstream_url == upstream.base
    server = make_server(
        config,
        config.data_dir,
        host="127.0.0.1",
        port=0,
        upstream_base=config.upstream_url,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    key = KeyStore(Store(config.data_dir)).create("acct1", "free")
    try:
        status, _ = _post(f"{base}/v1/chat/completions", _chat("mock/small", 1000), key)
        assert status == 200
        status, _ = _post(f"{base}/v1/chat/completions", _chat(MODEL, 2000), key)
        assert status == 200
        assert len(upstream.requests) == 1
        forwarded = upstream.requests[0]
        assert forwarded["path"] == "/chat/completions"
        assert forwarded["authorization"] == f"Bearer {UPSTREAM_KEY}"
        assert forwarded["body"]["model"] == MODEL
        assert forwarded["body"]["max_tokens"] == 1110

        status, body = _post(f"{base}/v1/chat/completions", _chat(MODEL, 10), key)
        assert status == 429
        assert body["error"]["type"] == "meterkeep_budget_exceeded"

        status, _ = _post(f"{base}/v1/chat/completions", _chat("mock/small", 1000), key)
        assert status == 200
        assert len(upstream.requests) == 1
        assert UPSTREAM_KEY not in json.dumps(Store(config.data_dir).read("events"))
    finally:
        server.shutdown()
        server.server_close()


def test_missing_upstream_key_returns_502(tmp_path, monkeypatch, upstream):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("MK_UPSTREAM_API_KEY", raising=False)
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
    args = _build_parser().parse_args(["serve", "--upstream-url", upstream.base])
    config = Config.from_args(args)
    server = make_server(
        config,
        config.data_dir,
        host="127.0.0.1",
        port=0,
        upstream_base=config.upstream_url,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    key = KeyStore(Store(config.data_dir)).create("acct1", "free")
    try:
        status, body = _post(f"{base}/v1/chat/completions", _chat(MODEL, 10), key)
        assert status == 502
        assert body["error"]["type"] == "meterkeep_upstream_error"
        assert upstream.requests == []
    finally:
        server.shutdown()
        server.server_close()
