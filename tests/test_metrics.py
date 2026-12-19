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
def default_metrics():
    signups, usage, truth = synth.build(days=14, accounts=400, seed=7)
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
