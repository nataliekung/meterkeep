import json

import pytest

from meterkeep.audit import run_audit


def _spend_log():
    signups = []
    usage = []
    for index, account_id in enumerate(("farm-1", "farm-2", "farm-3")):
        ip = f"203.0.113.{index + 1}"
        signups.append(
            {
                "account_id": account_id,
                "created_at": "2026-12-01T00:00:00",
                "email": f"farm{index}@example.com",
                "ip": ip,
                "plan": "free",
                "device_id": "shared-device",
            }
        )
        usage.append(
            {
                "ts": "2026-12-01T00:10:00",
                "account_id": account_id,
                "key_id": f"key-farm-{index}",
                "model": "mock/small",
                "prompt_tokens": 20000,
                "completion_tokens": 1,
                "cost_usd": 0.25,
                "ip": ip,
                "country": "US",
                "user_agent": "Mozilla/5.0",
            }
        )
        usage.append(
            {
                "ts": "2026-12-01T00:20:00",
                "account_id": account_id,
                "key_id": f"key-farm-{index}",
                "model": "mock/small",
                "prompt_tokens": 10,
                "completion_tokens": 1,
                "cost_usd": 0.0625,
                "ip": ip,
                "country": "US",
                "user_agent": "Mozilla/5.0",
            }
        )
    signups.append(
        {
            "account_id": "normal-1",
            "created_at": "2026-12-01T00:00:00",
            "email": "normal@example.com",
            "ip": "198.51.100.7",
            "plan": "free",
        }
    )
    usage.append(
        {
            "ts": "2026-12-01T00:30:00",
            "account_id": "normal-1",
            "key_id": "key-normal",
            "model": "mock/small",
            "prompt_tokens": 100,
            "completion_tokens": 1,
            "cost_usd": 0.0625,
            "ip": "198.51.100.7",
            "country": "US",
            "user_agent": "Mozilla/5.0",
        }
    )
    return signups, usage


def _write(tmp_path, signups, usage):
    signups_path = tmp_path / "signups.jsonl"
    usage_path = tmp_path / "usage.jsonl"
    signups_path.write_text("".join(json.dumps(row) + "\n" for row in signups))
    usage_path.write_text("".join(json.dumps(row) + "\n" for row in usage))
    return signups_path, usage_path


def test_audit_spend_totals_and_share(tmp_path):
    signups, usage = _spend_log()
    signups_path, usage_path = _write(tmp_path, signups, usage)
    out = tmp_path / "report"
    run_audit(signups_path, usage_path, out)
    findings = json.loads((out / "findings.json").read_text())
    assert findings["spend"] == {
        "total_usd": 1.0,
        "flagged_usd": 0.9375,
        "flagged_share": 0.9375,
    }
    flagged = {row["account_id"]: row for row in findings["flagged_accounts"]}
    assert set(flagged) == {"farm-1", "farm-2", "farm-3"}
    assert all(row["spend_usd"] == 0.3125 for row in flagged.values())
    assert len(findings["groups"]) == 1
    group = findings["groups"][0]
    assert group["verdict"] == "farm"
    assert group["spend_usd"] == 0.9375


def test_audit_prices_missing_cost_from_model_table(tmp_path):
    signups = [
        {
            "account_id": "normal-1",
            "created_at": "2026-12-01T00:00:00",
            "email": "normal@example.com",
            "ip": "198.51.100.7",
            "plan": "free",
        }
    ]
    usage = [
        {
            "ts": "2026-12-01T00:30:00",
            "account_id": "normal-1",
            "key_id": "key-normal",
            "model": "mock/small",
            "prompt_tokens": 1_000_000,
            "completion_tokens": 0,
            "ip": "198.51.100.7",
            "country": "US",
            "user_agent": "Mozilla/5.0",
        }
    ]
    signups_path, usage_path = _write(tmp_path, signups, usage)
    out = tmp_path / "report"
    run_audit(signups_path, usage_path, out)
    findings = json.loads((out / "findings.json").read_text())
    assert findings["spend"]["total_usd"] == pytest.approx(0.10)
    assert findings["spend"]["flagged_usd"] == 0.0
    assert findings["spend"]["flagged_share"] == 0.0


def test_report_headline_and_escaped_spend_note(tmp_path):
    signups, usage = _spend_log()
    signups_path, usage_path = _write(tmp_path, signups, usage)
    out = tmp_path / "report"
    run_audit(signups_path, usage_path, out)
    report = (out / "report.html").read_text()
    assert "Flagged accounts spent $0.9375 of $1.00 in this log (93.8%)" in report
    assert "not a guaranteed saving" in report
    assert report.index("Flagged accounts spent") < report.index("Linked groups")
    for secret in ("farm0@example.com", "normal@example.com", "shared-device"):
        assert secret not in report
