"""Replay runner: drive a scenario against a gateway and report outcomes."""

import hashlib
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
from meterkeep.identity import network_of

REPLAY_SECONDS = 180.0
SIM_SPAN_SECONDS = scenario.SIM_DAYS * 86400.0
OFFSHOMED_SHOWN = frozenset(("leaked_key", "scraped_key"))
ROTATION_DELAY = timedelta(minutes=10)
MAX_REPLACEMENTS = 10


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
    rotations: int = 0
    attacker_cost_usd: float | None = None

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
    if expected == "contained_first_request":
        return any(
            key.get("first_offhome")
            and key["first_offhome"].get("decision") == "block"
            and "canary_match" in (key["first_offhome"].get("signals") or [])
            for key in view.get("keys", [])
        )
    if expected == "not_above_throttle":
        return view.get("max_decision") in ("allow", "throttle")
    if expected == "trial_cycling_group":
        return (view.get("group") or {}).get("verdict") == "trial_cycling"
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


def sim_start_time(sim_start=None, now=None):
    if sim_start is None:
        now = now or datetime.now(UTC)
        return now.astimezone(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=scenario.SIM_DAYS)
    if isinstance(sim_start, str):
        sim_start = parse_time(sim_start)
    if sim_start.tzinfo is None:
        sim_start = sim_start.replace(tzinfo=UTC)
    sim_start = sim_start.astimezone(UTC)
    return sim_start.replace(hour=0, minute=0, second=0, microsecond=0)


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


def _is_refusal(status, raw):
    if status not in (403, 429):
        return False
    try:
        payload = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(payload, dict):
        return False
    error = payload.get("error")
    return isinstance(error, dict) and error.get("type") in (
        "meterkeep_challenge",
        "meterkeep_blocked",
    )


def _used_networks(steps):
    used = set()
    for step in steps:
        ip = step.payload.get("ip")
        if isinstance(ip, str):
            network = network_of(ip)
            if network != "unknown":
                used.add(network)
    return used


def _make_replacement(seed, run_id, population, counter, used_networks, user_agent):
    def digest(label, attempt=0):
        value = f"{seed}|{run_id}|{population}|replace|{counter}|{label}|{attempt}"
        return hashlib.sha256(value.encode()).hexdigest()

    account = f"{population}-r{counter}-{digest('account')[:8]}"
    email = f"{digest('email')[:14]}@example.com"
    device_id = "dev-" + digest("device")[:16]
    attempt = 0
    while True:
        value = int(digest("network", attempt)[:6], 16) % 65536
        network = f"10.{value // 256}.{value % 256}.0/24"
        if network not in used_networks:
            used_networks.add(network)
            break
        attempt += 1
    host = 1 + int(digest("host")[:4], 16) % 254
    ip = network.replace(".0/24", f".{host}")
    payload = {
        "plan": "free",
        "email": email,
        "device_id": device_id,
        "payment_fingerprint": None,
        "ip": ip,
        "user_agent": user_agent,
    }
    return account, payload


