import hashlib
from datetime import UTC, datetime, timedelta

from meterkeep import pricing
from meterkeep.config import Config
from meterkeep.engine import Engine, Request
from meterkeep.identity import Identity, network_of, ua_family
from meterkeep.keys import KeyStore
from meterkeep.pricing import estimate_tokens
from meterkeep.store import Store

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
OFFICE_IP = "203.0.113.10"
UA = "OpenAI/Python 1.30.0"


def _identity(ip, country="US", ua=UA):
    return Identity(
        ip=ip,
        network=network_of(ip),
        country=country,
        user_agent=ua,
        ua_family=ua_family(ua),
        header_order="",
    )


def _engine(tmp_path, store=None, keys=None):
    data_dir = tmp_path / "data"
    store = store or Store(data_dir)
    keys = keys or KeyStore(store)
    config = Config(data_dir=str(data_dir), free_quota=20000, trial_quota=50000)
    return Engine(store, keys, config), keys, store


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


def _record(engine, req, assessment, completion_tokens=50, max_tokens=None):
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
        "cost_usd": pricing.cost(req.model, req.prompt_tokens_est, completion_tokens),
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


def _send(engine, key, ts, **kwargs):
    completion_tokens = kwargs.pop("completion_tokens", 50)
    req = _request(key, ts, **kwargs)
    assessment = engine.assess(req)
    event = _record(
        engine,
        req,
        assessment,
        completion_tokens=completion_tokens,
        max_tokens=req.max_tokens,
    )
    return assessment, event


def _baseline(engine, key, hours=range(1, 72, 6), ip=OFFICE_IP, model="gpt-x"):
    for hour in hours:
        assessment, _ = _send(
            engine,
            key,
            T0 + timedelta(hours=hour),
            ip=ip,
            model=model,
            completion_tokens=50,
        )
        assert assessment.decision == "allow"


def _quarantined(engine, account_id):
    view = engine.account_view(account_id)
    return view["keys"][0]["quarantined_until"]


