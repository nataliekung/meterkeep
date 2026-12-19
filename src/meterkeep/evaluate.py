"""Detector metrics against synthetic ground truth."""

import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from meterkeep.clock import parse_time
from meterkeep.config import Config
from meterkeep.engine import run_offline
from meterkeep.identity import network_of
from meterkeep.synth import ABUSE_LABELS, BLIND_SPOT_LABEL

RECALL_TARGET = 0.80
FP_TARGET = 0.02
LAG_TARGET_MINUTES = 60.0
NAIVE_FP_FLOOR = 0.02


@dataclass
class Metrics:
    account_recall: float
    account_fp_rate: float
    recall_by_type: dict[str, float]
    stolen_recall: float
    stolen_fp_rate: float
    median_lag_minutes: float | None
    naive_shared_24_fp_rate: float
    slow_drip_caught: int
    slow_drip_total: int
    flagged_by_label: dict[str, list[str]] = field(default_factory=dict)
    alerted_keys_by_label: dict[str, list[str]] = field(default_factory=dict)
    targets_met: dict[str, bool] = field(default_factory=dict)
    hard: bool = False

    @property
    def all_targets_met(self):
        return bool(self.targets_met) and all(self.targets_met.values())


def load_data(data_dir):
    root = Path(data_dir)
    signups = [
        json.loads(line)
        for line in (root / "signups.jsonl").read_text().splitlines()
        if line.strip()
    ]
    usage = [
        json.loads(line)
        for line in (root / "usage.jsonl").read_text().splitlines()
        if line.strip()
    ]
    truth = json.loads((root / "truth.json").read_text())
    return signups, usage, truth


def evaluate(signups, usage, truth, config=None):
    findings = run_offline(signups, usage, config or Config())
    labels = truth["accounts"]
    key_truth = truth["keys"]

    abuse = [account for account, label in labels.items() if label in ABUSE_LABELS]
    benign = [
        account
        for account, label in labels.items()
        if label not in ABUSE_LABELS and label != BLIND_SPOT_LABEL
    ]
    slow_drip = [
        account for account, label in labels.items() if label == BLIND_SPOT_LABEL
    ]

    abuse_detected = sum(1 for account in abuse if account in findings.flagged_accounts)
    benign_flagged = sum(
        1 for account in benign if account in findings.flagged_accounts
    )
    account_recall = abuse_detected / len(abuse) if abuse else 0.0
    account_fp_rate = benign_flagged / len(benign) if benign else 0.0

    recall_by_type = {}
    for label in ABUSE_LABELS:
        members = [account for account in abuse if labels[account] == label]
        if not members:
            continue
        detected = sum(1 for account in members if account in findings.flagged_accounts)
        recall_by_type[label] = detected / len(members)

    stolen = [key for key, info in key_truth.items() if info.get("stolen")]
    clean = [key for key, info in key_truth.items() if not info.get("stolen")]
    stolen_detected = [key for key in stolen if key in findings.alerted_keys]
    clean_alerted = [key for key in clean if key in findings.alerted_keys]
    stolen_recall = len(stolen_detected) / len(stolen) if stolen else 0.0
    stolen_fp_rate = len(clean_alerted) / len(clean) if clean else 0.0
    lags = []
    for key in stolen_detected:
        theft_time = key_truth[key].get("theft_time")
        if not theft_time:
            continue
        delta = findings.alerted_keys[key] - parse_time(theft_time)
        lags.append(delta.total_seconds() / 60.0)
    median_lag = statistics.median(lags) if lags else None

    network_counts = {}
    for row in signups:
        ip = row.get("ip")
        if ip:
            network = network_of(ip)
            network_counts[network] = network_counts.get(network, 0) + 1
    shared_accounts = {
        row["account_id"]
        for row in signups
        if row.get("ip") and network_counts[network_of(row["ip"])] > 1
    }
    naive_fp = (
        sum(1 for account in benign if account in shared_accounts) / len(benign)
        if benign
        else 0.0
    )
    slow_caught = sum(
        1 for account in slow_drip if account in findings.flagged_accounts
    )

    flagged_by_label = {}
    alerted_keys_by_label = {}
    for account, label in labels.items():
        if account in findings.flagged_accounts:
            flagged_by_label.setdefault(label, []).append(account)
    for key, info in key_truth.items():
        if key in findings.alerted_keys:
            account = info.get("account_id")
            label = labels.get(account, "unknown")
            alerted_keys_by_label.setdefault(label, []).append(key)

    targets = {
        "account_recall": account_recall >= RECALL_TARGET,
        "account_fp": account_fp_rate <= FP_TARGET,
        "stolen_recall": stolen_recall >= RECALL_TARGET,
        "stolen_fp": stolen_fp_rate <= FP_TARGET,
        "median_lag": median_lag is not None and median_lag <= LAG_TARGET_MINUTES,
        "naive_shared_24_fp": naive_fp > NAIVE_FP_FLOOR,
        "slow_drip_blind_spot": slow_caught == 0,
    }
    for label, recall in recall_by_type.items():
        targets[f"recall:{label}"] = recall >= RECALL_TARGET

    return Metrics(
        account_recall=account_recall,
        account_fp_rate=account_fp_rate,
        recall_by_type=recall_by_type,
        stolen_recall=stolen_recall,
        stolen_fp_rate=stolen_fp_rate,
        median_lag_minutes=median_lag,
        naive_shared_24_fp_rate=naive_fp,
        slow_drip_caught=slow_caught,
        slow_drip_total=len(slow_drip),
        flagged_by_label=flagged_by_label,
        alerted_keys_by_label=alerted_keys_by_label,
        targets_met=targets,
        hard=bool(truth.get("hard")),
    )


