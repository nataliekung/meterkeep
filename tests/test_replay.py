import threading
from datetime import UTC, datetime

import pytest

from meterkeep import replay, scenario
from meterkeep.clock import parse_time
from meterkeep.config import Config
from meterkeep.gateway import make_server
from meterkeep.store import Store

SIM_START = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def test_every_account_matches_expected_code(replay_run):
    for population in replay_run.result.populations:
        assert population.ok, (population.name, population.mismatches)


def test_leaked_key_office_requests_stay_allow(replay_run):
    account_id = replay_run.result.population("leaked_key").accounts[0]
    events = [
        event
        for event in Store(replay_run.data_dir).read("events")
        if event["account_id"] == account_id
    ]
    office_network = events[0]["network"]
    office_events = [event for event in events if event["network"] == office_network]
    assert office_events
    assert all(event["decision"] == "allow" for event in office_events)

    quarantine_starts = [
        parse_time(event["ts"])
        for event in events
        if event["off_home"] and event["decision"] in ("challenge", "block")
    ]
    assert quarantine_starts
    first_quarantine = min(quarantine_starts)
    during_quarantine = [
        event for event in office_events if parse_time(event["ts"]) > first_quarantine
    ]
    assert during_quarantine
    assert all(event["decision"] == "allow" for event in during_quarantine)


def test_slow_drip_farm_is_a_documented_blind_spot(replay_run):
    """A slow-drip farm cannot be seen in per-app logs: each account has its
    own residential network, a normal browser, human pacing, low spend under
    half the quota and no shared strong identifier, so the gateway has no
    signal that links the accounts or flags any of them."""
    population = replay_run.result.population("slow_drip")
    assert population.expected == "blind_spot"
    assert population.ok
    for account_id in population.accounts:
        view = replay_run.result.views[account_id]
        assert view["max_decision"] == "allow"


def test_scraped_key_contained_on_first_request(replay_run):
    population = replay_run.result.population("scraped_key")
    assert population.expected == "contained_first_request"
    assert population.ok, population.mismatches
    assert population.offhome_served == 0
    account_id = population.accounts[0]
    view = replay_run.result.views[account_id]
    first = view["keys"][0]["first_offhome"]
    assert first["decision"] == "block"
    assert "canary_match" in first["signals"]


def test_leaked_key_offhome_served_is_nonzero(replay_run):
    population = replay_run.result.population("leaked_key")
    assert population.offhome_served is not None
    assert population.offhome_served > 0


def test_build_is_deterministic():
    first = scenario.build(7, "run-a", SIM_START)
    second = scenario.build(7, "run-a", SIM_START)
    assert first.steps == second.steps


def _identifiers(built):
    values = set()
    for step in built.steps:
        if step.kind == "create":
            for name in ("email", "device_id", "payment_fingerprint", "ip"):
                if step.payload.get(name):
                    values.add(step.payload[name])
        else:
            values.add(step.payload["ip"])
    return values


def test_two_run_ids_share_no_identifiers():
    first = scenario.build(7, "run-a", SIM_START)
    second = scenario.build(7, "run-b", SIM_START)
    assert _identifiers(first).isdisjoint(_identifiers(second))


def test_scenario_has_at_most_5000_steps():
    built = scenario.build(7, "run-a", SIM_START)
    assert len(built.steps) <= scenario.MAX_STEPS


def test_fixture_run_takes_under_40_seconds(replay_run):
    assert replay_run.elapsed < 40


def test_explicit_every_account_matches_expected_code(explicit_replay_run):
    for population in explicit_replay_run.result.populations:
        assert population.ok, (population.name, population.mismatches)


def test_silent_run_has_no_rotations(replay_run):
    for name in ("farm", "relay"):
        assert replay_run.result.population(name).rotations == 0


def test_explicit_run_rotates_and_spends_more_than_silent(
    replay_run, explicit_replay_run
):
    silent = replay_run.result
    explicit = explicit_replay_run.result
    rotations = sum(explicit.population(name).rotations for name in ("farm", "relay"))
    assert rotations >= 3
    for name in ("farm", "relay"):
        silent_cost = silent.population(name).attacker_cost_usd
        explicit_cost = explicit.population(name).attacker_cost_usd
        assert silent_cost is not None and explicit_cost is not None
        assert silent_cost > 0
        assert silent_cost <= 0.5 * explicit_cost


