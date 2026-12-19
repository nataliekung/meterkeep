import hashlib
import http.client
import json
import secrets
import sys
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from meterkeep import admin, canary, dashboard, decoy, mock, pricing, replay
from meterkeep.budget import Budget
from meterkeep.clock import request_time
from meterkeep.engine import Engine, Request
from meterkeep.identity import identify, is_trusted
from meterkeep.keys import KeyStore
from meterkeep.mock import CHAT_PATH, COMPLETIONS_PATH
from meterkeep.store import Store

MAX_BODY_BYTES = 1024 * 1024
UPSTREAM_TIMEOUT = 60

_PATHS = (CHAT_PATH, COMPLETIONS_PATH)


def _prompt_text(path, body):
    if path == CHAT_PATH:
        parts = []
        for message in body.get("messages", []) or []:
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


def _prompt_hash(path, body):
    if path == CHAT_PATH:
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            return hashlib.sha256(b"").hexdigest()
        first = messages[0]
        content = first.get("content") if isinstance(first, dict) else None
        if isinstance(content, list):
            text = "\n".join(
                item.get("text", "")
                for item in content
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            )
        elif isinstance(content, str):
            text = content
        else:
            text = ""
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    prompt = body.get("prompt")
    if isinstance(prompt, list):
        first = prompt[0] if prompt else ""
        text = first if isinstance(first, str) else ""
    elif isinstance(prompt, str):
        text = prompt
    else:
        text = ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _completion_text(path, data):
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), str):
        return message["content"]
    if isinstance(first.get("text"), str):
        return first["text"]
    return ""


def _chunk_text(choice):
    if not isinstance(choice, dict):
        return ""
    delta = choice.get("delta")
    if isinstance(delta, dict) and isinstance(delta.get("content"), str):
        return delta["content"]
    if isinstance(choice.get("text"), str):
        return choice["text"]
    return ""


def _usage_from(data):
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    if (
        isinstance(prompt_tokens, int)
        and isinstance(completion_tokens, int)
        and not isinstance(prompt_tokens, bool)
        and not isinstance(completion_tokens, bool)
    ):
        return prompt_tokens, completion_tokens
    return None


def _error_body(error_type, message):
    return json.dumps({"error": {"message": message, "type": error_type}}).encode()


def _upstream_key(config):
    if config.upstream_api_key is not None:
        return config.upstream_api_key
    return config.fireworks_api_key


def action_for(assessment, mode, containment="explicit"):
    if mode == "shadow":
        return "forward"
    if assessment.decision == "block":
        action = "block"
    elif assessment.decision == "challenge":
        action = "challenge"
    elif assessment.quota_exceeded:
        action = "quota"
    else:
        return "forward"
    if containment == "silent" and assessment.confirmed:
        return "decoy"
    return action


class GatewayServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, config, data_dir, upstream_base):
        super().__init__(address, GatewayHandler)
        self.config = config
        self.store = Store(data_dir)
        self.keys = KeyStore(self.store)
        self.engine = Engine(self.store, self.keys, config)
        self.budget = Budget(config.daily_budget_usd)
        self.budget.load_spent(self.store.read("events"))
        self.upstream_base = upstream_base


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    wbufsize = 65536

    def log_request(self, code="-", size="-"):
        sys.stderr.write(f"{self.command} {self.path} {code}\n")

    def log_message(self, _format, *_args):
        pass

    def _route(self):
        path = urlparse(self.path).path
        if path.startswith("/admin"):
            return self._admin(path)
        if path in ("/dashboard", "/dashboard/data.json"):
            return self._dashboard(path)
        if self.command == "GET":
            if path == "/healthz":
                return self._healthz()
            if path == "/v1/models":
                return self._models()
            if path in _PATHS:
                return self._error(405, "invalid_request_error", "Method not allowed.")
            return self._error(404, "invalid_request_error", "Not found.")
        if self.command == "POST":
            if path in _PATHS:
                return self._completion(path)
            if path in ("/healthz", "/v1/models"):
                return self._error(405, "invalid_request_error", "Method not allowed.")
            return self._error(404, "invalid_request_error", "Not found.")
        return self._error(405, "invalid_request_error", "Method not allowed.")

    def _admin(self, path):
        config = self.server.config
        if not admin.check_token(self.headers, config.admin_token):
            return self._error(
                401, "invalid_admin_token", "A valid admin token is required."
            )
        if path == "/admin/keys":
            if self.command != "POST":
                return self._error(405, "invalid_request_error", "Method not allowed.")
            return self._admin_create_key()
        if path == "/admin/mode":
            if self.command == "GET":
                return self._send(200, json.dumps(admin.mode_view(config)).encode())
            if self.command == "POST":
                return self._admin_set_mode()
            return self._error(405, "invalid_request_error", "Method not allowed.")
        if path == "/admin/canaries":
            if self.command != "GET":
                return self._error(405, "invalid_request_error", "Method not allowed.")
            return self._send(200, json.dumps(self.server.engine.canaries()).encode())
        if path.startswith("/admin/accounts/"):
            if self.command != "GET":
                return self._error(405, "invalid_request_error", "Method not allowed.")
            account_id = unquote(path[len("/admin/accounts/") :])
            view = self.server.engine.account_view(account_id)
            if view is None:
                return self._error(404, "not_found", "Account not found.")
            return self._send(200, json.dumps(view).encode())
        return self._error(404, "invalid_request_error", "Not found.")

    def _dashboard(self, path):
        if self.command != "GET":
            return self._error(405, "invalid_request_error", "Method not allowed.")
        config = self.server.config
        authorized = admin.check_token(self.headers, config.admin_token)
        if not config.public_dashboard and not authorized:
            if path == "/dashboard":
                return self._send(
                    401,
                    dashboard.page().encode(),
                    content_type="text/html; charset=utf-8",
                )
            return self._error(
                401, "invalid_admin_token", "A valid admin token is required."
            )
        if path == "/dashboard":
            return self._send(
                200,
                dashboard.page().encode(),
                content_type="text/html; charset=utf-8",
            )
        data = self.server.engine.snapshot()
        return self._send(200, json.dumps(data).encode())

    def _admin_body(self):
        raw_body = self._read_body()
        if raw_body is None:
            return None, None
        try:
            body = json.loads(raw_body)
        except (ValueError, UnicodeDecodeError):
            return None, self._error(
                400, "invalid_request_error", "Request body must be valid JSON."
            )
        return body, None

    def _admin_create_key(self):
        body, error = self._admin_body()
        if error is not None:
            return error
        config = self.server.config
        peer_ip = self.client_address[0]
        trusted = is_trusted(peer_ip, config.trusted_peer)
        ts = request_time(self.headers, trusted, config.sim_clock)
        result = admin.create_key(self.server.keys, self.server.engine, body, ts)
        if isinstance(result, tuple):
            status, message = result
            return self._error(status, "invalid_request_error", message)
        return self._send(200, json.dumps(result).encode())

    def _admin_set_mode(self):
        body, error = self._admin_body()
        if error is not None:
            return error
        result = admin.set_mode(self.server.config, body)
        if isinstance(result, tuple):
            status, message = result
            return self._error(status, "invalid_request_error", message)
        return self._send(200, json.dumps(result).encode())

    do_GET = _route
    do_POST = _route
    do_PUT = _route
    do_DELETE = _route
    do_PATCH = _route
    do_HEAD = _route

    def _send(self, status, body, content_type="application/json", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, error_type, message):
        try:
            self._send(status, _error_body(error_type, message))
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _healthz(self):
        self._send(200, json.dumps({"status": "ok"}).encode())

    def _authenticate(self):
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        return self.server.keys.lookup(auth[len("Bearer ") :].strip())

    def _request_context(self):
        config = self.server.config
        peer_ip = self.client_address[0]
        trusted = is_trusted(peer_ip, config.trusted_peer)
        identity = identify(self.headers, peer_ip, trusted, config.client_ip_header)
        ts = request_time(self.headers, trusted, config.sim_clock)
        return identity, ts

    def _trip_canary(self, record, ts, identity, model="", prompt_hash=""):
        first = self.server.engine.canary_trip(record, ts, identity, model, prompt_hash)
        config = self.server.config
        if first and config.alert_webhook:
            canary.alert(
                config.alert_webhook,
                {
                    "type": "canary_tripped",
                    "label": record.label,
                    "key_id": record.key_id,
                    "network": identity.network,
                    "country": identity.country,
                    "ua_family": identity.ua_family,
                    "ts": ts.isoformat(),
                },
            )

    def _models(self):
        record = self._authenticate()
        if record is None:
            return self._error(401, "invalid_api_key", "Invalid API key.")
        if record.canary:
            identity, ts = self._request_context()
            self._trip_canary(record, ts, identity)
        data = [
            {"id": name, "object": "model", "owned_by": "meterkeep"}
            for name in pricing.models()
        ]
        self._send(200, json.dumps({"object": "list", "data": data}).encode())

    def _read_body(self):
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._error(411, "invalid_request_error", "Content-Length is required.")
            return None
        try:
            length = int(raw_length)
        except ValueError:
            self._error(400, "invalid_request_error", "Invalid Content-Length.")
            return None
        if length < 0:
            self._error(400, "invalid_request_error", "Invalid Content-Length.")
            return None
        if length > MAX_BODY_BYTES:
            self._error(413, "invalid_request_error", "Request body too large.")
            return None
        return self.rfile.read(length)

    def _base_event(
        self, record, ts, wall_ts, identity, model, max_tokens, prompt_hash
    ):
        return {
            "ts": ts.isoformat(),
            "wall_ts": wall_ts.isoformat(),
            "key_id": record.key_id,
            "account_id": record.account_id,
            "model": model,
            "max_tokens": max_tokens,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "usage_estimated": False,
            "cost_usd": 0,
            "simulated": False,
            "status": None,
            "upstream_status": None,
            "served": "refused",
            "error_type": None,
            "client_disconnected": False,
            "network": identity.network,
            "country": identity.country,
            "ua_family": identity.ua_family,
            "header_order": identity.header_order,
            "prompt_hash": prompt_hash,
            "off_home": False,
            "probe": False,
            "mode": self.server.config.mode,
            "decision": "allow",
            "signals": [],
            "score": 0,
            "would_save_usd": 0,
            "avoided_usd": 0,
        }

    def _canary_completion(self, path, body, record, identity, ts, wall_ts):
        config = self.server.config
        model = body.get("model") if isinstance(body.get("model"), str) else ""
        raw_max = body.get("max_tokens")
        max_tokens = (
            raw_max
            if isinstance(raw_max, int) and not isinstance(raw_max, bool)
            else None
        )
        prompt_text = _prompt_text(path, body)
        prompt_hash = _prompt_hash(path, body)
        prompt_tokens_est = pricing.estimate_tokens(prompt_text)
        self._trip_canary(record, ts, identity, model, prompt_hash)
        event = self._base_event(
            record, ts, wall_ts, identity, model, max_tokens, prompt_hash
        )
        event.update(
            decision="block",
            signals=["canary_key"],
            score=1.0,
            avoided_usd=pricing.worst_case(
                model, prompt_tokens_est, max_tokens, default_max=512
            ),
            simulated=pricing.is_mock(model) or config.upstream == "mock",
        )
        try:
            self._serve_decoy(path, body, model, prompt_text, ts, wall_ts, event)
        finally:
            if config.mode == "shadow":
                event["would_save_usd"] = event["cost_usd"]
            self.server.engine.record(event)

    def _completion(self, path):
        raw_body = self._read_body()
        if raw_body is None:
            return
        record = self._authenticate()
        if record is None:
            return self._error(401, "invalid_api_key", "Invalid API key.")
        identity, ts = self._request_context()
        wall_ts = datetime.now(UTC)
        try:
            body = json.loads(raw_body)
        except (ValueError, UnicodeDecodeError):
            if record.canary:
                self._trip_canary(record, ts, identity)
            return self._error(
                400, "invalid_request_error", "Request body must be valid JSON."
            )
        if not isinstance(body, dict):
            if record.canary:
                self._trip_canary(record, ts, identity)
            return self._error(
                400, "invalid_request_error", "Request body must be a JSON object."
            )
        if record.canary:
            return self._canary_completion(path, body, record, identity, ts, wall_ts)

        server = self.server
        config = server.config

        model = body.get("model") if isinstance(body.get("model"), str) else ""
        raw_max = body.get("max_tokens")
        max_tokens = (
            raw_max
            if isinstance(raw_max, int) and not isinstance(raw_max, bool)
            else None
        )
        prompt_text = _prompt_text(path, body)
        prompt_hash = _prompt_hash(path, body)
        prompt_tokens_est = pricing.estimate_tokens(prompt_text)
        event = self._base_event(
            record, ts, wall_ts, identity, model, max_tokens, prompt_hash
        )
        request = Request(
            ts=ts,
            key=record,
            model=model,
            max_tokens=max_tokens,
            prompt_tokens_est=prompt_tokens_est,
            identity=identity,
            prompt_hash=prompt_hash,
        )
        assessment = server.engine.assess(request)
        event.update(
            off_home=assessment.off_home,
            decision=assessment.decision,
            signals=list(assessment.signals),
            score=assessment.score,
        )
        action = action_for(assessment, config.mode, config.containment)
        try:
            if action == "forward":
                forward_body = body
                forward_max = max_tokens
                cap = assessment.max_tokens_cap
                if cap is not None and (max_tokens is None or max_tokens > cap):
                    forward_body = dict(body)
                    forward_body["max_tokens"] = cap
                    forward_max = cap
                    event["max_tokens"] = cap
                self._serve(
                    path,
                    forward_body,
                    model,
                    forward_max,
                    prompt_text,
                    ts,
                    wall_ts,
                    event,
                )
            elif action == "decoy":
                event["avoided_usd"] = pricing.worst_case(
                    model, prompt_tokens_est, max_tokens, default_max=512
                )
                event["simulated"] = pricing.is_mock(model) or config.upstream == "mock"
                self._serve_decoy(path, body, model, prompt_text, ts, wall_ts, event)
            else:
                self._refuse(action, model, max_tokens, prompt_tokens_est, event)
        finally:
            if config.mode == "shadow" and assessment.decision in (
                "challenge",
                "block",
            ):
                event["would_save_usd"] = event["cost_usd"]
            server.engine.record(event)

    def _refuse(self, action, model, max_tokens, prompt_tokens_est, event):
        if action == "block":
            status, error_type = 403, "meterkeep_blocked"
            message = "This key cannot be used."
        elif action == "challenge":
            status, error_type = 429, "meterkeep_challenge"
            message = "Additional verification is required."
        else:
            status, error_type = 429, "meterkeep_quota_exceeded"
            message = "Daily quota reached."
        event.update(
            status=status,
            served="refused",
            error_type=error_type,
            simulated=(pricing.is_mock(model) or self.server.config.upstream == "mock"),
        )
        if action in ("block", "challenge"):
            event["avoided_usd"] = pricing.worst_case(
                model, prompt_tokens_est, max_tokens, default_max=512
            )
        self._error(status, error_type, message)

    def _serve_decoy(self, path, body, model, prompt_text, ts, wall_ts, event):
        error = mock.validate(path, body)
        if error is not None:
            event.update(
                status=400,
                upstream_status=400,
                served="decoy",
                error_type="invalid_request_error",
                cost_usd=0,
            )
            self._error(400, "invalid_request_error", error)
            return
        config = self.server.config
        decoy_model = config.decoy_model
        if (
            decoy_model
            and config.upstream != "mock"
            and self._serve_decoy_upstream(
                path, body, model, decoy_model, prompt_text, ts, wall_ts, event
            )
        ):
            return
        self._serve_decoy_mock(path, body, model, ts, event)

    def _serve_decoy_mock(self, path, body, model, ts, event):
        decoy_body = decoy.capped_body(body, model)
        event["max_tokens"] = decoy_body["max_tokens"]
        if decoy_body.get("stream") is True:
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                event["client_disconnected"] = True
            usage = None
            pieces = []
            if not event["client_disconnected"]:
                for chunk in decoy.stream(path, body, ts, model):
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        event["client_disconnected"] = True
                        break
                    line = chunk.decode()
                    if not line.startswith("data: "):
                        continue
                    payload = line[len("data: ") :].strip()
                    if payload == "[DONE]":
                        continue
                    try:
                        data = json.loads(payload)
                    except ValueError:
                        continue
                    found = _usage_from(data)
                    if found is not None:
                        usage = found
                    for choice in data.get("choices", []) or []:
                        pieces.append(_chunk_text(choice))
            self._bill(model, "", usage, "".join(pieces), event)
            event["cost_usd"] = 0
            event.update(status=200, upstream_status=200, served="decoy")
            return

        result = decoy.complete(path, body, ts, model)
        usage = _usage_from(result)
        self._bill(model, "", usage, _completion_text(path, result), event)
        event["cost_usd"] = 0
        event.update(status=200, upstream_status=200, served="decoy")
        raw = json.dumps(result).encode()
        try:
            self._send(200, raw)
        except (BrokenPipeError, ConnectionResetError):
            event["client_disconnected"] = True

    def _serve_decoy_upstream(
        self, path, body, model, decoy_model, prompt_text, ts, wall_ts, event
    ):
        config = self.server.config
        api_key = _upstream_key(config)
        if not api_key:
            return False
        decoy_body = decoy.capped_body(body, decoy_model)
        day = wall_ts.astimezone(UTC).date().isoformat()
        prompt_tokens_est = pricing.estimate_tokens(prompt_text)
        reservation = self.server.budget.reserve(
            day, decoy_model, prompt_tokens_est, decoy_body["max_tokens"]
        )
        if reservation is None:
            return False
        reserved_usd, allowed_max = reservation
        if allowed_max != decoy_body["max_tokens"]:
            decoy_body["max_tokens"] = allowed_max
        event["max_tokens"] = decoy_body["max_tokens"]
        target_suffix = "/chat/completions" if path == CHAT_PATH else "/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = json.dumps(decoy_body).encode()
        actual_cost = 0.0
        try:
            conn = None
            try:
                conn, base_path = self._connect(self.server.upstream_base)
                conn.request(
                    "POST", base_path + target_suffix, body=payload, headers=headers
                )
                response = conn.getresponse()
            except (OSError, http.client.HTTPException):
                if conn is not None:
                    conn.close()
                return False
            try:
                if not 200 <= response.status < 300:
                    response.read()
                    return False
                if decoy_body.get("stream") is True:
                    actual_cost = self._relay_decoy_stream(
                        response, path, model, decoy_model, prompt_text, event
                    )
                else:
                    actual_cost = self._relay_decoy_plain(
                        response, path, model, decoy_model, prompt_text, event
                    )
                return True
            finally:
                try:
                    response.close()
                finally:
                    conn.close()
        finally:
            self.server.budget.settle(day, reserved_usd, actual_cost)

    def _relay_decoy_plain(
        self, response, path, requested_model, decoy_model, prompt_text, event
    ):
        raw = response.read()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {}
        data = parsed if isinstance(parsed, dict) else {}
        usage = _usage_from(data)
        self._bill(decoy_model, prompt_text, usage, _completion_text(path, data), event)
        event.update(status=200, upstream_status=200, served="decoy")
        try:
            self._send(200, decoy.rewrite_response(raw, requested_model))
        except (BrokenPipeError, ConnectionResetError):
            event["client_disconnected"] = True
        return event["cost_usd"]

    def _relay_decoy_stream(
        self, response, path, requested_model, decoy_model, prompt_text, event
    ):
        usage = None
        pieces = []
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            event["client_disconnected"] = True
            self._bill(decoy_model, prompt_text, None, "", event)
            event.update(status=200, upstream_status=200, served="decoy")
            return event["cost_usd"]
        while True:
            try:
                line = response.readline()
            except (OSError, http.client.HTTPException):
                break
            if not line:
                break
            out = line
            text = line.decode(errors="replace")
            if text.startswith("data:"):
                payload = text[len("data:") :].strip()
                if payload and payload != "[DONE]":
                    try:
                        data = json.loads(payload)
                    except ValueError:
                        data = None
                    if isinstance(data, dict):
                        found = _usage_from(data)
                        if found is not None:
                            usage = found
                        for choice in data.get("choices", []) or []:
                            pieces.append(_chunk_text(choice))
                        out = decoy.rewrite_event(line, requested_model)
            try:
                self.wfile.write(out)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                event["client_disconnected"] = True
                break
        self._bill(decoy_model, prompt_text, usage, "".join(pieces), event)
        event.update(status=200, upstream_status=200, served="decoy")
        return event["cost_usd"]

    def _serve(self, path, body, model, max_tokens, prompt_text, ts, wall_ts, event):
        config = self.server.config
        mock_path = pricing.is_mock(model) or config.upstream == "mock"
        if mock_path:
            return self._serve_mock(
                path, body, model, max_tokens, prompt_text, ts, event
            )
        return self._serve_upstream(
            path, body, model, max_tokens, prompt_text, ts, wall_ts, event
        )

    def _bill(self, model, prompt_text, usage, completion_text, event):
        if usage is not None:
            prompt_tokens, completion_tokens = usage
            event["usage_estimated"] = False
        else:
            prompt_tokens = pricing.estimate_tokens(prompt_text)
            completion_tokens = pricing.estimate_tokens(completion_text)
            event["usage_estimated"] = True
        event["prompt_tokens"] = prompt_tokens
        event["completion_tokens"] = completion_tokens
        event["cost_usd"] = pricing.cost(model, prompt_tokens, completion_tokens)

    def _serve_mock(self, path, body, model, max_tokens, prompt_text, ts, event):
        error = mock.validate(path, body)
        event["simulated"] = True
        if error is not None:
            event.update(
                status=400,
                upstream_status=400,
                served="mock",
                error_type="invalid_request_error",
            )
            return self._error(400, "invalid_request_error", error)

        if body.get("stream") is True:
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                event["client_disconnected"] = True
            event["status"] = 200
            event["upstream_status"] = 200
            event["served"] = "mock"
            usage = None
            pieces = []
            if not event["client_disconnected"]:
                for chunk in mock.stream(path, body, ts):
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        event["client_disconnected"] = True
                        break
                    line = chunk.decode()
                    if not line.startswith("data: "):
                        continue
                    payload = line[len("data: ") :].strip()
                    if payload == "[DONE]":
                        continue
                    try:
                        data = json.loads(payload)
                    except ValueError:
                        continue
                    found = _usage_from(data)
                    if found is not None:
                        usage = found
                    for choice in data.get("choices", []) or []:
                        pieces.append(_chunk_text(choice))
            self._bill(model, prompt_text, usage, "".join(pieces), event)
            return

        result = mock.complete(path, body, ts)
        usage = _usage_from(result)
        self._bill(model, prompt_text, usage, _completion_text(path, result), event)
        event.update(status=200, upstream_status=200, served="mock")
        raw = json.dumps(result).encode()
        try:
            self._send(200, raw)
        except (BrokenPipeError, ConnectionResetError):
            event["client_disconnected"] = True

    def _connect(self, upstream_base):
        parsed = urlparse(upstream_base)
        port = parsed.port
        if parsed.scheme == "http":
            conn = http.client.HTTPConnection(
                parsed.hostname, port, timeout=UPSTREAM_TIMEOUT
            )
        else:
            conn = http.client.HTTPSConnection(
                parsed.hostname, port, timeout=UPSTREAM_TIMEOUT
            )
        return conn, parsed.path.rstrip("/")

    def _serve_upstream(
        self, path, body, model, max_tokens, prompt_text, ts, wall_ts, event
    ):
        config = self.server.config
        api_key = _upstream_key(config)
        if not api_key:
            event.update(
                status=502,
                served="refused",
                error_type="meterkeep_upstream_error",
            )
            return self._error(
                502, "meterkeep_upstream_error", "Upstream request failed."
            )

        day = wall_ts.astimezone(UTC).date().isoformat()
        prompt_tokens_est = pricing.estimate_tokens(prompt_text)
        forward_body = body
        reservation = self.server.budget.reserve(
            day, model, prompt_tokens_est, max_tokens
        )
        if reservation is None:
            event.update(
                status=429,
                served="refused",
                error_type="meterkeep_budget_exceeded",
            )
            return self._error(
                429, "meterkeep_budget_exceeded", "Daily budget cap reached."
            )
        reserved_usd, allowed_max = reservation
        if allowed_max != max_tokens:
            forward_body = dict(body)
            forward_body["max_tokens"] = allowed_max
            event["max_tokens"] = allowed_max

        actual_cost = 0.0
        try:
            actual_cost = self._forward(
                path, forward_body, api_key, model, prompt_text, event
            )
        finally:
            self.server.budget.settle(day, reserved_usd, actual_cost)

    def _forward(self, path, body, api_key, model, prompt_text, event):
        upstream_base = self.server.upstream_base
        target_suffix = "/chat/completions" if path == CHAT_PATH else "/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        accept = self.headers.get("Accept")
        if accept:
            headers["Accept"] = accept
        payload = json.dumps(body).encode()
        conn = None
        try:
            conn, base_path = self._connect(upstream_base)
            conn.request(
                "POST", base_path + target_suffix, body=payload, headers=headers
            )
            response = conn.getresponse()
        except (OSError, http.client.HTTPException):
            if conn is not None:
                conn.close()
            event.update(
                status=502,
                served="refused",
                error_type="meterkeep_upstream_error",
            )
            self._error(502, "meterkeep_upstream_error", "Upstream request failed.")
            return 0.0

        try:
            if body.get("stream") is True:
                return self._relay_stream(response, path, model, prompt_text, event)
            return self._relay_plain(response, path, model, prompt_text, event)
        finally:
            try:
                response.close()
            finally:
                conn.close()

    def _relay_plain(self, response, path, model, prompt_text, event):
        upstream_status = response.status
        raw = response.read()
        content_type = response.getheader("Content-Type") or "application/json"
        event["served"] = "upstream"
        event["upstream_status"] = upstream_status
        event["status"] = upstream_status
        if 200 <= upstream_status < 300:
            try:
                data = json.loads(raw)
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            usage = _usage_from(data)
            completion_text = _completion_text(path, data)
            self._bill(model, prompt_text, usage, completion_text, event)
        try:
            self._send(upstream_status, raw, content_type=content_type)
        except (BrokenPipeError, ConnectionResetError):
            event["client_disconnected"] = True
        return event["cost_usd"]

    def _relay_stream(self, response, path, model, prompt_text, event):
        upstream_status = response.status
        event["served"] = "upstream"
        event["upstream_status"] = upstream_status
        event["status"] = upstream_status
        if not 200 <= upstream_status < 300:
            raw = response.read()
            content_type = response.getheader("Content-Type") or "application/json"
            try:
                self._send(upstream_status, raw, content_type=content_type)
            except (BrokenPipeError, ConnectionResetError):
                event["client_disconnected"] = True
            return 0.0

        usage = None
        pieces = []
        try:
            self.send_response(upstream_status)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            event["client_disconnected"] = True
            self._bill(model, prompt_text, None, "", event)
            return event["cost_usd"]

        while True:
            try:
                line = response.readline()
            except (OSError, http.client.HTTPException):
                break
            if not line:
                break
            try:
                self.wfile.write(line)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                event["client_disconnected"] = True
                break
            text = line.decode(errors="replace")
            if not text.startswith("data:"):
                continue
            payload = text[len("data:") :].strip()
            if payload == "[DONE]" or not payload:
                continue
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            found = _usage_from(data)
            if found is not None:
                usage = found
            for choice in data.get("choices", []) or []:
                pieces.append(_chunk_text(choice))
        self._bill(model, prompt_text, usage, "".join(pieces), event)
        return event["cost_usd"]


