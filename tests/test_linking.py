import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from meterkeep.config import Config
from meterkeep.engine import Engine, Request
from meterkeep.identity import Identity, network_of, ua_family
from meterkeep.keys import KeyStore
from meterkeep.pricing import estimate_tokens
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
OFFICE_IP = "203.0.113.10"
UA = "python-requests/2.31"
BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
OPENAI_UA = "OpenAI/Python 1.30.0"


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


def _send(
    engine,
    key,
    ts,
    *,
    ip=OFFICE_IP,
    country="US",
    ua=UA,
    prompt="hello world",
    max_tokens=100,
    completion_tokens=100,
):
    req = _request(
        key,
        ts,
        ip=ip,
        country=country,
        max_tokens=max_tokens,
        prompt=prompt,
        ua=ua,
    )
    assessment = engine.assess(req)
    _record(
        engine,
        req,
        assessment,
        completion_tokens=completion_tokens,
        max_tokens=max_tokens,
    )
    return assessment


def _tooling_account(keys, account, ts, **kwargs):
    raw = keys.create(account, "free", created_at=ts, **kwargs)
    return keys.lookup(raw)


def test_weak_link_joins_two_tooling_accounts_with_two_kinds(tmp_path):
    engine, keys, _ = _engine(tmp_path / "joined")
    first = _tooling_account(keys, "a0", T0)
    second = _tooling_account(keys, "a1", T0 + timedelta(hours=2))
    _send(engine, first, T0 + timedelta(hours=2))
    _send(engine, second, T0 + timedelta(hours=4))

    view = engine.account_view("a1")
    assert view["group"] == {
        "id": "g:a0",
        "verdict": None,
        "size": 2,
        "shared": ["network", "prompt"],
    }

    browser_engine, browser_keys, _ = _engine(tmp_path / "browser")
    first = _tooling_account(browser_keys, "b0", T0)
    second = _tooling_account(browser_keys, "b1", T0 + timedelta(hours=2))
    _send(browser_engine, first, T0 + timedelta(hours=2), ua=BROWSER_UA)
    _send(browser_engine, second, T0 + timedelta(hours=4), ua=BROWSER_UA)
    assert browser_engine.account_view("b1")["group"] is None


def test_same_weak_kind_only_does_not_join(tmp_path):
    prompt_engine, keys, _ = _engine(tmp_path / "prompt")
    first = _tooling_account(keys, "p0", T0)
    second = _tooling_account(keys, "p1", T0 + timedelta(hours=2))
    _send(prompt_engine, first, T0 + timedelta(hours=2), ip="203.0.113.10")
    _send(prompt_engine, second, T0 + timedelta(hours=4), ip="198.51.100.10")
    assert prompt_engine.account_view("p1")["group"] is None

    network_engine, keys, _ = _engine(tmp_path / "network")
    first = _tooling_account(keys, "n0", T0)
    second = _tooling_account(keys, "n1", T0 + timedelta(hours=2))
    _send(network_engine, first, T0 + timedelta(hours=2), prompt="one prompt")
    _send(network_engine, second, T0 + timedelta(hours=4), prompt="another prompt")
    assert network_engine.account_view("n1")["group"] is None

    email_engine, keys, _ = _engine(tmp_path / "email")
    first = _tooling_account(keys, "e0", T0, email="alpha@mailinator.com")
    second = _tooling_account(
        keys, "e1", T0 + timedelta(hours=2), email="beta@mailinator.com"
    )
    _send(email_engine, first, T0 + timedelta(hours=2), ip="203.0.113.10")
    _send(
        email_engine,
        second,
        T0 + timedelta(hours=4),
        ip="198.51.100.10",
        prompt="different prompt",
    )
    assert email_engine.account_view("e1")["group"] is None

    burst_engine, keys, _ = _engine(tmp_path / "burst")
    for index in range(3):
        key = _tooling_account(keys, f"s{index}", T0 + timedelta(minutes=5 * index))
        _send(
            burst_engine,
            key,
            T0 + timedelta(hours=2, minutes=index),
            ip=f"198.51.{100 + index}.10",
            prompt=f"burst prompt {index}",
        )
    for index in range(3):
        assert burst_engine.account_view(f"s{index}")["group"] is None


