import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from meterkeep.config import Config
from meterkeep.gateway import make_server
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
OFFICE_IP = "203.0.113.10"
UA = "python-requests/2.31"


def _start(tmp_path, **overrides):
    data_dir = tmp_path / "data"
    values = {
        "data_dir": str(data_dir),
        "admin_token": "devtoken",
        "upstream": "mock",
        "mode": "enforce",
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
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _send_completion(base, key, ts, ip, country, body, ua=UA):
    headers = {
        "X-Meterkeep-Sim-Time": ts.isoformat(),
        "X-Meterkeep-End-User-IP": ip,
        "X-Meterkeep-Country": country,
        "X-Meterkeep-End-User-Agent": ua,
    }
    return _call(
        "POST",
        f"{base}/v1/chat/completions",
        body=body,
        token=key,
        headers=headers,
    )


def _chat(max_tokens=20):
    return {
        "model": "mock/small",
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": "hi"}],
    }


def test_admin_rejects_missing_or_wrong_token(tmp_path):
    server, base, _ = _start(tmp_path)
    try:
        status, raw = _call("GET", f"{base}/admin/accounts/acc1")
        assert status == 401
        assert json.loads(raw)["error"]["type"] == "invalid_admin_token"
        status, raw = _call("GET", f"{base}/admin/accounts/acc1", token="wrong")
        assert status == 401
        assert json.loads(raw)["error"]["type"] == "invalid_admin_token"
        status, raw = _call(
            "POST", f"{base}/admin/keys", body={"account": "a", "plan": "free"}
        )
        assert status == 401
        assert json.loads(raw)["error"]["type"] == "invalid_admin_token"
        status, _ = _call("GET", f"{base}/admin/mode")
        assert status == 401
    finally:
        server.shutdown()
        server.server_close()


def test_admin_create_key_uses_simulated_time(tmp_path):
    server, base, data_dir = _start(tmp_path)
    try:
        status, raw = _call(
            "POST",
            f"{base}/admin/keys",
            body={"account": "acc1", "plan": "free"},
            token="devtoken",
            headers={"X-Meterkeep-Sim-Time": "2026-12-01T09:00:00Z"},
        )
        assert status == 200
        payload = json.loads(raw)
        assert payload["key"].startswith("mk_")
        assert len(payload["key_id"]) == 8
        assert payload["created_at"] == "2026-12-01T09:00:00+00:00"
        signup = Store(data_dir).read("signups")[-1]
        assert signup["account_id"] == "acc1"
        assert signup["created_at"] == "2026-12-01T09:00:00+00:00"

        status, raw = _call(
            "POST",
            f"{base}/admin/keys",
            body={"account": "acc2", "plan": "bogus"},
            token="devtoken",
        )
        assert status == 400
    finally:
        server.shutdown()
        server.server_close()


def test_admin_mode_get_and_set(tmp_path):
    server, base, _ = _start(tmp_path, mode="shadow")
    try:
        status, raw = _call("GET", f"{base}/admin/mode", token="devtoken")
        assert status == 200
        assert json.loads(raw) == {"mode": "shadow", "containment": "silent"}
        status, raw = _call(
            "POST",
            f"{base}/admin/mode",
            body={"mode": "enforce"},
            token="devtoken",
        )
        assert status == 200
        assert json.loads(raw) == {"mode": "enforce", "containment": "silent"}
        status, raw = _call("GET", f"{base}/admin/mode", token="devtoken")
        assert json.loads(raw)["mode"] == "enforce"
        status, raw = _call(
            "POST",
            f"{base}/admin/mode",
            body={"containment": "explicit"},
            token="devtoken",
        )
        assert status == 200
        assert json.loads(raw) == {"mode": "enforce", "containment": "explicit"}
        status, raw = _call("GET", f"{base}/admin/mode", token="devtoken")
        assert json.loads(raw) == {"mode": "enforce", "containment": "explicit"}
        status, raw = _call(
            "POST",
            f"{base}/admin/mode",
            body={"mode": "shadow", "containment": "silent"},
            token="devtoken",
        )
        assert status == 200
        assert json.loads(raw) == {"mode": "shadow", "containment": "silent"}
        status, _ = _call(
            "POST",
            f"{base}/admin/mode",
            body={"mode": "bogus"},
            token="devtoken",
        )
        assert status == 400
        status, _ = _call(
            "POST",
            f"{base}/admin/mode",
            body={"containment": "bogus"},
            token="devtoken",
        )
        assert status == 400
    finally:
        server.shutdown()
        server.server_close()


def test_admin_account_view_groups_and_quarantine(tmp_path):
    server, base, _ = _start(tmp_path)
    try:
        for account in ("g1", "g2"):
            status, _ = _call(
                "POST",
                f"{base}/admin/keys",
                body={"account": account, "plan": "free", "device_id": "dev-1"},
                token="devtoken",
                headers={"X-Meterkeep-Sim-Time": T0.isoformat()},
            )
            assert status == 200

        status, raw = _call("GET", f"{base}/admin/accounts/g1", token="devtoken")
        assert status == 200
        view = json.loads(raw)
        assert view["account_id"] == "g1"
        assert view["plan"] == "free"
        assert view["score"] == 0
        assert view["decision"] == "allow"
        assert view["signals"] == []
        assert view["signals_seen"] == []
        assert view["max_decision"] == "allow"
        assert view["requests"] == 0
        assert view["served"] == {}
        assert view["cost_usd"] == 0
        assert view["avoided_usd"] == 0
        assert view["group"] == {
            "id": "g:g1",
            "verdict": None,
            "size": 2,
            "shared": ["device_id"],
        }
        assert view["keys"][0]["quarantined_until"] is None
        assert view["keys"][0]["first_offhome"] is None
        assert view["keys"][0]["offhome_served"] == 0

        status, _ = _call("GET", f"{base}/admin/accounts/missing", token="devtoken")
        assert status == 404

        status, raw = _call(
            "POST",
            f"{base}/admin/keys",
            body={"account": "dev", "plan": "paid"},
            token="devtoken",
            headers={"X-Meterkeep-Sim-Time": T0.isoformat()},
        )
        assert status == 200
        key = json.loads(raw)["key"]
        for hour in (1, 13, 25, 37, 49, 61):
            status, _ = _send_completion(
                base,
                key,
                T0 + timedelta(hours=hour),
                OFFICE_IP,
                "US",
                _chat(max_tokens=10),
            )
            assert status == 200
        for minute in (0, 3, 6):
            status, _ = _send_completion(
                base,
                key,
                T0 + timedelta(hours=73, minutes=minute),
                "198.51.100.10",
                "CA",
                _chat(max_tokens=1),
            )
            assert status == 200
        for ip, country, minute in (
            ("198.51.101.10", "BR", 10),
            ("198.51.102.10", "BR", 12),
            ("198.51.103.10", "VN", 14),
        ):
            status, _ = _send_completion(
                base,
                key,
                T0 + timedelta(hours=73, minutes=minute),
                ip,
                country,
                _chat(max_tokens=2000),
            )
            if minute == 14:
                assert status == 429

        status, raw = _call("GET", f"{base}/admin/accounts/dev", token="devtoken")
        assert status == 200
        view = json.loads(raw)
        assert view["max_decision"] in ("challenge", "block")
        assert "key_probed" in view["signals_seen"]
        assert "hop_countries" in view["signals_seen"]
        assert view["signals_seen"] == sorted(view["signals_seen"])
        assert view["requests"] == 12
        assert view["served"]["mock"] == 11
        assert view["served"]["refused"] == 1
        assert view["avoided_usd"] > 0
        assert view["cost_usd"] > 0
        key_view = view["keys"][0]
        assert (
            key_view["quarantined_until"]
            == (T0 + timedelta(hours=73, minutes=14) + timedelta(hours=24)).isoformat()
        )
        assert key_view["first_offhome"]["ts"] == (T0 + timedelta(hours=73)).isoformat()
        assert key_view["offhome_served"] == 5
    finally:
        server.shutdown()
        server.server_close()
