import hashlib
from datetime import UTC, datetime, timedelta

from meterkeep.config import Config
from meterkeep.engine import Engine, Request
from meterkeep.identity import Identity, network_of, ua_family
from meterkeep.keys import KeyStore
from meterkeep.pricing import estimate_tokens
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
OFFICE_IP = "203.0.113.10"
UA = "python-requests/2.31"


def _identity(ip=OFFICE_IP, country="US", ua=UA):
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


def _request(key, ts, ip=OFFICE_IP, country="US", model="gpt-x", max_tokens=100):
    prompt = "hello world"
    return Request(
        ts=ts,
        key=key,
        model=model,
        max_tokens=max_tokens,
        prompt_tokens_est=estimate_tokens(prompt),
        identity=_identity(ip, country),
        prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
    )


def _record(engine, req, assessment, completion_tokens=100, max_tokens=None):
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


def test_farm_of_four_free_accounts_is_challenged(tmp_path):
    engine, keys, _ = _engine(tmp_path, free_quota=20000)
    accounts = []
    for index in range(4):
        raw = keys.create(
            f"farm-{index}", "free", device_id="shared-device", created_at=T0
        )
        accounts.append(keys.lookup(raw))

    decisions = []
    for index, key in enumerate(accounts):
        req = _request(key, T0 + timedelta(minutes=index + 1), max_tokens=10000)
        assessment = engine.assess(req)
        decisions.append((assessment.decision, assessment.signals))
        _record(engine, req, assessment, completion_tokens=10000, max_tokens=10000)

    assert decisions[3][0] in ("challenge", "block")
    assert "farm_group" in decisions[3][1]
    view = engine.account_view("farm-0")
    assert view["group"]["verdict"] == "farm"
    assert view["group"]["size"] == 4
    assert view["group"]["shared"] == ["device_id"]


def test_family_low_usage_is_linked_but_not_flagged(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    accounts = []
    for index in range(3):
        raw = keys.create(
            f"family-{index}", "free", device_id="family-device", created_at=T0
        )
        accounts.append(keys.lookup(raw))

    for index, key in enumerate(accounts):
        req = _request(key, T0 + timedelta(hours=2, minutes=index))
        assessment = engine.assess(req)
        assert assessment.decision == "allow"
        assert "farm_group" not in assessment.signals
        _record(engine, req, assessment, completion_tokens=100)

    view = engine.account_view("family-1")
    assert view["group"] == {
        "id": "g:family-0",
        "verdict": None,
        "size": 3,
        "shared": ["device_id"],
    }


def test_reregistration_with_same_email_is_linked_without_verdict(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    keys.create(
        "old-account",
        "free",
        email="jane.doe@gmail.com",
        created_at=T0,
    )
    keys.create(
        "new-account",
        "free",
        email="janedoe+tag@googlemail.com",
        created_at=T0 + timedelta(days=3),
    )
    view = engine.account_view("new-account")
    assert view["group"] == {
        "id": "g:new-account",
        "verdict": None,
        "size": 2,
        "shared": ["email"],
    }


def test_identifier_shared_by_26_accounts_links_nobody(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    for index in range(26):
        keys.create(f"campus-{index}", "free", device_id="campus-nat", created_at=T0)
    for index in range(26):
        assert engine.account_view(f"campus-{index}")["group"] is None


def test_group_id_is_smallest_member(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    keys.create("zeta", "free", payment_fingerprint="card-1", created_at=T0)
    keys.create("alpha", "free", payment_fingerprint="card-1", created_at=T0)
    view = engine.account_view("zeta")
    assert view["group"]["id"] == "g:alpha"
    assert view["group"]["shared"] == ["payment"]
