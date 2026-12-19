import itertools
import json
import re
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import pytest

from meterkeep.config import Config
from meterkeep.engine import Engine
from meterkeep.gateway import make_server
from meterkeep.keys import KeyStore
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
UA = "python-requests/2.31"


def _start(tmp_path, **overrides):
    data_dir = tmp_path / "data"
    values = {
        "data_dir": str(data_dir),
        "admin_token": "devtoken",
        "upstream": "mock",
        "mode": "shadow",
        "sim_clock": True,
    }
    values.update(overrides)
    config = Config(**values)
    server = make_server(
        config,
        data_dir,
        host="127.0.0.1",
        port=0,
        upstream_base="http://127.0.0.1:1/unused",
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
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def _create_key(base, account, body=None, ts=T0):
    payload = {"account": account, "plan": "free"}
    payload.update(body or {})
    status, raw, _ = _call(
        "POST",
        f"{base}/admin/keys",
        body=payload,
        token="devtoken",
        headers={"X-Meterkeep-Sim-Time": ts.isoformat()},
    )
    assert status == 200
    return json.loads(raw)["key"]


def _send_completion(base, key, ts, body):
    headers = {
        "X-Meterkeep-Sim-Time": ts.isoformat(),
        "X-Meterkeep-End-User-IP": "203.0.113.10",
        "X-Meterkeep-Country": "US",
        "X-Meterkeep-End-User-Agent": UA,
    }
    return _call(
        "POST",
        f"{base}/v1/chat/completions",
        body=body,
        token=key,
        headers=headers,
    )


def _chat(max_tokens=10):
    return {
        "model": "mock/small",
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": "hi"}],
    }


def _data(base, token="devtoken"):
    status, raw, _ = _call("GET", f"{base}/dashboard/data.json", token=token)
    assert status == 200
    return json.loads(raw)


def test_data_json_shape_and_numbers(tmp_path):
    server, base, data_dir = _start(tmp_path)
    try:
        key1 = _create_key(
            base, "acc1", {"device_id": "dev-shared", "email": "a@example.com"}
        )
        _create_key(base, "acc2", {"device_id": "dev-shared"})
        for minute in range(3):
            status, _, _ = _send_completion(
                base, key1, T0 + timedelta(minutes=minute), _chat()
            )
            assert status == 200
        events = Store(data_dir).read("events")
        simulated_total = sum(event["cost_usd"] for event in events)
        assert simulated_total > 0

        data = _data(base)
        assert data["mode"] == "shadow"

        series = data["series"]
        assert len(series) == 30
        for entry in series:
            assert set(entry) == {"minute", "requests", "spend_usd", "simulated_usd"}
        minutes = [datetime.fromisoformat(entry["minute"]) for entry in series]
        assert all(
            b - a == timedelta(minutes=1) for a, b in itertools.pairwise(minutes)
        )
        assert sum(entry["requests"] for entry in series) == 3
        assert sum(entry["spend_usd"] for entry in series) == 0
        assert sum(entry["simulated_usd"] for entry in series) == pytest.approx(
            simulated_total
        )

        spend = data["spend_today"]
        assert spend["real_usd"] == 0
        assert spend["simulated_usd"] == pytest.approx(simulated_total)
        assert spend["cap_usd"] == 5.0

        assert data["decisions"] == {
            "allow": 3,
            "throttle": 0,
            "challenge": 0,
            "block": 0,
        }
        assert set(data["saved"]) == {"would_save_usd", "avoided_usd"}
        for kind in ("would_save_usd", "avoided_usd"):
            assert set(data["saved"][kind]) == {"real", "simulated"}

        top = {entry["account_id"]: entry for entry in data["top_accounts"]}
        assert top["acc1"]["max_score"] == pytest.approx(0.1)
        assert top["acc1"]["decision"] == "allow"
        assert top["acc1"]["signals"] == ["young"]
        assert len(data["top_accounts"]) <= 10

        assert data["groups"] == [
            {
                "group_id": "g:acc1",
                "verdict": None,
                "size": 2,
                "shared": ["device_id"],
            }
        ]

        status, raw, _ = _call("GET", f"{base}/dashboard/data.json", token="devtoken")
        text = raw.decode()
        for secret in (key1, "a@example.com", "dev-shared", "203.0.113.10"):
            assert secret not in text
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_token_rules(tmp_path):
    server, base, _ = _start(tmp_path)
    try:
        status, _, _ = _call("GET", f"{base}/dashboard")
        assert status == 401
        status, _, _ = _call("GET", f"{base}/dashboard", token="wrong")
        assert status == 401
        status, raw, headers = _call("GET", f"{base}/dashboard", token="devtoken")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/html")
        status, _, _ = _call("GET", f"{base}/dashboard/data.json")
        assert status == 401
        status, raw, _ = _call("GET", f"{base}/dashboard/data.json")
        assert json.loads(raw)["error"]["type"] == "invalid_admin_token"
        status, _, _ = _call("GET", f"{base}/dashboard/data.json?token=devtoken")
        assert status == 401
    finally:
        server.shutdown()
        server.server_close()


def test_public_dashboard_and_toggle_token(tmp_path):
    server, base, _ = _start(tmp_path, public_dashboard=True)
    try:
        status, raw, _ = _call("GET", f"{base}/dashboard")
        assert status == 200
        assert b"<html" in raw.lower()
        status, raw, _ = _call("GET", f"{base}/dashboard/data.json")
        assert status == 200
        assert json.loads(raw)["mode"] == "shadow"

        status, _, _ = _call("POST", f"{base}/admin/mode", body={"mode": "enforce"})
        assert status == 401
        status, raw, _ = _call(
            "POST", f"{base}/admin/mode", body={"mode": "enforce"}, token="devtoken"
        )
        assert status == 200
        assert json.loads(raw)["mode"] == "enforce"
    finally:
        server.shutdown()
        server.server_close()


def test_script_account_id_is_plain_json_and_page_has_no_innerhtml(tmp_path):
    server, base, _ = _start(tmp_path, public_dashboard=True)
    try:
        account_id = "<script>alert(1)</script>"
        key = _create_key(base, account_id, {"email": "x@example.com"})
        status, _, _ = _send_completion(base, key, T0, _chat())
        assert status == 200

        status, raw, _ = _call("GET", f"{base}/dashboard/data.json")
        assert status == 200
        data = json.loads(raw)
        ids = [entry["account_id"] for entry in data["top_accounts"]]
        assert account_id in ids

        status, page, _ = _call("GET", f"{base}/dashboard")
        assert status == 200
        source = page.decode()
        assert "innerHTML" not in source
        assert "<script src" not in source
        assert "<link" not in source
        assert "sessionStorage" in source
        assert "/dashboard/data.json" in source
    finally:
        server.shutdown()
        server.server_close()


def _page_source():
    from meterkeep.dashboard import page

    return page()


def test_savings_headline_sums_real_and_simulated():
    source = _page_source()
    assert "var total = real + simulated;" in source
    assert '"Enforce would have saved "' in source
    assert '"Enforce avoided "' in source
    assert '"simulated " + money(simulated) + ", real " + money(real)' in source


def test_chart_titles_distinct_colors_and_baseline():
    source = _page_source()
    assert "Requests per minute" in source
    assert "Spend per minute (USD)" in source

    def stroke(selector):
        pattern = re.escape(selector) + r"\s*\{[^}]*stroke:\s*([^;]+);"
        match = re.search(pattern, source)
        assert match, selector
        return match.group(1).strip()

    requests = stroke("#requests-chart polyline")
    real = stroke("#spend-chart polyline.real")
    simulated = stroke("#spend-chart polyline.simulated")
    assert len({requests, real, simulated}) == 3
    assert "stroke-dasharray" in source
    assert 'createElementNS(NS, "line")' in source


def _record_event(engine, key, *, wall_ts, **overrides):
    values = {
        "ts": wall_ts.isoformat(),
        "wall_ts": wall_ts.isoformat(),
        "key_id": key.key_id,
        "account_id": key.account_id,
        "model": "mock/small",
        "max_tokens": 10,
        "prompt_tokens": 1,
        "completion_tokens": 10,
        "usage_estimated": False,
        "cost_usd": 0.0,
        "simulated": False,
        "status": 200,
        "upstream_status": 200,
        "served": "upstream",
        "error_type": None,
        "client_disconnected": False,
        "network": "203.0.113.0/24",
        "country": "US",
        "ua_family": "python-requests",
        "header_order": "",
        "prompt_hash": "0" * 64,
        "off_home": False,
        "probe": False,
        "mode": "shadow",
        "decision": "allow",
        "signals": [],
        "score": 0.0,
        "would_save_usd": 0.0,
        "avoided_usd": 0.0,
    }
    values.update(overrides)
    engine.record(values)


def test_would_save_usd_sums_only_shadow_challenge_and_block(tmp_path):
    data_dir = tmp_path / "data"
    store = Store(data_dir)
    keys = KeyStore(store)
    config = Config(data_dir=str(data_dir), mode="shadow", daily_budget_usd=5.0)
    engine = Engine(store, keys, config)
    raw = keys.create("acct", "free", created_at=datetime.now(UTC))
    key = keys.lookup(raw)
    now = datetime.now(UTC)

    _record_event(
        engine,
        key,
        wall_ts=now,
        mode="shadow",
        decision="challenge",
        cost_usd=0.4,
        would_save_usd=0.5,
        avoided_usd=1.0,
    )
    _record_event(
        engine,
        key,
        wall_ts=now,
        mode="shadow",
        decision="block",
        simulated=True,
        served="mock",
        cost_usd=0.2,
        would_save_usd=0.25,
        avoided_usd=0.3,
    )
    _record_event(
        engine,
        key,
        wall_ts=now,
        mode="shadow",
        decision="allow",
        cost_usd=0.1,
        would_save_usd=0.9,
    )
    _record_event(
        engine,
        key,
        wall_ts=now,
        mode="enforce",
        decision="challenge",
        cost_usd=0.6,
        would_save_usd=0.7,
        avoided_usd=0.7,
    )
    _record_event(
        engine,
        key,
        wall_ts=now,
        mode="enforce",
        decision="block",
        cost_usd=0.5,
        would_save_usd=0.8,
        avoided_usd=0.8,
    )
    _record_event(
        engine,
        key,
        wall_ts=now - timedelta(minutes=45),
        mode="shadow",
        decision="challenge",
        cost_usd=0.05,
        would_save_usd=0.1,
        avoided_usd=0.2,
    )

    snapshot = engine.snapshot()
    assert snapshot["saved"]["would_save_usd"] == pytest.approx(
        {"real": 0.6, "simulated": 0.25}
    )
    assert snapshot["saved"]["avoided_usd"] == pytest.approx(
        {"real": 2.7, "simulated": 0.3}
    )
    assert snapshot["decisions"] == {
        "allow": 1,
        "throttle": 0,
        "challenge": 3,
        "block": 2,
    }
    series = snapshot["series"]
    assert sum(entry["requests"] for entry in series) == 5
    assert sum(entry["spend_usd"] for entry in series) == pytest.approx(1.6)
    assert sum(entry["simulated_usd"] for entry in series) == pytest.approx(0.2)
    assert snapshot["spend_today"]["real_usd"] >= 1.6
    assert snapshot["spend_today"]["simulated_usd"] >= 0.2
