import hashlib
import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from meterkeep import pricing
from meterkeep.config import Config
from meterkeep.engine import Assessment, Engine, Request
from meterkeep.gateway import action_for, make_server
from meterkeep.identity import Identity, network_of, ua_family
from meterkeep.keys import KeyStore
from meterkeep.pricing import estimate_tokens
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
OFFICE_IP = "203.0.113.10"
UA = "python-requests/2.31"


def _identity(ip, country="US", ua=UA):
    return Identity(
        ip=ip,
        network=network_of(ip),
        country=country,
        user_agent=ua,
        ua_family=ua_family(ua),
        header_order="",
    )


def _engine(tmp_path, **overrides):
    data_dir = tmp_path / "data"
    store = Store(data_dir)
    keys = KeyStore(store)
    values = {"data_dir": str(data_dir), "free_quota": 20000, "trial_quota": 50000}
    values.update(overrides)
    return Engine(store, keys, Config(**values)), keys, store


def _request(
    key,
    ts,
    ip=OFFICE_IP,
    country="US",
    model="gpt-x",
    max_tokens=100,
    prompt="hello world",
    ua=UA,
):
    return Request(
        ts=ts,
        key=key,
        model=model,
        max_tokens=max_tokens,
        prompt_tokens_est=estimate_tokens(prompt),
        identity=_identity(ip, country, ua),
        prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
    )


def _record(
    engine,
    req,
    assessment,
    *,
    served="upstream",
    status=200,
    upstream_status=200,
    completion_tokens=100,
    max_tokens=None,
    cost_usd=None,
    **extra,
):
    if max_tokens is None:
        max_tokens = req.max_tokens
    refused = served == "refused"
    if cost_usd is None:
        cost_usd = (
            0.0
            if refused
            else pricing.cost(req.model, req.prompt_tokens_est, completion_tokens)
        )
    event = {
        "ts": req.ts.isoformat(),
        "wall_ts": req.ts.isoformat(),
        "key_id": req.key.key_id,
        "account_id": req.key.account_id,
        "model": req.model,
        "max_tokens": max_tokens,
        "prompt_tokens": 0 if refused else req.prompt_tokens_est,
        "completion_tokens": 0 if refused else completion_tokens,
        "usage_estimated": False,
        "cost_usd": cost_usd,
        "simulated": False,
        "status": status,
        "upstream_status": upstream_status,
        "served": served,
        "error_type": None,
        "client_disconnected": False,
        "network": req.identity.network,
        "country": req.identity.country,
        "ua_family": req.identity.ua_family,
        "header_order": req.identity.header_order,
        "prompt_hash": req.prompt_hash,
        "off_home": assessment.off_home,
        "probe": False,
        "mode": "enforce",
        "decision": assessment.decision,
        "signals": list(assessment.signals),
        "score": assessment.score,
        "would_save_usd": 0,
        "avoided_usd": 0,
    }
    event.update(extra)
    engine.record(event)
    return event


def _baseline(engine, key, hours, ip=OFFICE_IP, country="US"):
    for hour in hours:
        req = _request(key, T0 + timedelta(hours=hour), ip=ip, country=country)
        assessment = engine.assess(req)
        assert assessment.decision == "allow"
        assert assessment.off_home is False
        _record(engine, req, assessment, completion_tokens=50)


