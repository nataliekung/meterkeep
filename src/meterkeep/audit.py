"""Offline audit: read exported signup and usage logs, run the engine, write a report."""

import csv
import html
import json
from pathlib import Path

from meterkeep.clock import parse_time
from meterkeep.config import Config
from meterkeep.engine import run_offline
from meterkeep.keys import PLANS

SIGNUP_OPTIONAL = (
    "asn",
    "country",
    "user_agent",
    "device_id",
    "payment_fingerprint",
    "tenant",
)
USAGE_OPTIONAL = ("ip", "asn", "country", "user_agent", "prompt_hash", "tenant")

NOT_DETECTABLE = (
    (
        "Slow-drip farms",
        (
            "Spread-out signups on residential networks with human pacing stay "
            "below every per-account threshold, so these logs cannot separate "
            "them from normal growth."
        ),
    ),
    (
        "Card testing",
        (
            "Spotting stolen cards being validated needs payment-network "
            "signals, which these logs do not contain."
        ),
    ),
    (
        "Pay-later bust-out",
        (
            "A customer who behaves normally and then runs up charges before "
            "defaulting is only visible from payment outcomes after the fact."
        ),
    ),
)


def _error(path, line, field, message):
    raise ValueError(f"{path}: line {line}: field '{field}': {message}")


def _iter_rows(path):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open(newline="") as handle:
            reader = csv.DictReader(handle)
            for raw in reader:
                if raw is None:
                    continue
                if all(
                    value is None or str(value).strip() == "" for value in raw.values()
                ):
                    continue
                yield reader.line_num, raw
        return
    if suffix == ".jsonl":
        with path.open() as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"{path}: line {number}: invalid JSON: {exc.msg}"
                    ) from exc
                if not isinstance(row, dict):
                    _error(path, number, "json", "expected an object")
                yield number, row
        return
    raise ValueError(f"{path}: unsupported log format {suffix!r} (use .csv or .jsonl)")


def _text(row, field):
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _require_text(path, line, row, field):
    value = _text(row, field)
    if value is None:
        _error(path, line, field, "required field is missing")
    return value


def _time(path, line, row, field):
    raw = _require_text(path, line, row, field)
    try:
        return parse_time(str(raw)).isoformat()
    except ValueError:
        _error(path, line, field, f"invalid timestamp {raw!r}")


def _number(path, line, row, field, kind, required=False):
    value = _text(row, field)
    if value is None:
        if required:
            _error(path, line, field, "required field is missing")
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        _error(path, line, field, f"invalid number {value!r}")
    if kind is int:
        if not number.is_integer():
            _error(path, line, field, f"invalid integer {value!r}")
        return int(number)
    return number


def load_signups(path):
    rows = []
    seen = {}
    for line, raw in _iter_rows(path):
        row = {
            "account_id": _require_text(path, line, raw, "account_id"),
            "created_at": _time(path, line, raw, "created_at"),
            "email": _require_text(path, line, raw, "email"),
            "ip": _require_text(path, line, raw, "ip"),
        }
        plan = _text(raw, "plan")
        if plan is not None:
            if plan not in PLANS:
                _error(path, line, "plan", f"must be one of {', '.join(PLANS)}")
            row["plan"] = plan
        for field in SIGNUP_OPTIONAL:
            value = _text(raw, field)
            if value is not None:
                row[field] = value
        account_id = row["account_id"]
        if account_id in seen:
            _error(
                path,
                line,
                "account_id",
                f"duplicate account_id (first seen on line {seen[account_id]})",
            )
        seen[account_id] = line
        rows.append(row)
    return rows


def load_usage(path, accounts):
    rows = []
    owners = {}
    for line, raw in _iter_rows(path):
        account_id = _require_text(path, line, raw, "account_id")
        if account_id not in accounts:
            _error(path, line, "account_id", f"unknown account {account_id!r}")
        key_id = _require_text(path, line, raw, "key_id")
        owner = owners.setdefault(key_id, account_id)
        if owner != account_id:
            _error(
                path,
                line,
                "key_id",
                f"key {key_id!r} belongs to both {owner!r} and {account_id!r}",
            )
        row = {
            "ts": _time(path, line, raw, "ts"),
            "account_id": account_id,
            "key_id": key_id,
            "model": _require_text(path, line, raw, "model"),
            "prompt_tokens": _number(
                path, line, raw, "prompt_tokens", int, required=True
            ),
            "completion_tokens": _number(
                path, line, raw, "completion_tokens", int, required=True
            ),
        }
        cost = _number(path, line, raw, "cost_usd", float)
        if cost is not None:
            row["cost_usd"] = cost
        max_tokens = _number(path, line, raw, "max_tokens", int)
        if max_tokens is not None:
            row["max_tokens"] = max_tokens
        status = _number(path, line, raw, "status", int)
        if status is not None:
            row["status"] = status
        for field in USAGE_OPTIONAL:
            value = _text(raw, field)
            if value is not None:
                row[field] = value
        rows.append(row)
    return rows


def load_logs(signups_path, usage_path):
    signups = load_signups(signups_path)
    accounts = {row["account_id"] for row in signups}
    usage = load_usage(usage_path, accounts)
    return signups, usage