def _status(ok):
    return "ok" if ok else "MISS"


def format_metrics(metrics):
    lines = [
        (
            f"account recall: {metrics.account_recall:.3f} "
            f"(target >= {RECALL_TARGET:.2f}) "
            f"{_status(metrics.account_recall >= RECALL_TARGET)}"
        ),
        (
            f"account false-positive rate: {metrics.account_fp_rate:.4f} "
            f"(target <= {FP_TARGET:.2f}) "
            f"{_status(metrics.account_fp_rate <= FP_TARGET)}"
        ),
    ]
    for label, recall in sorted(metrics.recall_by_type.items()):
        lines.append(
            f"recall {label}: {recall:.3f} "
            f"(target >= {RECALL_TARGET:.2f}) {_status(recall >= RECALL_TARGET)}"
        )
    lines.append(
        f"stolen-key recall: {metrics.stolen_recall:.3f} "
        f"(target >= {RECALL_TARGET:.2f}) "
        f"{_status(metrics.stolen_recall >= RECALL_TARGET)}"
    )
    lines.append(
        f"stolen-key false-positive rate: {metrics.stolen_fp_rate:.4f} "
        f"(target <= {FP_TARGET:.2f}) "
        f"{_status(metrics.stolen_fp_rate <= FP_TARGET)}"
    )
    lag = (
        "n/a"
        if metrics.median_lag_minutes is None
        else f"{metrics.median_lag_minutes:.1f}"
    )
    lag_ok = (
        metrics.median_lag_minutes is not None
        and metrics.median_lag_minutes <= LAG_TARGET_MINUTES
    )
    lines.append(
        f"median alert lag minutes: {lag} "
        f"(target <= {LAG_TARGET_MINUTES:.0f}) {_status(lag_ok)}"
    )
    lines.append(
        f"naive shared /24 false-positive rate: "
        f"{metrics.naive_shared_24_fp_rate:.4f} "
        f"(target > {NAIVE_FP_FLOOR:.2f}) "
        f"{_status(metrics.naive_shared_24_fp_rate > NAIVE_FP_FLOOR)}"
    )
    lines.append(
        f"slow-drip accounts caught: {metrics.slow_drip_caught} "
        f"of {metrics.slow_drip_total} (target 0) "
        f"{_status(metrics.slow_drip_caught == 0)}"
    )
    if metrics.hard:
        lines.append("hard set: yes")
    if metrics.all_targets_met:
        lines.append("all targets met")
    elif metrics.hard:
        missed = sorted(name for name, ok in metrics.targets_met.items() if not ok)
        lines.append("targets missed: " + ", ".join(missed))
    else:
        lines.append("targets not met")
    return "\n".join(lines)