def test_leaked_key_probes_drain_and_quarantine(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    raw = keys.create("dev", "paid", created_at=T0)
    key = keys.lookup(raw)
    _baseline(engine, key, range(1, 72, 6))

    probe_ip = "198.51.100.10"
    for minute in (0, 3, 6):
        req = _request(
            key,
            T0 + timedelta(hours=73, minutes=minute),
            ip=probe_ip,
            country="CA",
            max_tokens=1,
        )
        assessment = engine.assess(req)
        assert assessment.off_home is True
        event = _record(engine, req, assessment, completion_tokens=1, max_tokens=1)
        assert event["probe"] is True

    req = _request(
        key,
        T0 + timedelta(hours=73, minutes=8),
        ip=probe_ip,
        country="CA",
        max_tokens=100,
    )
    assessment = engine.assess(req)
    assert assessment.off_home is True
    assert "key_probed" in assessment.signals
    assert assessment.score == pytest.approx(0.6)
    assert assessment.decision == "throttle"
    _record(engine, req, assessment, completion_tokens=100)

    drains = (
        ("198.51.101.10", "BR", 10),
        ("198.51.102.10", "BR", 12),
        ("198.51.103.10", "VN", 14),
    )
    decisions = []
    for ip, country, minute in drains:
        req = _request(
            key,
            T0 + timedelta(hours=73, minutes=minute),
            ip=ip,
            country=country,
            max_tokens=2000,
        )
        assessment = engine.assess(req)
        assert assessment.off_home is True
        assert "key_probed" in assessment.signals
        decisions.append((assessment.decision, assessment.signals))
        if assessment.decision == "challenge":
            _record(
                engine,
                req,
                assessment,
                served="refused",
                status=429,
                upstream_status=None,
                max_tokens=2000,
            )
        else:
            _record(engine, req, assessment, completion_tokens=2000)

    assert decisions[0][0] == "throttle"
    assert decisions[1][0] == "throttle"
    assert decisions[2][0] == "challenge"
    assert decisions[2][1] == ["key_probed", "hop_networks", "hop_countries"]

    req = _request(
        key,
        T0 + timedelta(hours=74, minutes=30),
        ip="198.51.104.10",
        country="DE",
    )
    assessment = engine.assess(req)
    assert assessment.off_home is True
    assert assessment.decision == "block"
    assert assessment.score == 1.0
    assert assessment.signals == ["quarantined_key"]

    for hour, minute in ((73, 20), (74, 0)):
        req = _request(key, T0 + timedelta(hours=hour, minutes=minute))
        assessment = engine.assess(req)
        assert assessment.off_home is False
        assert assessment.decision == "allow"
        assert assessment.signals == []
        _record(engine, req, assessment, completion_tokens=50)


def test_upstream_4xx_is_a_probe_and_refused_is_not(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    raw = keys.create("dev", "paid", created_at=T0)
    key = keys.lookup(raw)
    _baseline(engine, key, (1, 24, 48))

    for minute in (0, 2, 4):
        req = _request(
            key,
            T0 + timedelta(hours=73, minutes=minute),
            ip="198.51.100.10",
            country="CA",
        )
        assessment = engine.assess(req)
        event = _record(
            engine,
            req,
            assessment,
            served="upstream",
            status=400,
            upstream_status=400,
            completion_tokens=0,
            cost_usd=0.0,
        )
        assert event["probe"] is True
    req = _request(
        key, T0 + timedelta(hours=73, minutes=6), ip="198.51.100.10", country="CA"
    )
    assert "key_probed" in engine.assess(req).signals

    raw_refused = keys.create("refused", "paid", created_at=T0)
    key_refused = keys.lookup(raw_refused)
    _baseline(engine, key_refused, (1, 24, 48))
    for minute in (0, 2, 4):
        req = _request(
            key_refused,
            T0 + timedelta(hours=73, minutes=minute),
            ip="198.51.102.10",
            country="CA",
            max_tokens=1,
        )
        assessment = engine.assess(req)
        event = _record(
            engine,
            req,
            assessment,
            served="refused",
            status=429,
            upstream_status=None,
            max_tokens=1,
        )
        assert event["probe"] is False
    req = _request(
        key_refused,
        T0 + timedelta(hours=73, minutes=6),
        ip="198.51.102.10",
        country="CA",
    )
    assert "key_probed" not in engine.assess(req).signals


def test_traveller_and_vpn_stay_allow(tmp_path):
    engine, keys, _ = _engine(tmp_path)

    raw = keys.create("traveller", "paid", created_at=T0)
    key = keys.lookup(raw)
    _baseline(engine, key, range(1, 72, 12))
    req = _request(key, T0 + timedelta(hours=80), ip="198.51.100.10", country="FR")
    assessment = engine.assess(req)
    assert assessment.off_home is True
    assert assessment.decision == "allow"
    assert assessment.signals == []

    raw = keys.create("vpn", "paid", created_at=T0)
    key = keys.lookup(raw)
    _baseline(engine, key, range(1, 72, 12))
    for index, (ip, country) in enumerate(
        (("198.51.100.10", "US"), ("198.51.101.10", "DE"), ("198.51.102.10", "JP"))
    ):
        req = _request(
            key, T0 + timedelta(hours=80, minutes=index), ip=ip, country=country
        )
        assessment = engine.assess(req)
        assert assessment.decision == "allow"
        assert assessment.signals == []
        _record(engine, req, assessment, completion_tokens=50)


def test_health_checks_from_home_stay_allow(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    raw = keys.create("health", "paid", created_at=T0)
    key = keys.lookup(raw)
    for index in range(30):
        req = _request(key, T0 + timedelta(hours=2, minutes=5 * index), max_tokens=1)
        assessment = engine.assess(req)
        assert assessment.off_home is False
        assert assessment.decision == "allow"
        assert assessment.signals == []
        event = _record(engine, req, assessment, completion_tokens=1, max_tokens=1)
        assert event["probe"] is True


def test_rpm_paid_allows_and_free_fires_at_31st(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    start = T0 + timedelta(hours=2)

    raw_paid = keys.create("paid-1", "paid", created_at=T0)
    key_paid = keys.lookup(raw_paid)
    for index in range(60):
        req = _request(
            key_paid,
            start + timedelta(seconds=index),
            max_tokens=10,
        )
        assessment = engine.assess(req)
        assert assessment.decision == "allow"
        assert "rpm" not in assessment.signals
        _record(engine, req, assessment, completion_tokens=10, max_tokens=10)

    raw_free = keys.create("free-1", "free", created_at=T0)
    key_free = keys.lookup(raw_free)
    for index in range(31):
        req = _request(
            key_free,
            start + timedelta(seconds=index),
            ip="198.51.100.10",
            max_tokens=10,
        )
        assessment = engine.assess(req)
        if index < 30:
            assert "rpm" not in assessment.signals
        else:
            assert "rpm" in assessment.signals
            assert assessment.decision == "throttle"
            assert assessment.max_tokens_cap == 256
        _record(engine, req, assessment, completion_tokens=10, max_tokens=10)


def test_new_free_account_quota_speed_and_young(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    raw = keys.create("drain", "free", created_at=T0)
    key = keys.lookup(raw)

    for minute in (10, 20):
        req = _request(key, T0 + timedelta(minutes=minute), max_tokens=9000)
        assessment = engine.assess(req)
        assert "quota_speed" not in assessment.signals
        assert "young" in assessment.signals
        _record(engine, req, assessment, completion_tokens=9000, max_tokens=9000)

    req = _request(key, T0 + timedelta(minutes=30), max_tokens=100)
    assessment = engine.assess(req)
    assert "quota_speed" in assessment.signals
    assert "young" in assessment.signals
    assert assessment.score == pytest.approx(0.37)
    assert assessment.decision == "throttle"


def _assessment(decision, quota_exceeded=False):
    return Assessment(
        score=0.5,
        decision=decision,
        signals=[],
        off_home=False,
        quota_exceeded=quota_exceeded,
        max_tokens_cap=256 if decision == "throttle" else None,
    )


@pytest.mark.parametrize(
    ("decision", "quota_exceeded", "expected"),
    [
        ("allow", False, "forward"),
        ("allow", True, "quota"),
        ("throttle", False, "forward"),
        ("throttle", True, "quota"),
        ("challenge", False, "challenge"),
        ("challenge", True, "challenge"),
        ("block", False, "block"),
        ("block", True, "block"),
    ],
)
def test_action_for_enforce(decision, quota_exceeded, expected):
    assessment = _assessment(decision, quota_exceeded)
    assert action_for(assessment, "enforce") == expected


@pytest.mark.parametrize(
    ("decision", "quota_exceeded"),
    [
        ("allow", False),
        ("allow", True),
        ("throttle", False),
        ("throttle", True),
        ("challenge", False),
        ("block", False),
    ],
)
def test_action_for_shadow_always_forwards(decision, quota_exceeded):
    assessment = _assessment(decision, quota_exceeded)
    assert action_for(assessment, "shadow") == "forward"


def _confirmed_assessment(decision, quota_exceeded=False, confirmed=True):
    assessment = _assessment(decision, quota_exceeded)
    assessment.confirmed = confirmed
    return assessment


def test_action_for_silent_containment_only_decoys_confirmed_refusals():
    unconfirmed = _confirmed_assessment("challenge", confirmed=False)
    assert action_for(unconfirmed, "enforce", "silent") == "challenge"
    assert action_for(unconfirmed, "enforce", "explicit") == "challenge"
    assert action_for(unconfirmed, "shadow", "silent") == "forward"

    for decision, quota_exceeded in (
        ("block", False),
        ("challenge", False),
        ("allow", True),
        ("throttle", True),
    ):
        confirmed = _confirmed_assessment(decision, quota_exceeded)
        assert action_for(confirmed, "enforce", "silent") == "decoy"
        assert action_for(confirmed, "enforce", "explicit") != "decoy"
        assert action_for(confirmed, "shadow", "silent") == "forward"

    allowed = _confirmed_assessment("allow", False)
    assert action_for(allowed, "enforce", "silent") == "forward"
    throttled = _confirmed_assessment("throttle", False)
    assert action_for(throttled, "enforce", "silent") == "forward"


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
                max_tokens = body.get("max_tokens")
                if max_tokens is None:
                    max_tokens = 4000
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


def _post(url, body, key, headers=None):
    data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    request.add_header("Authorization", f"Bearer {key}")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as error:
        return error.code, error.read(), dict(error.headers)


def _chat(content="hi", model="mock/small", **extra):
    body = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
    }
    body.update(extra)
    return body


def _events(data_dir):
    return Store(data_dir).read("events")


def test_enforce_quota_exceeded_and_throttle_cap(tmp_path, upstream):
    server, base, data_dir = _start(
        tmp_path / "quota",
        upstream.base,
        upstream="mock",
        mode="enforce",
        free_quota=100,
    )
    try:
        key = KeyStore(Store(data_dir)).create("q1", "free")
        statuses = []
        for _ in range(3):
            status, raw, _ = _post(
                f"{base}/v1/chat/completions",
                _chat(max_tokens=64),
                key,
            )
            statuses.append((status, raw))
        assert statuses[0][0] == 200
        assert statuses[1][0] == 200
        assert statuses[2][0] == 429
        error = json.loads(statuses[2][1])["error"]
        assert error["type"] == "meterkeep_quota_exceeded"
        assert error["message"] == "Daily quota reached."
        events = _events(data_dir)
        assert len(events) == 3
        assert events[0]["prompt_tokens"] + events[0]["completion_tokens"] == 65
        refused = events[2]
        assert refused["served"] == "refused"
        assert refused["status"] == 429
        assert refused["error_type"] == "meterkeep_quota_exceeded"
        assert refused["prompt_tokens"] == 0
        assert refused["completion_tokens"] == 0
        assert refused["cost_usd"] == 0
        assert refused["avoided_usd"] == 0
        assert refused["upstream_status"] is None
    finally:
        server.shutdown()
        server.server_close()

    upstream.requests.clear()
    server, base, data_dir = _start(
        tmp_path / "throttle",
        upstream.base,
        upstream="fireworks",
        mode="enforce",
        free_quota=100000,
    )
    try:
        key = KeyStore(Store(data_dir)).create("t1", "free")
        body = _chat("hi", model="gpt-x", max_tokens=1000)
        last = None
        for _ in range(31):
            last = _post(f"{base}/v1/chat/completions", body, key)
        assert last[0] == 200
        assert upstream.requests[-1]["body"]["max_tokens"] <= 256
        assert upstream.requests[-1]["body"]["max_tokens"] == 256
        event = _events(data_dir)[-1]
        assert event["decision"] == "throttle"
        assert "rpm" in event["signals"]
        assert event["max_tokens"] == 256
        assert event["served"] == "upstream"
    finally:
        server.shutdown()
        server.server_close()


def test_shadow_body_identical_and_would_save(tmp_path):
    server, base, data_dir = _start(
        tmp_path,
        "http://127.0.0.1:1/unused",
        upstream="mock",
        mode="shadow",
        sim_clock=True,
    )
    try:
        keys = KeyStore(Store(data_dir))
        victim_key = keys.create("victim", "paid", created_at=T0)
        clean_key = keys.create(
            "clean", "free", created_at=T0 + timedelta(hours=73, minutes=14)
        )

        def send(key, ts, ip, country, body):
            headers = {
                "X-Meterkeep-Sim-Time": ts.isoformat(),
                "X-Meterkeep-End-User-IP": ip,
                "X-Meterkeep-Country": country,
                "X-Meterkeep-End-User-Agent": UA,
            }
            return _post(f"{base}/v1/chat/completions", body, key, headers=headers)

        for hour in range(1, 72, 12):
            status, _, _ = send(
                victim_key,
                T0 + timedelta(hours=hour),
                OFFICE_IP,
                "US",
                _chat(max_tokens=10),
            )
            assert status == 200
        for minute in (0, 3, 6):
            status, _, _ = send(
                victim_key,
                T0 + timedelta(hours=73, minutes=minute),
                "198.51.100.10",
                "CA",
                _chat(max_tokens=1),
            )
            assert status == 200
        for ip, country, minute in (
            ("198.51.101.10", "BR", 10),
            ("198.51.102.10", "BR", 12),
        ):
            status, _, _ = send(
                victim_key,
                T0 + timedelta(hours=73, minutes=minute),
                ip,
                country,
                _chat(max_tokens=20),
            )
            assert status == 200

        flagged_time = T0 + timedelta(hours=73, minutes=14)
        body = _chat("same body", max_tokens=20)
        flagged_status, flagged_raw, _ = send(
            victim_key, flagged_time, "198.51.103.10", "VN", body
        )
        clean_status, clean_raw, _ = send(
            clean_key, flagged_time, "198.51.104.10", "US", body
        )
        assert flagged_status == 200
        assert clean_status == 200
        assert flagged_raw == clean_raw
        events = _events(data_dir)
        flagged = events[-2]
        clean = events[-1]
        assert flagged["account_id"] == "victim"
        assert flagged["decision"] == "challenge"
        assert flagged["score"] == pytest.approx(0.831)
        assert flagged["would_save_usd"] > 0
        assert flagged["would_save_usd"] == pytest.approx(flagged["cost_usd"])
        assert flagged["served"] == "mock"
        assert clean["decision"] == "allow"
        assert clean["would_save_usd"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_restart_keeps_tokens_today_and_quarantine(tmp_path):
    server, base, data_dir = _start(
        tmp_path / "tokens",
        "http://127.0.0.1:1/unused",
        upstream="mock",
        mode="enforce",
        free_quota=100,
    )
    try:
        key = KeyStore(Store(data_dir)).create("q1", "free")
        for _ in range(2):
            status, _, _ = _post(
                f"{base}/v1/chat/completions", _chat(max_tokens=64), key
            )
            assert status == 200
    finally:
        server.shutdown()
        server.server_close()

    server, base, data_dir = _start(
        tmp_path / "tokens",
        "http://127.0.0.1:1/unused",
        upstream="mock",
        mode="enforce",
        free_quota=100,
    )
    try:
        status, raw, _ = _post(f"{base}/v1/chat/completions", _chat(max_tokens=64), key)
        assert status == 429
        assert json.loads(raw)["error"]["type"] == "meterkeep_quota_exceeded"
        assert len(_events(data_dir)) == 3
    finally:
        server.shutdown()
        server.server_close()

    server, base, data_dir = _start(
        tmp_path / "quarantine",
        "http://127.0.0.1:1/unused",
        upstream="mock",
        mode="enforce",
        sim_clock=True,
        containment="explicit",
    )
    victim_key = KeyStore(Store(data_dir)).create("victim", "paid", created_at=T0)

    def send(key, ts, ip, country, body):
        headers = {
            "X-Meterkeep-Sim-Time": ts.isoformat(),
            "X-Meterkeep-End-User-IP": ip,
            "X-Meterkeep-Country": country,
            "X-Meterkeep-End-User-Agent": UA,
        }
        return _post(f"{base}/v1/chat/completions", body, key, headers=headers)

    try:
        for hour in (1, 13, 25):
            status, _, _ = send(
                victim_key,
                T0 + timedelta(hours=hour),
                OFFICE_IP,
                "US",
                _chat(max_tokens=10),
            )
            assert status == 200
        for minute in (0, 3, 6):
            status, _, _ = send(
                victim_key,
                T0 + timedelta(hours=73, minutes=minute),
                "198.51.100.10",
                "CA",
                _chat(max_tokens=1),
            )
            assert status == 200
        for ip, country, minute in (
            ("198.51.101.10", "BR", 10),
            ("198.51.102.10", "BR", 12),
        ):
            status, _, _ = send(
                victim_key,
                T0 + timedelta(hours=73, minutes=minute),
                ip,
                country,
                _chat(max_tokens=20),
            )
            assert status == 200
        status, raw, _ = send(
            victim_key,
            T0 + timedelta(hours=73, minutes=14),
            "198.51.103.10",
            "VN",
            _chat(max_tokens=20),
        )
        assert status == 429
        assert json.loads(raw)["error"]["type"] == "meterkeep_challenge"
    finally:
        server.shutdown()
        server.server_close()

    server, base, data_dir = _start(
        tmp_path / "quarantine",
        "http://127.0.0.1:1/unused",
        upstream="mock",
        mode="enforce",
        sim_clock=True,
        containment="explicit",
    )
    try:
        status, raw, _ = send(
            victim_key,
            T0 + timedelta(hours=74, minutes=30),
            "198.51.104.10",
            "DE",
            _chat(max_tokens=20),
        )
        assert status == 403
        assert json.loads(raw)["error"]["type"] == "meterkeep_blocked"
        event = _events(data_dir)[-1]
        assert event["decision"] == "block"
        assert event["score"] == 1.0
        assert event["signals"] == ["quarantined_key"]
        assert event["served"] == "refused"
        assert event["avoided_usd"] > 0

        status, _, _ = send(
            victim_key,
            T0 + timedelta(hours=75),
            OFFICE_IP,
            "US",
            _chat(max_tokens=20),
        )
        assert status == 200
        event = _events(data_dir)[-1]
        assert event["decision"] == "allow"
        assert event["off_home"] is False
    finally:
        server.shutdown()
        server.server_close()
