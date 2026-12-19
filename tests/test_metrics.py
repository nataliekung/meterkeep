import json

import pytest

from meterkeep import evaluate, synth
from meterkeep.cli import main

ZERO_ALERT_LABELS = (
    "traveller",
    "steady_growth",
    "health_check",
    "sdk_upgrade",
    "rotating_ci",
)


@pytest.fixture(scope="session")
def default_dataset():
    return synth.build(days=14, accounts=400, seed=7)


@pytest.fixture(scope="session")
def default_metrics(default_dataset):
    signups, usage, truth = default_dataset
    return evaluate.evaluate(signups, usage, truth)


@pytest.fixture(scope="session")
def full_metrics():
    signups, usage, truth = synth.build(days=30, accounts=1400, seed=7)
    return evaluate.evaluate(signups, usage, truth)


def test_account_recall_and_false_positives(default_metrics):
    metrics = default_metrics
    assert metrics.account_recall >= 0.80
    assert metrics.account_fp_rate <= 0.02


def test_recall_per_abuse_type(default_metrics):
    metrics = default_metrics
    assert metrics.recall_by_type
    for label, recall in metrics.recall_by_type.items():
        assert recall >= 0.80, label


def test_naive_shared_24_rule_false_positives(default_metrics):
    assert default_metrics.naive_shared_24_fp_rate > 0.02


def test_stolen_key_metrics(default_metrics):
    metrics = default_metrics
    assert metrics.stolen_recall >= 0.80
    assert metrics.stolen_fp_rate <= 0.02
    assert metrics.median_lag_minutes is not None
    assert metrics.median_lag_minutes <= 60.0


def test_zero_alerts_on_lookalike_populations(default_metrics):
    metrics = default_metrics
    for label in ZERO_ALERT_LABELS:
        assert metrics.flagged_by_label.get(label, []) == [], label
        assert metrics.alerted_keys_by_label.get(label, []) == [], label


def test_slow_drip_blind_spot(default_metrics):
    metrics = default_metrics
    assert metrics.slow_drip_total > 0
    assert metrics.slow_drip_caught == 0


def test_mobile_carrier_nat_not_flagged(default_dataset, default_metrics):
    _signups, _usage, truth = default_dataset
    mobile = [
        account
        for account, label in truth["accounts"].items()
        if label == "mobile_carrier_nat"
    ]
    assert mobile
    assert default_metrics.flagged_by_label.get("mobile_carrier_nat", []) == []


def test_recall_per_farm_shape(default_dataset, default_metrics):
    _signups, _usage, truth = default_dataset
    flagged = set(default_metrics.flagged_by_label.get("farm", []))
    for shape in ("farm-burn-", "farm-relay-"):
        members = [
            account
            for account, label in truth["accounts"].items()
            if label == "farm" and account.startswith(shape)
        ]
        assert members, shape
        recall = sum(1 for account in members if account in flagged) / len(members)
        assert recall >= 0.80, (shape, recall)


def test_synthetic_populations_present(default_dataset):
    _signups, usage, truth = default_dataset
    labels = truth["accounts"]
    present = set(labels.values())
    expected = {
        "campus",
        "office_nat",
        "family",
        "reregistration",
        "traveller",
        "health_check",
        "sdk_upgrade",
        "rotating_ci",
        "vpn",
        "nightly_batch",
        "workshop",
        "steady_growth",
        "slow_drip",
        "normal",
        "farm",
        "trial_cycling",
        "relay",
        "stolen_key",
    }
    assert expected <= present, expected - present
    sdk_models = {
        row["model"] for row in usage if labels[row["account_id"]] == "sdk_upgrade"
    }
    assert {"mock/small", "mock/large"} <= sdk_models


def test_default_dataset_meets_every_target(default_metrics):
    metrics = default_metrics
    assert metrics.all_targets_met, metrics.targets_met
    text = evaluate.format_metrics(metrics)
    assert "all targets met" in text
    for label in metrics.recall_by_type:
        assert label in text


def test_synth_files_and_eval_cli(tmp_path, capsys):
    out = tmp_path / "synth"
    code = main(
        [
            "synth",
            "--days",
            "4",
            "--accounts",
            "200",
            "--seed",
            "7",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    signups = [
        json.loads(line) for line in (out / "signups.jsonl").read_text().splitlines()
    ]
    usage = [
        json.loads(line) for line in (out / "usage.jsonl").read_text().splitlines()
    ]
    truth = json.loads((out / "truth.json").read_text())
    assert len(signups) == 200
    assert len(truth["accounts"]) == 200
    assert set(truth["accounts"]) == {row["account_id"] for row in signups}
    required_signup = {"account_id", "created_at", "email", "ip"}
    assert all(required_signup <= set(row) for row in signups)
    required_usage = {
        "ts",
        "account_id",
        "key_id",
        "model",
        "prompt_tokens",
        "completion_tokens",
        "ip",
        "country",
        "user_agent",
        "max_tokens",
        "prompt_hash",
        "status",
    }
    assert usage
    assert all(required_usage <= set(row) for row in usage)
    owners = {}
    for row in usage:
        assert owners.setdefault(row["key_id"], row["account_id"]) == row["account_id"]
    assert len(truth["keys"]) == len(owners)
    assert any(info["stolen"] for info in truth["keys"].values())
    stolen = [info for info in truth["keys"].values() if info["stolen"]]
    assert all(info["theft_time"] for info in stolen)

    capsys.readouterr()
    code = main(["eval", "--data", str(out)])
    output = capsys.readouterr().out
    assert code in (0, 1)
    assert "account recall" in output


def test_hard_synth_labels_and_eval_output(tmp_path, capsys):
    out = tmp_path / "hard"
    code = main(
        [
            "synth",
            "--hard",
            "--days",
            "7",
            "--accounts",
            "300",
            "--seed",
            "7",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    truth = json.loads((out / "truth.json").read_text())
    labels = set(truth["accounts"].values())
    for label in ("stealth_farm", "quiet_theft", "small_office", "noisy_normal"):
        assert label in labels, label
    quiet_keys = [
        key
        for key, info in truth["keys"].items()
        if info.get("stolen")
        and truth["accounts"].get(info["account_id"]) == "quiet_theft"
    ]
    assert quiet_keys
    assert all(truth["keys"][key].get("theft_time") for key in quiet_keys)

    capsys.readouterr()
    code = main(["eval", "--data", str(out)])
    output = capsys.readouterr().out
    assert code == 0
    assert "hard set: yes" in output
    for line in (
        "account recall:",
        "account false-positive rate:",
        "recall farm:",
        "recall trial_cycling:",
        "recall relay:",
        "recall stolen_key:",
        "recall stealth_farm:",
        "recall quiet_theft:",
        "stolen-key recall:",
        "stolen-key false-positive rate:",
        "median alert lag minutes:",
        "naive shared /24 false-positive rate:",
        "slow-drip accounts caught:",
    ):
        assert line in output, line


@pytest.mark.slow
def test_full_scale_metrics(full_metrics):
    metrics = full_metrics
    signups, usage, _truth = synth.build(days=30, accounts=1400, seed=7)
    assert len(signups) == 1400
    assert len(usage) < 300_000
    assert metrics.all_targets_met, metrics.targets_met
    assert metrics.slow_drip_caught == 0
    for label in ZERO_ALERT_LABELS:
        assert metrics.flagged_by_label.get(label, []) == [], label
        assert metrics.alerted_keys_by_label.get(label, []) == [], label