def test_new_network_with_probes_alerts_and_quarantines_key(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    key = keys.lookup(keys.create("dev", "paid", created_at=T0))
    _baseline(engine, key)

    for minute in (0, 3, 6):
        assessment, event = _send(
            engine,
            key,
            T0 + timedelta(hours=80, minutes=minute),
            ip="198.51.100.10",
            country="CA",
            max_tokens=1,
            completion_tokens=1,
        )
        assert assessment.off_home is True
        assert event["probe"] is True

    office_ts = T0 + timedelta(hours=81)
    assessment, _ = _send(engine, key, office_ts, completion_tokens=50)
    assert assessment.decision == "allow"
    assert _quarantined(engine, "dev") == (office_ts + timedelta(hours=24)).isoformat()

    assessment, _ = _send(
        engine,
        key,
        T0 + timedelta(hours=81, minutes=5),
        ip="198.51.102.10",
        country="DE",
        completion_tokens=50,
    )
    assert assessment.decision == "block"
    assert assessment.score == 1.0
    assert assessment.signals == ["quarantined_key"]


def test_keywatch_quarantine_survives_restart(tmp_path):
    engine, keys, store = _engine(tmp_path)
    key = keys.lookup(keys.create("dev", "paid", created_at=T0))
    _baseline(engine, key)
    for minute in (0, 3, 6):
        _send(
            engine,
            key,
            T0 + timedelta(hours=80, minutes=minute),
            ip="198.51.100.10",
            country="CA",
            max_tokens=1,
            completion_tokens=1,
        )
    _send(engine, key, T0 + timedelta(hours=81), completion_tokens=50)

    rebuilt, _, _ = _engine(tmp_path, store=store, keys=keys)
    assessment, _ = _send(
        rebuilt,
        key,
        T0 + timedelta(hours=82),
        ip="198.51.102.10",
        country="DE",
        completion_tokens=50,
    )
    assert assessment.decision == "block"
    assert "quarantined_key" in assessment.signals


def test_sdk_upgrade_and_new_model_same_ua_family_no_alert(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    key = keys.lookup(keys.create("dev", "paid", created_at=T0))
    _baseline(engine, key)

    hour = T0 + timedelta(hours=80)
    for index in range(3):
        assessment, _ = _send(
            engine,
            key,
            hour + timedelta(minutes=index),
            ua="OpenAI/Python 1.40.0",
            model="gpt-new",
            completion_tokens=100,
        )
        assert assessment.decision == "allow"
    _send(engine, key, T0 + timedelta(hours=81), completion_tokens=50)
    assert _quarantined(engine, "dev") is None


def test_rotating_ci_networks_seen_in_baseline_no_alert(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    key = keys.lookup(keys.create("ci", "paid", created_at=T0))
    networks = [f"198.51.{100 + index}.10" for index in range(4)]
    for hour in range(1, 72):
        _send(
            engine,
            key,
            T0 + timedelta(hours=hour),
            ip=networks[hour % 4],
            completion_tokens=50,
        )

    hour = T0 + timedelta(hours=80)
    for index, ip in enumerate(networks):
        completion = 5000 if index == 0 else 50
        assessment, _ = _send(
            engine,
            key,
            hour + timedelta(minutes=index),
            ip=ip,
            max_tokens=completion,
            completion_tokens=completion,
        )
        assert assessment.decision == "allow"
    _send(engine, key, T0 + timedelta(hours=81), ip=networks[0], completion_tokens=50)
    assert _quarantined(engine, "ci") is None


def test_cost_spike_on_new_network_alerts(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    key = keys.lookup(keys.create("dev", "paid", created_at=T0))
    _baseline(engine, key)

    _send(
        engine,
        key,
        T0 + timedelta(hours=80),
        ip="198.51.100.10",
        max_tokens=5000,
        completion_tokens=5000,
    )
    _send(engine, key, T0 + timedelta(hours=81), completion_tokens=50)
    assert _quarantined(engine, "dev") is not None


def test_new_model_majority_on_new_network_alerts(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    key = keys.lookup(keys.create("dev", "paid", created_at=T0))
    _baseline(engine, key)

    _send(
        engine,
        key,
        T0 + timedelta(hours=80),
        ip="198.51.100.10",
        model="gpt-new",
        completion_tokens=100,
    )
    _send(engine, key, T0 + timedelta(hours=81), completion_tokens=50)
    assert _quarantined(engine, "dev") is not None


def test_sweep_crossing_half_hour_boundary_quarantines_all_keys(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    created = T0 - timedelta(days=4)
    account_keys = []
    for index in range(5):
        raw = keys.create(f"sweep-{index}", "paid", created_at=created)
        account_keys.append(keys.lookup(raw))

    probe_minutes = (25, 27, 29, 31, 33)
    for index, minute in enumerate(probe_minutes):
        ts = T0 + timedelta(hours=10, minutes=minute)
        assessment, event = _send(
            engine,
            account_keys[index],
            ts,
            ip="198.51.100.10",
            max_tokens=1,
            completion_tokens=1,
        )
        assert event["probe"] is True
        if index < 4:
            assert _quarantined(engine, f"sweep-{index}") is None

    last_ts = T0 + timedelta(hours=10, minutes=probe_minutes[-1])
    for index in range(5):
        assert (
            _quarantined(engine, f"sweep-{index}")
            == (last_ts + timedelta(hours=24)).isoformat()
        )

    assessment, _ = _send(
        engine,
        account_keys[0],
        last_ts + timedelta(minutes=1),
        ip="198.51.101.10",
        completion_tokens=50,
    )
    assert assessment.decision == "block"
    assert assessment.signals == ["quarantined_key"]


def test_sweep_needs_five_keys_inside_the_sliding_window(tmp_path):
    engine, keys, _ = _engine(tmp_path)
    created = T0 - timedelta(days=4)
    account_keys = []
    for index in range(5):
        raw = keys.create(f"spread-{index}", "paid", created_at=created)
        account_keys.append(keys.lookup(raw))

    probe_minutes = (0, 10, 20, 40, 50)
    for index, minute in enumerate(probe_minutes):
        ts = T0 + timedelta(hours=10, minutes=minute)
        _send(
            engine,
            account_keys[index],
            ts,
            ip="198.51.100.10",
            max_tokens=1,
            completion_tokens=1,
        )
    for index in range(5):
        assert _quarantined(engine, f"spread-{index}") is None
