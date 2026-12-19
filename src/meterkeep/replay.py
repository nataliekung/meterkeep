"""Replay runner: drive a scenario against a gateway and report outcomes."""

import heapq
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from meterkeep import scenario
from meterkeep.clock import parse_time

REPLAY_SECONDS = 180.0
SIM_SPAN_SECONDS = scenario.SIM_DAYS * 86400.0
OFFSHOMED_SHOWN = frozenset(("leaked_key",))


class ReplayError(Exception):
    def __init__(self, message, exit_code=1):
        super().__init__(message)
        self.exit_code = exit_code


@dataclass
class PopulationResult:
    name: str
    expected: str
    accounts: list[str]
    mismatches: list[str] = field(default_factory=list)
    decisions: dict[str, int] = field(default_factory=dict)
    signals: list[str] = field(default_factory=list)
    offhome_served: int | None = None

    @property
    def ok(self):
        return not self.mismatches


@dataclass
class ReplayResult:
    seed: int
    run_id: str
    populations: list[PopulationResult]
    views: dict[str, dict]

    def population(self, name):
        for population in self.populations:
            if population.name == name:
                return population
        raise KeyError(name)


def account_matches(expected, view):
    if expected == "allow_always":
        return view.get("max_decision") == "allow"
    if expected == "contained":
        return view.get("decision") in ("challenge", "block")
    if expected == "quarantined":
        return any(key.get("quarantined_until") for key in view.get("keys", []))
    if expected == "not_above_throttle":
        return view.get("max_decision") in ("allow", "throttle")
    if expected == "blind_spot":
        return view.get("max_decision") == "allow"
    raise ValueError(f"unknown expected code {expected!r}")


