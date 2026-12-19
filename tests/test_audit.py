import csv
import json

from meterkeep import evaluate, synth
from meterkeep.audit import load_logs
from meterkeep.cli import main

SCRIPT_ACCOUNT = "<script>alert(1)</script>"


def _farm_rows():
    signups = []
    usage = []
    for index, account_id in enumerate((SCRIPT_ACCOUNT, "acc-2", "acc-3")):
        ip = f"203.0.113.{index + 1}"
        signups.append(
            {
                "account_id": account_id,
                "created_at": "2026-12-01T00:00:00",
                "email": f"user{index}@example.com",
                "ip": ip,
                "plan": "free",
                "device_id": "shared-device-raw",
                "payment_fingerprint": "raw-fp-value",
            }
        )
        for minute, prompt_tokens in ((10, 20000), (20, 10)):
            usage.append(
                {
                    "ts": f"2026-12-01T00:{minute:02d}:00",
                    "account_id": account_id,
                    "key_id": f"key-{index}",
                    "model": "mock/small",
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": 1,
                    "max_tokens": 64,
                    "ip": ip,
                    "country": "US",
                    "user_agent": "Mozilla/5.0",
                    "status": 200,
                }
            )
    return signups, usage


def _write_rows(path, rows, fmt):
    if fmt == "jsonl":
        path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
        return
    fields = sorted({key for row in rows for key in row})
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fields})


def _run_audit(tmp_path, signups, usage, fmt):
    signups_path = tmp_path / f"signups.{fmt}"
    usage_path = tmp_path / f"usage.{fmt}"
    _write_rows(signups_path, signups, fmt)
    _write_rows(usage_path, usage, fmt)
    out = tmp_path / f"report-{fmt}"
    code = main(
        [
            "audit",
            "--signups",
            str(signups_path),
            "--usage",
            str(usage_path),
            "--out",
            str(out),
        ]
    )
    return code, out


def test_csv_and_jsonl_inputs_produce_same_findings(tmp_path):
    signups, usage = _farm_rows()
    code_csv, out_csv = _run_audit(tmp_path, signups, usage, "csv")
    code_jsonl, out_jsonl = _run_audit(tmp_path, signups, usage, "jsonl")
    assert code_csv == 0
    assert code_jsonl == 0
    findings_csv = json.loads((out_csv / "findings.json").read_text())
    findings_jsonl = json.loads((out_jsonl / "findings.json").read_text())
    assert findings_csv == findings_jsonl
    assert {row["account_id"] for row in findings_csv["flagged_accounts"]} == {
        SCRIPT_ACCOUNT,
        "acc-2",
        "acc-3",
    }
    assert findings_csv["groups"]
    group = findings_csv["groups"][0]
    assert group["verdict"] == "farm"
    assert "device_id" in group["shared"]


def test_report_escapes_strings_and_hides_secrets(tmp_path):
    signups, usage = _farm_rows()
    code, out = _run_audit(tmp_path, signups, usage, "jsonl")
    assert code == 0
    report = (out / "report.html").read_text()
    findings = (out / "findings.json").read_text()
    assert "<script>alert(1)</script>" not in report
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in report
    for secret in (
        "user0@example.com",
        "shared-device-raw",
        "raw-fp-value",
    ):
        assert secret not in report
        assert secret not in findings
    for heading in (
        "Linked groups",
        "Flagged keys",
        "Relays",
        "Not detectable from these logs",
    ):
        assert heading in report
    lowered = report.lower()
    assert "slow-drip farms" in lowered
    assert "card testing" in lowered
    assert "pay-later bust-out" in lowered


def test_naive_timestamps_are_utc(tmp_path):
    signups, usage = _farm_rows()
    signups_path = tmp_path / "signups.jsonl"
    usage_path = tmp_path / "usage.jsonl"
    _write_rows(signups_path, signups, "jsonl")
    _write_rows(usage_path, usage, "jsonl")
    loaded_signups, loaded_usage = load_logs(signups_path, usage_path)
    assert all(row["created_at"].endswith("+00:00") for row in loaded_signups)
    assert all(row["ts"].endswith("+00:00") for row in loaded_usage)
    code, out = _run_audit(tmp_path, signups, usage, "jsonl")
    assert code == 0
    findings = json.loads((out / "findings.json").read_text())
    assert all(
        row["first_flagged_at"].endswith("+00:00")
        for row in findings["flagged_accounts"]
    )


def test_duplicate_signup_account_refused_with_line(tmp_path, capsys):
    signups, usage = _farm_rows()
    signups.append(dict(signups[0]))
    signups_path = tmp_path / "signups.csv"
    usage_path = tmp_path / "usage.csv"
    _write_rows(signups_path, signups, "csv")
    _write_rows(usage_path, usage, "csv")
    code = main(
        [
            "audit",
            "--signups",
            str(signups_path),
            "--usage",
            str(usage_path),
            "--out",
            str(tmp_path / "report"),
        ]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "signups.csv" in err
    assert "line 5" in err
    assert "account_id" in err


def test_key_with_two_accounts_refused_with_line(tmp_path, capsys):
    signups, usage = _farm_rows()
    usage[2]["key_id"] = usage[0]["key_id"]
    signups_path = tmp_path / "signups.jsonl"
    usage_path = tmp_path / "usage.jsonl"
    _write_rows(signups_path, signups, "jsonl")
    _write_rows(usage_path, usage, "jsonl")
    code = main(
        [
            "audit",
            "--signups",
            str(signups_path),
            "--usage",
            str(usage_path),
            "--out",
            str(tmp_path / "report"),
        ]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "usage.jsonl" in err
    assert "line 3" in err
    assert "key_id" in err


def test_missing_required_field_refused_with_line(tmp_path, capsys):
    signups, usage = _farm_rows()
    del signups[0]["email"]
    signups_path = tmp_path / "signups.jsonl"
    usage_path = tmp_path / "usage.jsonl"
    _write_rows(signups_path, signups, "jsonl")
    _write_rows(usage_path, usage, "jsonl")
    code = main(
        [
            "audit",
            "--signups",
            str(signups_path),
            "--usage",
            str(usage_path),
            "--out",
            str(tmp_path / "report"),
        ]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "signups.jsonl" in err
    assert "line 1" in err
    assert "email" in err


def test_synth_findings_match_eval(tmp_path):
    signups, usage, truth = synth.build(days=4, accounts=200, seed=7)
    code, out = _run_audit(tmp_path, signups, usage, "jsonl")
    assert code == 0
    findings = json.loads((out / "findings.json").read_text())
    metrics = evaluate.evaluate(signups, usage, truth)
    eval_flagged = {
        account
        for accounts in metrics.flagged_by_label.values()
        for account in accounts
    }
    eval_alerted = {
        key for keys in metrics.alerted_keys_by_label.values() for key in keys
    }
    assert {row["account_id"] for row in findings["flagged_accounts"]} == eval_flagged
    assert {row["key_id"] for row in findings["alerted_keys"]} == eval_alerted