def build_findings(findings):
    alerted = []
    for key_id in sorted(findings.alerted_keys):
        detail = findings.key_alerts.get(key_id, {})
        hour = detail.get("hour") or findings.alerted_keys[key_id].replace(
            minute=0, second=0, microsecond=0
        )
        alerted.append(
            {
                "key_id": key_id,
                "hour": hour.isoformat(),
                "signals": list(detail.get("signals", [])),
            }
        )
    return {
        "spend": {
            "total_usd": findings.spend.get("total_usd", 0.0),
            "flagged_usd": findings.spend.get("flagged_usd", 0.0),
            "flagged_share": findings.spend.get("flagged_share", 0.0),
        },
        "flagged_accounts": [
            {
                "account_id": account_id,
                "first_flagged_at": findings.flagged_accounts[account_id].isoformat(),
                "spend_usd": findings.account_spend.get(account_id, 0.0),
            }
            for account_id in sorted(findings.flagged_accounts)
        ],
        "alerted_keys": alerted,
        "groups": sorted(findings.groups, key=lambda group: group["id"]),
        "relays": sorted(
            findings.relays,
            key=lambda row: (row["network"], row["ua_family"]),
        ),
    }


def _e(value):
    return html.escape(str(value), quote=True)


def _money(value):
    if value == 0 or abs(value) >= 1:
        return f"${value:,.2f}"
    return f"${value:.4f}"


def _table(headers, rows):
    if not rows:
        return "<p>None.</p>"
    parts = ["<table><thead><tr>"]
    parts.extend(f"<th>{_e(header)}</th>" for header in headers)
    parts.append("</tr></thead><tbody>")
    for row in rows:
        parts.append("<tr>")
        parts.extend(f"<td>{_e(cell)}</td>" for cell in row)
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


def render_report(findings):
    groups = [
        (
            group["id"],
            group["verdict"] or "none",
            group["size"],
            ", ".join(group["shared"]) or "none",
        )
        for group in findings["groups"]
    ]
    accounts = [
        (row["account_id"], row["first_flagged_at"])
        for row in findings["flagged_accounts"]
    ]
    keys = [
        (
            row["key_id"],
            row["hour"],
            ", ".join(row["signals"]) or "none",
        )
        for row in findings["alerted_keys"]
    ]
    relays = [
        (row["network"], row["ua_family"], row["accounts"], row["hours"])
        for row in findings["relays"]
    ]
    not_detectable = "".join(
        f"<li><strong>{_e(title)}.</strong> {_e(text)}</li>"
        for title, text in NOT_DETECTABLE
    )
    spend = findings["spend"]
    headline = (
        f"Flagged accounts spent {_money(spend['flagged_usd'])} of "
        f"{_money(spend['total_usd'])} in this log "
        f"({spend['flagged_share'] * 100:.1f}%)"
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Meterkeep audit report</title>
<style>
:root {{
  color-scheme: light dark;
  --bg: #ffffff;
  --fg: #1b1f24;
  --muted: #57606a;
  --line: #d0d7de;
  --head: #f6f8fa;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0d1117;
    --fg: #e6edf3;
    --muted: #8b949e;
    --line: #30363d;
    --head: #161b22;
  }}
}}
body {{
  margin: 0 auto;
  max-width: 960px;
  padding: 24px;
  background: var(--bg);
  color: var(--fg);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  line-height: 1.5;
}}
h1, h2 {{ margin-top: 1.6em; }}
h1 {{ margin-top: 0; }}
p {{ color: var(--muted); }}
.headline {{ color: var(--fg); font-size: 17px; font-weight: 600; }}
table {{ border-collapse: collapse; width: 100%; margin: 12px 0; }}
th, td {{
  border: 1px solid var(--line);
  padding: 6px 10px;
  text-align: left;
  vertical-align: top;
}}
th {{ background: var(--head); }}
td {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; }}
</style>
</head>
<body>
<h1>Meterkeep audit report</h1>
<p class="headline">{_e(headline)}</p>
<p>This is the spend that went to accounts Meterkeep flags in this log, not a guaranteed saving.</p>
<p>Flagged {len(findings["flagged_accounts"])} accounts, alerted on
{len(findings["alerted_keys"])} keys, linked {len(findings["groups"])} groups,
detected {len(findings["relays"])} relays.</p>

<h2>Linked groups</h2>
{_table(("Group", "Verdict", "Accounts", "Shared identifiers"), groups)}

<h2>Flagged accounts</h2>
{_table(("Account", "First flagged (UTC)"), accounts)}

<h2>Flagged keys</h2>
{_table(("Key", "Hour (UTC)", "Signals"), keys)}

<h2>Relays</h2>
{_table(("Network", "Client", "Accounts", "Hours active"), relays)}

<h2>Not detectable from these logs</h2>
<ul>{not_detectable}</ul>
</body>
</html>
"""


def run_audit(signups_path, usage_path, out_dir, config=None):
    signups, usage = load_logs(signups_path, usage_path)
    findings = run_offline(signups, usage, config or Config())
    payload = build_findings(findings)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "findings.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n"
    )
    (out / "report.html").write_text(render_report(payload))
    return payload