def test_no_normal_or_lookalike_account_above_allow_in_either_run(
    replay_run, explicit_replay_run
):
    for run in (replay_run, explicit_replay_run):
        for population in run.result.populations:
            if population.expected != "allow_always":
                continue
            for account_id in population.accounts:
                view = run.result.views[account_id]
                assert view["max_decision"] == "allow", (
                    population.name,
                    account_id,
                    view,
                )


def test_table_has_rotations_and_attacker_cost_columns(replay_run, explicit_replay_run):
    text = replay.format_result(explicit_replay_run.result)
    assert "rotations" in text
    assert "attacker_cost_usd" in text


def test_replay_guard_rejects_gateway_without_sim_clock(tmp_path):
    data_dir = tmp_path / "data"
    config = Config(
        data_dir=str(data_dir),
        admin_token="devtoken",
        upstream="mock",
        mode="enforce",
        sim_clock=False,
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
    target = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(replay.ReplayError) as caught:
            replay.run_replay(
                target,
                "devtoken",
                speed=0,
                seed=7,
                run_id="guard-run",
                sim_start=SIM_START,
            )
        assert caught.value.exit_code == 2
        assert "does not accept simulated time" in str(caught.value)
    finally:
        server.shutdown()
        server.server_close()


def test_trial_cycler_matches_trial_cycling_group(replay_run):
    population = replay_run.result.population("trial_cycler")
    assert population.expected == "trial_cycling_group"
    assert population.ok, population.mismatches
    for account_id in population.accounts:
        view = replay_run.result.views[account_id]
        assert view["group"]["verdict"] == "trial_cycling"


def test_sim_start_defaults_and_floors_to_midnight():
    now = datetime(2026, 12, 19, 13, 45, tzinfo=UTC)
    assert replay.sim_start_time(None, now=now) == datetime(
        2026, 12, 15, 0, 0, tzinfo=UTC
    )
    assert replay.sim_start_time("2026-12-01T13:30:00Z") == SIM_START
    assert replay.sim_start_time(datetime(2026, 12, 1, 13, 30, tzinfo=UTC)) == SIM_START


def test_run_replay_floors_sim_start_before_guard(monkeypatch):
    seen = {}

    def fake_check(target, admin_token, seed, run_id, sim_start):
        seen["sim_start"] = sim_start
        raise replay.ReplayError("stop", exit_code=2)

    monkeypatch.setattr(replay, "_check_sim_time", fake_check)
    with pytest.raises(replay.ReplayError):
        replay.run_replay(
            "http://127.0.0.1:1",
            "token",
            speed=0,
            seed=7,
            run_id="floored",
            sim_start="2026-12-01T13:30:00Z",
        )
    assert seen["sim_start"] == SIM_START


def test_floored_start_keeps_daily_drains_on_one_utc_date():
    built = scenario.build(7, "floored", replay.sim_start_time("2026-12-01T13:30:00Z"))
    dates_by_account = {}
    for step in built.steps:
        if step.kind != "request":
            continue
        dates_by_account.setdefault(step.account, set()).add(step.ts.date())
    for population in built.populations:
        if population.name not in ("farm", "trial_cycler"):
            continue
        expected_days = 1 if population.name == "trial_cycler" else 3
        for account_id in population.accounts:
            assert len(dates_by_account[account_id]) == expected_days


def test_signals_column_is_union_of_signals_seen(replay_run):
    leaked = replay_run.result.population("leaked_key")
    assert "key_probed" in leaked.signals
    assert "quarantined_key" in leaked.signals
    scraped = replay_run.result.population("scraped_key")
    assert "canary_match" in scraped.signals


def test_top_accounts_covers_all_populations(replay_run):
    top = replay_run.snapshot["top_accounts"]
    assert len(top) == 20
    top_ids = {entry["account_id"] for entry in top}
    for name in ("farm", "relay", "leaked_key", "scraped_key"):
        accounts = set(replay_run.result.population(name).accounts)
        assert top_ids & accounts, name


def test_saved_avoided_real_is_zero_and_refused_mock_is_simulated(replay_run):
    assert replay_run.snapshot["saved"]["avoided_usd"]["real"] == 0
    events = Store(replay_run.data_dir).read("events")
    refused = [
        event
        for event in events
        if event["served"] == "refused" and event["model"].startswith("mock/")
    ]
    assert refused
    assert all(event["simulated"] is True for event in refused)