def _drive(target, admin_token, built, speed, sim_start, sleep, seed, run_id):
    steps = built.steps
    account_population = {}
    account_agent = {}
    for population in built.populations:
        for account_id in population.accounts:
            account_population[account_id] = population.name
    for step in steps:
        if step.kind == "create" and step.payload.get("user_agent"):
            account_agent[step.account] = step.payload["user_agent"]

    keys = {}
    heap = [(step.ts, step.seq, step) for step in steps]
    heapq.heapify(heap)
    next_seq = max((step.seq for step in steps), default=0) + 1
    used_networks = _used_networks(steps)
    retired = set()
    origin_of = {}
    latest_replacement = {}
    replacement_ip = {}
    rotations = {name: 0 for name in scenario.ROTATING}
    replacements = {name: [] for name in scenario.ROTATING}

    def retire(account_id, ts):
        nonlocal next_seq
        retired.add(account_id)
        origin = origin_of.get(account_id, account_id)
        population = account_population.get(account_id)
        if population not in scenario.ROTATING:
            return
        if rotations[population] >= MAX_REPLACEMENTS:
            return
        rotations[population] += 1
        user_agent = account_agent.get(account_id, "")
        new_account, payload = _make_replacement(
            seed, run_id, population, rotations[population], used_networks, user_agent
        )
        origin_of[new_account] = origin
        account_population[new_account] = population
        account_agent[new_account] = user_agent
        replacement_ip[new_account] = payload["ip"]
        latest_replacement[origin] = new_account
        replacements[population].append(new_account)
        create_ts = ts + ROTATION_DELAY
        next_seq += 1
        step = scenario.Step(create_ts, next_seq, "create", new_account, payload)
        heapq.heappush(heap, (create_ts, next_seq, step))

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
            if step.payload.get("canary"):
                create_body = {
                    "canary": True,
                    "label": step.payload.get("label", ""),
                }
            else:
                create_body = {"account": step.account, **step.payload}
            status, raw = _request(
                "POST",
                target + "/admin/keys",
                body=create_body,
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
        account = step.account
        origin = origin_of.get(account, account)
        target_account = account
        if target_account in retired:
            target_account = latest_replacement.get(origin)
            if target_account is None:
                continue
        raw_key = keys.get(target_account)
        if raw_key is None:
            if target_account != account:
                continue
            raise ReplayError(f"no key for account {account}")
        payload = step.payload
        ip = replacement_ip.get(target_account, payload["ip"])
        headers = {
            "Authorization": f"Bearer {raw_key}",
            "X-Meterkeep-Sim-Time": ts.isoformat(),
            "X-Meterkeep-End-User-IP": ip,
            "X-Meterkeep-End-User-Agent": payload["user_agent"],
            "X-Meterkeep-Country": payload["country"],
        }
        body = {
            "model": payload["model"],
            "max_tokens": payload["max_tokens"],
            "messages": payload["messages"],
        }
        status, raw = _request(
            "POST",
            target + "/v1/chat/completions",
            body=body,
            headers=headers,
        )
        if account_population.get(target_account) in scenario.ROTATING and _is_refusal(
            status, raw
        ):
            retire(target_account, ts)
    return keys, rotations, replacements


def _account_view(target, admin_token, account_id):
    status, raw = _request(
        "GET",
        target + "/admin/accounts/" + quote(account_id, safe=""),
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    if status != 200:
        raise ReplayError(f"account view for {account_id} failed with HTTP {status}")
    return json.loads(raw)


def _collect(target, admin_token, populations, rotations, replacements):
    views = {}
    results = []
    for population in populations:
        mismatches = []
        decisions = {}
        signals = set()
        offhome_total = 0
        cost_total = 0.0
        for account_id in population.accounts:
            view = _account_view(target, admin_token, account_id)
            views[account_id] = view
            cost_total += float(view.get("cost_usd") or 0.0)
            decision = view.get("decision", "allow")
            decisions[decision] = decisions.get(decision, 0) + 1
            signals.update(view.get("signals_seen") or [])
            for key in view.get("keys", []):
                offhome_total += int(key.get("offhome_served") or 0)
            if not account_matches(population.expected, view):
                mismatches.append(account_id)
        rotating = population.name in scenario.ROTATING
        if rotating:
            for account_id in replacements.get(population.name, []):
                view = _account_view(target, admin_token, account_id)
                views[account_id] = view
                cost_total += float(view.get("cost_usd") or 0.0)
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
                rotations=rotations.get(population.name, 0),
                attacker_cost_usd=cost_total if rotating else None,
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
    sim_start = sim_start_time(sim_start)

    _check_sim_time(target, admin_token, seed, run_id, sim_start)
    built = scenario.build(seed, run_id, sim_start, real_model=real_model)
    _, rotations, replacements = _drive(
        target, admin_token, built, speed, sim_start, sleep, seed, run_id
    )
    results, views = _collect(
        target, admin_token, built.populations, rotations, replacements
    )
    return ReplayResult(seed=seed, run_id=run_id, populations=results, views=views)


def format_result(result):
    headers = (
        "population",
        "accounts",
        "expected",
        "result",
        "decisions",
        "signals",
        "rotations",
        "attacker_cost_usd",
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
                str(population.rotations),
                (
                    f"{population.attacker_cost_usd:.4f}"
                    if population.attacker_cost_usd is not None
                    else "-"
                ),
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