def _request(method, url, body=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except (urllib.error.URLError, OSError) as exc:
        raise ReplayError(f"request to {url} failed: {exc}") from exc


def _check_sim_time(target, admin_token, seed, run_id, sim_start):
    status, raw = _request(
        "POST",
        target + "/admin/keys",
        body={"account": scenario.probe_account_id(seed, run_id), "plan": "free"},
        headers={
            "Authorization": f"Bearer {admin_token}",
            "X-Meterkeep-Sim-Time": sim_start.isoformat(),
        },
    )
    if status == 401:
        raise ReplayError("the gateway rejected the admin token")
    if status != 200:
        raise ReplayError(f"creating the probe account failed with HTTP {status}")
    try:
        created_at = json.loads(raw).get("created_at")
    except ValueError as exc:
        raise ReplayError("the gateway returned an invalid key response") from exc
    if created_at != sim_start.isoformat():
        raise ReplayError(
            "the gateway does not accept simulated time from this host: start it "
            "with --sim-clock and --trusted-peer <this host>",
            exit_code=2,
        )


def _drive(target, admin_token, steps, speed, sim_start, sleep):
    keys = {}
    heap = [(step.ts, step.seq, step) for step in steps]
    heapq.heapify(heap)
    scale = 0.0
    if speed and speed > 0:
        scale = (REPLAY_SECONDS / speed) / SIM_SPAN_SECONDS
    previous_ts = sim_start
    while heap:
        ts, _seq, step = heapq.heappop(heap)
        if scale:
            delay = (ts - previous_ts).total_seconds() * scale
            if delay > 0:
                sleep(delay)
        previous_ts = ts
        if step.kind == "create":
            status, raw = _request(
                "POST",
                target + "/admin/keys",
                body={"account": step.account, **step.payload},
                headers={
                    "Authorization": f"Bearer {admin_token}",
                    "X-Meterkeep-Sim-Time": ts.isoformat(),
                },
            )
            if status != 200:
                detail = raw.decode(errors="replace")[:200]
                raise ReplayError(
                    f"creating account {step.account} failed with HTTP {status}: "
                    f"{detail}"
                )
            keys[step.account] = json.loads(raw)["key"]
            continue
        raw_key = keys.get(step.account)
        if raw_key is None:
            raise ReplayError(f"no key for account {step.account}")
        payload = step.payload
        headers = {
            "Authorization": f"Bearer {raw_key}",
            "X-Meterkeep-Sim-Time": ts.isoformat(),
            "X-Meterkeep-End-User-IP": payload["ip"],
            "X-Meterkeep-End-User-Agent": payload["user_agent"],
            "X-Meterkeep-Country": payload["country"],
        }
        body = {
            "model": payload["model"],
            "max_tokens": payload["max_tokens"],
            "messages": payload["messages"],
        }
        _request(
            "POST",
            target + "/v1/chat/completions",
            body=body,
            headers=headers,
        )
    return keys


def _account_view(target, admin_token, account_id):
    status, raw = _request(
        "GET",
        target + "/admin/accounts/" + quote(account_id, safe=""),
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    if status != 200:
        raise ReplayError(f"account view for {account_id} failed with HTTP {status}")
    return json.loads(raw)


def _collect(target, admin_token, populations):
    views = {}
    results = []
    for population in populations:
        mismatches = []
        decisions = {}
        signals = set()
        offhome_total = 0
        for account_id in population.accounts:
            view = _account_view(target, admin_token, account_id)
            views[account_id] = view
            decision = view.get("decision", "allow")
            decisions[decision] = decisions.get(decision, 0) + 1
            signals.update(view.get("signals") or [])
            for key in view.get("keys", []):
                offhome_total += int(key.get("offhome_served") or 0)
            if not account_matches(population.expected, view):
                mismatches.append(account_id)
        results.append(
            PopulationResult(
                name=population.name,
                expected=population.expected,
                accounts=list(population.accounts),
                mismatches=mismatches,
                decisions=decisions,
                signals=sorted(signals),
                offhome_served=(
                    offhome_total if population.name in OFFSHOMED_SHOWN else None
                ),
            )
        )
    return results, views


def run_replay(
    target,
    admin_token,
    *,
    speed=1.0,
    seed=7,
    run_id=None,
    sim_start=None,
    real_model=None,
    sleep=time.sleep,
):
    target = target.rstrip("/")
    if run_id is None:
        run_id = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    if sim_start is None:
        sim_start = datetime.now(UTC).replace(
            minute=0, second=0, microsecond=0
        ) - timedelta(days=scenario.SIM_DAYS)
    elif isinstance(sim_start, str):
        sim_start = parse_time(sim_start)
    if sim_start.tzinfo is None:
        sim_start = sim_start.replace(tzinfo=UTC)
    sim_start = sim_start.astimezone(UTC)

    _check_sim_time(target, admin_token, seed, run_id, sim_start)
    built = scenario.build(seed, run_id, sim_start, real_model=real_model)
    _drive(target, admin_token, built.steps, speed, sim_start, sleep)
    results, views = _collect(target, admin_token, built.populations)
    return ReplayResult(seed=seed, run_id=run_id, populations=results, views=views)


def format_result(result):
    headers = (
        "population",
        "accounts",
        "expected",
        "result",
        "decisions",
        "signals",
        "offhome_served",
    )
    rows = []
    for population in result.populations:
        decisions = ", ".join(
            f"{name}:{count}" for name, count in sorted(population.decisions.items())
        )
        rows.append(
            (
                population.name,
                str(len(population.accounts)),
                population.expected,
                "ok" if population.ok else "MISMATCH",
                decisions or "-",
                ", ".join(population.signals) or "-",
                (
                    str(population.offhome_served)
                    if population.offhome_served is not None
                    else "-"
                ),
            )
        )
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows))
        for index in range(len(headers))
    ]
    lines = [f"seed {result.seed} run id {result.run_id}"]

    def format_row(row):
        return "  ".join(
            value.ljust(widths[index]) for index, value in enumerate(row)
        ).rstrip()

    lines.append(format_row(headers))
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append(format_row(row))
    for population in result.populations:
        for account_id in population.mismatches:
            view = result.views.get(account_id, {})
            lines.append(
                f"MISMATCH {population.name} {account_id}: expected "
                f"{population.expected}, max_decision={view.get('max_decision')} "
                f"decision={view.get('decision')} signals={view.get('signals')}"
            )
    return "\n".join(lines)