def make_server(
    config,
    data_dir,
    host="127.0.0.1",
    port=8787,
    upstream_base="https://api.fireworks.ai/inference/v1",
):
    return GatewayServer((host, port), config, data_dir, upstream_base)


def _demo_run_id():
    return datetime.now(UTC).strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(2)


def run_demo_loop_iteration(server, *, speed=1.0, seed=7, run_id=None, sim_start=None):
    """Run one replay against this server: shadow first, enforce at halfway.

    With speed 0 there is no halfway in real time, so the run is enforce from
    the start.
    """
    config = server.config
    config.mode = "shadow"
    target = f"http://127.0.0.1:{server.server_address[1]}"
    if run_id is None:
        run_id = _demo_run_id()
    outcome = {}

    def worker():
        try:
            outcome["result"] = replay.run_replay(
                target,
                config.admin_token,
                speed=speed,
                seed=seed,
                run_id=run_id,
                sim_start=sim_start,
            )
        except (replay.ReplayError, OSError, ValueError, KeyError) as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=worker, name="meterkeep-demo-replay", daemon=True)
    thread.start()
    if speed and speed > 0:
        thread.join(replay.REPLAY_SECONDS / speed / 2.0)
        if thread.is_alive():
            config.mode = "enforce"
    else:
        config.mode = "enforce"
    thread.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("result")


def start_demo_loop(server, *, minutes=15.0, seed=7, speed=1.0):
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                run_demo_loop_iteration(server, speed=speed, seed=seed)
            except (replay.ReplayError, OSError, ValueError, KeyError) as exc:
                sys.stderr.write(f"demo loop: {exc}\n")
            stop.wait(max(minutes, 0.0) * 60.0)

    thread = threading.Thread(target=loop, name="meterkeep-demo-loop", daemon=True)
    thread.start()
    return stop
