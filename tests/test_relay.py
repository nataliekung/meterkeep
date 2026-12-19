import hashlib
from datetime import UTC, datetime, timedelta

from meterkeep.config import Config
from meterkeep.engine import Engine, Request
from meterkeep.identity import Identity, network_of, ua_family
from meterkeep.keys import KeyStore
from meterkeep.pricing import estimate_tokens
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
HTTPX_UA = "python-httpx/0.27.0"


def _identity(ip, ua):
    return Identity(
        ip=ip,
        network=network_of(ip),
        country="US",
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


def _request(key, ts, ip, ua, max_tokens=10):
    prompt = "hello world"
    return Request(
        ts=ts,
        key=key,
        model="gpt-x",
        max_tokens=max_tokens,
        prompt_tokens_est=estimate_tokens(prompt),
        identity=_identity(ip, ua),
        prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
    )


def _record(engine, req, assessment, completion_tokens=10, max_tokens=None):
    if max_tokens is None:
        max_tokens = req.max_tokens
    event = {
        "ts": req.ts.isoformat(),
        "wall_ts": req.ts.isoformat(),
        "key_id": req.key.key_id,
        "account_id": req.key.account_id,
        "model": req.model,
        "max_tokens": max_tokens,
        "prompt_tokens": req.prompt_tokens_est,
        "completion_tokens": completion_tokens,
        "usage_estimated": False,
        "cost_usd": 0.0,
        "simulated": False,
        "status": 200,
        "upstream_status": 200,
        "served": "upstream",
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
    engine.record(event)
    return event


def test_campus_users_are_not_a_relay_and_stay_allow(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    created = T0 - timedelta(days=1)
    accounts = []
    for index in range(30):
        raw = keys.create(f"campus-{index}", "free", created_at=created)
        accounts.append(keys.lookup(raw))

    for hour in range(15):
        for index, key in enumerate(accounts):
            ts = T0 + timedelta(hours=hour, minutes=index)
            req = _request(key, ts, f"198.51.100.{index + 1}", BROWSER_UA)
            assessment = engine.assess(req)
            assert assessment.decision == "allow"
            assert "relay" not in assessment.signals
            _record(engine, req, assessment)


def test_six_free_accounts_behind_httpx_network_become_relay(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    created = T0 - timedelta(days=1)
    accounts = []
    for index in range(6):
        raw = keys.create(f"relay-{index}", "free", created_at=created)
        accounts.append(keys.lookup(raw))

    saw_relay = False
    final = {key.account_id: "allow" for key in accounts}
    for hour in range(20):
        for index, key in enumerate(accounts):
            ts = T0 + timedelta(hours=hour, minutes=10 * index)
            req = _request(key, ts, f"198.51.100.{index + 1}", HTTPX_UA)
            assessment = engine.assess(req)
            if "relay" in assessment.signals:
                saw_relay = True
            if assessment.decision in ("challenge", "block"):
                final[key.account_id] = assessment.decision
            _record(engine, req, assessment, max_tokens=256)

    assert saw_relay
    assert all(decision in ("challenge", "block") for decision in final.values())
