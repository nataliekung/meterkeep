import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from meterkeep.config import Config
from meterkeep.dashboard import page
from meterkeep.gateway import make_server

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
HOME_IP = "203.0.113.10"
ARMED_IP = "198.51.100.10"
UA = "python-requests/2.31"


def _start(tmp_path):
    data_dir = tmp_path / "data"
    config = Config(
        data_dir=str(data_dir),
        admin_token="devtoken",
        upstream="mock",
        mode="enforce",
        containment="explicit",
        sim_clock=True,
    )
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
    return server, f"http://127.0.0.1:{server.server_address[1]}"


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


def _send(base, key, ts, ip):
    headers = {
        "X-Meterkeep-Sim-Time": ts.isoformat(),
        "X-Meterkeep-End-User-IP": ip,
        "X-Meterkeep-Country": "US",
        "X-Meterkeep-End-User-Agent": UA,
    }
    body = {
        "model": "mock/small",
        "max_tokens": 10,
        "messages": [{"role": "user", "content": "hi"}],
    }
    return _call(
        "POST", f"{base}/v1/chat/completions", body, token=key, headers=headers
    )


def test_top_accounts_max_decision_keeps_block_after_home_allow(tmp_path):
    server, base = _start(tmp_path)
    try:
        status, raw = _call(
            "POST",
            f"{base}/admin/keys",
            body={"account": "acc1", "plan": "free"},
            token="devtoken",
            headers={"X-Meterkeep-Sim-Time": T0.isoformat()},
        )
        assert status == 200
        key = json.loads(raw)["key"]
        status, raw = _call(
            "POST",
            f"{base}/admin/keys",
            body={"canary": True, "label": "test"},
            token="devtoken",
            headers={"X-Meterkeep-Sim-Time": T0.isoformat()},
        )
        assert status == 200
        canary = json.loads(raw)["key"]

        assert _send(base, canary, T0, ARMED_IP)[0] == 200
        assert _send(base, key, T0 + timedelta(hours=1), HOME_IP)[0] == 200
        assert _send(base, key, T0 + timedelta(hours=80), ARMED_IP)[0] == 403
        assert _send(base, key, T0 + timedelta(hours=81), HOME_IP)[0] == 200

        status, raw = _call("GET", f"{base}/dashboard/data.json", token="devtoken")
        assert status == 200
        data = json.loads(raw)
        entry = {row["account_id"]: row for row in data["top_accounts"]}["acc1"]
        assert entry["decision"] == "allow"
        assert entry["max_decision"] == "block"
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_has_max_decision_column():
    source = page()
    assert "<th>Last decision</th><th>Max decision</th>" in source
    assert "entry.max_decision" in source