def test_disposable_email_joins_with_second_weak_kind(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    first = _tooling_account(keys, "d0", T0, email="alpha@mailinator.com")
    second = _tooling_account(
        keys, "d1", T0 + timedelta(hours=2), email="beta@mailinator.com"
    )
    _send(engine, first, T0 + timedelta(hours=2), ip="203.0.113.10")
    _send(
        engine,
        second,
        T0 + timedelta(hours=4),
        ip="203.0.113.10",
        prompt="different prompt",
    )
    assert engine.account_view("d1")["group"] == {
        "id": "g:d0",
        "verdict": None,
        "size": 2,
        "shared": ["disposable_email", "network"],
    }


def test_weak_value_shared_by_more_than_25_accounts_is_ignored(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    for index in range(26):
        key = _tooling_account(keys, f"crowd-{index:02d}", T0)
        _send(engine, key, T0 + timedelta(hours=1), ip="203.0.113.10")
    for index in (0, 25):
        assert engine.account_view(f"crowd-{index:02d}")["group"] is None


def test_workshop_is_not_flagged(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    base = T0 + timedelta(days=1, hours=10)
    for index in range(12):
        created = base + timedelta(minutes=3 * index)
        key = _tooling_account(keys, f"workshop-{index}", created)
        for slot in range(4):
            ts = created + timedelta(minutes=10 + 15 * slot)
            assessment = _send(
                engine,
                key,
                ts,
                ip="203.0.113.10",
                ua=OPENAI_UA,
                prompt=f"workshop user {index} question {slot}",
                max_tokens=256,
                completion_tokens=256,
            )
            assert assessment.decision == "allow"
    for index in range(12):
        view = engine.account_view(f"workshop-{index}")
        assert view["group"] is None
        assert view["max_decision"] == "allow"


def test_low_usage_reregistration_linked_but_not_flagged(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    first = _tooling_account(
        keys, "rereg-0", T0, email="jane.doe@gmail.com", ip="203.0.113.10"
    )
    second = _tooling_account(
        keys,
        "rereg-1",
        T0 + timedelta(days=3),
        email="janedoe+tag@googlemail.com",
        ip="198.51.100.10",
    )
    _send(engine, first, T0 + timedelta(hours=2), ua=BROWSER_UA, max_tokens=128)
    _send(
        engine,
        second,
        T0 + timedelta(days=3, hours=2),
        ip="198.51.100.10",
        ua=BROWSER_UA,
        prompt="a different question",
        max_tokens=128,
    )
    view = engine.account_view("rereg-1")
    assert view["group"] == {
        "id": "g:rereg-0",
        "verdict": None,
        "size": 2,
        "shared": ["email"],
    }
    assert view["max_decision"] == "allow"


def _cycler_day(engine, key, day, ip, *, completion_tokens=1000, count=29):
    start = T0 + timedelta(days=day - 1, hours=9)
    for slot in range(count):
        ts = start + timedelta(seconds=int(slot * (9 * 3600 - 300) / 28))
        _send(
            engine,
            key,
            ts,
            ip=ip,
            ua=BROWSER_UA,
            max_tokens=completion_tokens,
            completion_tokens=completion_tokens,
        )


def _account_ip(index):
    return f"198.51.{100 + index}.10"


def test_trial_cycling_group_verdict_and_signal(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    accounts = []
    for index in range(3):
        day = index + 1
        raw = keys.create(
            f"cycler-{index}",
            "trial",
            device_id="cycler-device",
            email=f"cycler{index}@example.com",
            created_at=T0 + timedelta(days=day - 1, hours=8, minutes=50),
        )
        key = keys.lookup(raw)
        accounts.append(key)
        _cycler_day(engine, key, day, _account_ip(index))

    for index in range(3):
        view = engine.account_view(f"cycler-{index}")
        assert view["group"] == {
            "id": "g:cycler-0",
            "verdict": "trial_cycling",
            "size": 3,
            "shared": ["device_id"],
        }

    next_day = _request(
        accounts[0],
        T0 + timedelta(days=3, hours=10),
        ip=_account_ip(0),
        ua=BROWSER_UA,
    )
    assessment = engine.assess(next_day)
    assert "trial_cycling_group" in assessment.signals
    assert assessment.score == pytest.approx(0.4)
    assert assessment.decision == "throttle"


def test_trial_cycling_needs_sequential_heavy_accounts(tmp_path):
    not_heavy_engine, keys, _ = _engine(tmp_path / "light")
    for index in range(3):
        day = index + 1
        raw = keys.create(
            f"light-{index}",
            "trial",
            device_id="light-device",
            created_at=T0 + timedelta(days=day - 1, hours=8, minutes=50),
        )
        key = keys.lookup(raw)
        completion = 1000 if index == 0 else 10
        _send(
            not_heavy_engine,
            key,
            T0 + timedelta(days=day - 1, hours=10),
            ip=_account_ip(index),
            ua=BROWSER_UA,
            max_tokens=completion,
            completion_tokens=completion,
        )
    assert not_heavy_engine.account_view("light-0")["group"]["verdict"] is None

    overlap_engine, keys, _ = _engine(tmp_path / "overlap")
    for index in range(3):
        raw = keys.create(
            f"overlap-{index}",
            "trial",
            device_id="overlap-device",
            created_at=T0 + timedelta(hours=8, minutes=50),
        )
        key = keys.lookup(raw)
        for day in range(1, 5):
            start = T0 + timedelta(days=day - 1, hours=9)
            for slot in range(4):
                _send(
                    overlap_engine,
                    key,
                    start + timedelta(minutes=15 * slot),
                    ip=_account_ip(index),
                    ua=BROWSER_UA,
                    max_tokens=7000,
                    completion_tokens=7000,
                )
    assert overlap_engine.account_view("overlap-0")["group"]["verdict"] is None


def test_farm_verdict_takes_precedence_over_trial_cycling(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    for index in range(3):
        day = index + 1
        raw = keys.create(
            f"free-cycler-{index}",
            "free",
            device_id="free-cycler-device",
            created_at=T0 + timedelta(days=day - 1, hours=8, minutes=50),
        )
        key = keys.lookup(raw)
        _cycler_day(
            engine, key, day, _account_ip(index), completion_tokens=1000, count=21
        )
    view = engine.account_view("free-cycler-0")
    assert view["group"]["verdict"] == "farm"
