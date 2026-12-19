import tempfile
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from meterkeep import canary, keywatch, linking, pricing, relay
from meterkeep.clock import parse_time
from meterkeep.identity import Identity, network_of, ua_family
from meterkeep.keys import KeyRecord, KeyStore
from meterkeep.score import CONFIRMED_SIGNALS, SIGNAL_ORDER, combine, decide
from meterkeep.state import (
    HOME_WINDOW,
    HOP_COUNTRIES_LIMIT,
    HOP_NETWORKS_LIMIT,
    QUARANTINE_WINDOW,
    QUOTA_SPEED_FRACTION,
    QUOTA_SPEED_WINDOW,
    REQUEST_WINDOW,
    RPM_WINDOW_COUNT,
    THROTTLE_MAX_TOKENS,
    YOUNG_WINDOW,
    AccountState,
    KeyState,
    State,
    hour_of,
)
from meterkeep.store import Store


@dataclass
class Request:
    ts: datetime
    key: KeyRecord
    model: str
    max_tokens: int | None
    prompt_tokens_est: int
    identity: Identity
    prompt_hash: str


@dataclass
class Assessment:
    score: float
    decision: str
    signals: list[str]
    off_home: bool
    quota_exceeded: bool
    max_tokens_cap: int | None
    confirmed: bool = False


def _as_utc(ts):
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _dominant(counts, total):
    if total <= 0:
        return None
    for value, count in counts.items():
        if count * 2 > total:
            return value
    return None


def _is_probe(event):
    served = event.get("served")
    if served not in ("upstream", "mock"):
        return False
    max_tokens = event.get("max_tokens")
    completion_tokens = event.get("completion_tokens") or 0
    upstream_status = event.get("upstream_status")
    return (
        (max_tokens is not None and max_tokens <= 1)
        or completion_tokens <= 1
        or (upstream_status is not None and 400 <= upstream_status < 500)
    )


class Engine:
    def __init__(self, store, keys, config):
        self.store = store
        self.keys = keys
        self.config = config
        self._lock = threading.RLock()
        self._state = State()
        self._key_records: dict[str, KeyRecord] = {}
        self._groups: dict[str, dict] = {}
        self._links_dirty = True
        self._series: dict[datetime, dict] = {}
        self._spend_by_day: dict = {}
        self._decisions = {
            name: 0 for name in ("allow", "throttle", "challenge", "block")
        }
        self._would_save = {"real": 0.0, "simulated": 0.0}
        self._avoided = {"real": 0.0, "simulated": 0.0}
        self._decoys = 0
        self._decoy_avoided = 0.0
        self._decoy_accounts: dict[str, datetime] = {}
        self._canary = canary.CanaryManager(self.store)
        self._rebuild()

    def _base_quota(self, plan):
        if plan == "free":
            return self.config.free_quota
        if plan == "trial":
            return self.config.trial_quota
        return None

    def _refresh_keys(self):
        for record in self.keys.all_keys():
            if record.key_id not in self._key_records:
                self._links_dirty = True
            self._key_records[record.key_id] = record
            if record.account_id not in self._state.accounts:
                self._state.accounts[record.account_id] = AccountState(
                    plan=record.plan, created_at=record.account_created_at
                )

    def _rebuild(self):
        self._refresh_keys()
        for account_id, signup in self.keys.signups().items():
            if account_id not in self._state.accounts:
                self._state.accounts[account_id] = AccountState(
                    plan=signup.get("plan", "free"),
                    created_at=parse_time(signup["created_at"]),
                )
        for event in self.store.read("events"):
            self._apply_event(event, persist=False)
        self.recompute_links()

    def recompute_links(self):
        with self._lock:
            self._refresh_keys()
            signups = self.keys.signups()
            facts = {}
            for account_id in signups:
                account = self._state.accounts.get(account_id)
                if account is None:
                    account = AccountState(
                        plan=signups[account_id].get("plan", "free"),
                        created_at=parse_time(signups[account_id]["created_at"]),
                    )
                requests = account.requests
                tooling = account.plan == "free" and (
                    account.quota_speed
                    or (requests > 0 and account.library_requests * 2 > requests)
                )
                facts[account_id] = linking.AccountFacts(
                    plan=account.plan,
                    created_at=account.created_at,
                    heavy=account.heavy_day,
                    tooling=tooling,
                    first_use=account.first_use,
                    last_use=account.last_use,
                    dominant_prompt=_dominant(account.prompt_counts, requests),
                    dominant_network=_dominant(account.network_counts, requests),
                )
            self._groups = linking.build_groups(signups, facts)
            self._links_dirty = False

    def _ensure_links(self):
        if self._links_dirty:
            self.recompute_links()

    def _ensure_key(self, key_id, record=None):
        key_state = self._state.keys.get(key_id)
        if key_state is not None:
            return key_state
        if record is None:
            record = self._key_records.get(key_id)
            if record is None:
                self._refresh_keys()
                record = self._key_records.get(key_id)
        if record is None:
            created_at = datetime(1970, 1, 1, tzinfo=UTC)
        else:
            created_at = record.key_created_at
            if record.account_id not in self._state.accounts:
                self._state.accounts[record.account_id] = AccountState(
                    plan=record.plan, created_at=record.account_created_at
                )
        key_state = KeyState(key_created_at=created_at)
        self._state.keys[key_id] = key_state
        return key_state

    def _ensure_account(self, account_id, key_state):
        account = self._state.accounts.get(account_id)
        if account is None:
            account = AccountState(plan="free", created_at=key_state.key_created_at)
            self._state.accounts[account_id] = account
        return account

    def _is_relay_account(self, account_id, network, ua_family_value, ts):
        """The request's pair counts as current traffic; a pair is checked with
        the request included, and the account fires the relay signal when any
        relay pair served it in the last 24 hours."""
        signups = None

        def plan_of(other_id):
            account = self._state.accounts.get(other_id)
            if account is not None:
                return account.plan
            nonlocal signups
            if signups is None:
                signups = self.keys.signups()
            row = signups.get(other_id)
            return row.get("plan", "free") if row else "free"

        current_pair = (
            (network, ua_family_value) if network and ua_family_value else None
        )
        cutoff = ts - relay.RELAY_WINDOW
        used = self._state.account_pairs.get(account_id, {})
        for pair in list(used):
            if used[pair] <= cutoff:
                del used[pair]
        pairs = set(used)
        if current_pair is not None:
            pairs.add(current_pair)
        for pair in pairs:
            recent = relay.prune(self._state.relay_pairs.get(pair, []), ts)
            if pair == current_pair:
                recent.append((ts, account_id))
            if relay.is_relay(recent, pair[1], plan_of):
                return True
        return False

    def assess(self, req):
        with self._lock:
            key_state = self._ensure_key(req.key.key_id, req.key)
            account = self._ensure_account(req.key.account_id, key_state)
            self._ensure_links()
            ts = _as_utc(req.ts)
            self._state.prune_account(account, ts)
            self._state.prune_key(key_state, ts)
            if not req.key.canary:
                self._apply_keywatch(key_state, ts)

            network = req.identity.network
            within_home_window = ts <= key_state.key_created_at + HOME_WINDOW
            off_home = not within_home_window and network not in key_state.home_networks
            quarantined = (
                off_home
                and key_state.quarantined_until is not None
                and ts < key_state.quarantined_until
            )

            if quarantined:
                signals = ["quarantined_key"]
                score = 1.0
                decision = "block"
            else:
                fired = []
                group = self._groups.get(req.key.account_id)
                if group is not None and group["verdict"] == "farm":
                    fired.append("farm_group")
                elif group is not None and group["verdict"] == "trial_cycling":
                    fired.append("trial_cycling_group")
                if self._is_relay_account(
                    req.key.account_id,
                    req.identity.network,
                    req.identity.ua_family,
                    ts,
                ):
                    fired.append("relay")
                if off_home:
                    if not req.key.canary and self._canary.match_key_ids(
                        network,
                        req.identity.ua_family,
                        req.identity.header_order,
                        ts,
                    ):
                        fired.append("canary_match")
                    if self._state.has_probe_cluster(key_state, ts):
                        fired.append("key_probed")
                    hour = hour_of(ts)
                    gate = self._state.probe_in_hour(
                        key_state, hour
                    ) or self._state.cost_gate_open(account, hour, ts)
                    if gate:
                        networks = set(account.networks_by_hour.get(hour, ()))
                        networks.add(network)
                        countries = set(account.countries_by_hour.get(hour, ()))
                        countries.add(req.identity.country)
                        if len(networks) > HOP_NETWORKS_LIMIT:
                            fired.append("hop_networks")
                        if len(countries) > HOP_COUNTRIES_LIMIT:
                            fired.append("hop_countries")
                if account.plan in ("free", "trial"):
                    cutoff = ts - REQUEST_WINDOW
                    recent = sum(1 for t in account.request_times if cutoff < t <= ts)
                    if recent + 1 > RPM_WINDOW_COUNT:
                        fired.append("rpm")
                if account.quota_speed:
                    fired.append("quota_speed")
                if ts < account.created_at + YOUNG_WINDOW:
                    fired.append("young")
                signals = [name for name in SIGNAL_ORDER if name in fired]
                score = combine(signals)
                decision = decide(score)

            base_quota = self._base_quota(account.plan)
            if base_quota is None:
                quota_exceeded = False
            else:
                effective = base_quota / 2 if decision == "throttle" else base_quota
                tokens_today = account.tokens_by_day.get(ts.date(), 0)
                quota_exceeded = tokens_today >= effective
            max_tokens_cap = THROTTLE_MAX_TOKENS if decision == "throttle" else None
            confirmed = any(name in CONFIRMED_SIGNALS for name in signals)
            return Assessment(
                score=score,
                decision=decision,
                signals=signals,
                off_home=off_home,
                quota_exceeded=quota_exceeded,
                max_tokens_cap=max_tokens_cap,
                confirmed=confirmed,
            )

    def record(self, event):
        with self._lock:
            self._apply_event(event, persist=True)

    def canary_trip(self, record, ts, identity, model="", prompt_hash=""):
        with self._lock:
            return self._canary.record_trip(
                record, _as_utc(ts), identity, model, prompt_hash
            )

    def canaries(self):
        with self._lock:
            self._refresh_keys()
            records = [record for record in self._key_records.values() if record.canary]
            return self._canary.canaries_view(records)

    def _apply_event(self, event, persist):
        ts = parse_time(event["ts"])
        key_state = self._ensure_key(event["key_id"])
        record = self._key_records.get(event["key_id"])
        if record is None:
            self._refresh_keys()
            record = self._key_records.get(event["key_id"])
        is_canary = bool(record and record.canary)
        account = self._ensure_account(event["account_id"], key_state)
        self._state.prune_account(account, ts)
        self._state.prune_key(key_state, ts)
        if not is_canary:
            self._apply_keywatch(key_state, ts)

        probe = _is_probe(event)
        event["probe"] = probe

        account.request_times.append(ts)
        day = ts.date()
        account.tokens_by_day[day] = (
            account.tokens_by_day.get(day, 0)
            + int(event.get("prompt_tokens") or 0)
            + int(event.get("completion_tokens") or 0)
        )
        hour = hour_of(ts)
        network = event.get("network")
        if network:
            account.networks_by_hour.setdefault(hour, set()).add(network)
        country = event.get("country")
        if country:
            account.countries_by_hour.setdefault(hour, set()).add(country)
        cost = float(event.get("cost_usd") or 0.0)
        account.cost_by_hour[hour] = account.cost_by_hour.get(hour, 0.0) + cost
        account.requests += 1
        prompt_hash = event.get("prompt_hash")
        if prompt_hash:
            account.prompt_counts[prompt_hash] = (
                account.prompt_counts.get(prompt_hash, 0) + 1
            )
        if network:
            account.network_counts[network] = account.network_counts.get(network, 0) + 1
        if event.get("ua_family") in relay.HTTP_LIBRARIES:
            account.library_requests += 1
        if account.first_use is None or ts < account.first_use:
            account.first_use = ts
        if account.last_use is None or ts > account.last_use:
            account.last_use = ts
        simulated = bool(event.get("simulated"))
        self._add_dashboard_cost(event, ts, cost, simulated)
        served = event.get("served") or ""
        account.served_counts[served] = account.served_counts.get(served, 0) + 1
        account.cost_total += cost
        account.avoided_total += float(event.get("avoided_usd") or 0.0)
        if served == "decoy":
            account.decoys += 1

        newly_heavy = False
        quota = self._base_quota(account.plan)
        if (
            quota
            and not account.heavy_day
            and account.tokens_by_day.get(day, 0) >= 0.5 * quota
        ):
            account.heavy_day = True
            newly_heavy = True
        if not is_canary and network and event.get("ua_family"):
            pair = (network, event["ua_family"])
            entries = relay.prune(self._state.relay_pairs.get(pair, []), ts)
            entries.append((ts, event["account_id"]))
            self._state.relay_pairs[pair] = entries
            self._state.account_pairs.setdefault(event["account_id"], {})[pair] = ts

        if account.plan in ("free", "trial") and not account.quota_speed:
            created = account.created_at
            if created <= ts <= created + QUOTA_SPEED_WINDOW:
                quota = self._base_quota(account.plan)
                if (
                    quota
                    and account.tokens_by_day.get(day, 0)
                    >= QUOTA_SPEED_FRACTION * quota
                ):
                    account.quota_speed = True

        score = float(event.get("score") or 0.0)
        decision = event.get("decision") or "allow"
        signals = list(event.get("signals") or [])
        if not is_canary and "canary_match" in signals and network:
            matched = self._canary.match_key_ids(
                network,
                event.get("ua_family") or "",
                event.get("header_order") or "",
                ts,
            )
            self._canary.record_real_hit(matched, event["key_id"])
        account.last_score = score
        account.last_decision = decision
        account.last_signals = signals
        if score > account.max_score:
            account.max_score = score
            account.max_decision = decision
        account.signals_seen.update(signals)
        if persist:
            self._add_dashboard_decision(event, decision, simulated)
            if served == "decoy":
                self._decoys += 1
                self._decoy_avoided += float(event.get("avoided_usd") or 0.0)
                wall_ts = parse_time(event["wall_ts"]) if event.get("wall_ts") else ts
                self._decoy_accounts[event["account_id"]] = _as_utc(wall_ts)

        if network and ts <= key_state.key_created_at + HOME_WINDOW:
            key_state.home_networks.add(network)
        if probe and event.get("off_home") and network:
            key_state.probes.setdefault(network, []).append(ts)
        if probe and network and not is_canary:
            swept = keywatch.sweep_keys(
                self._state.network_probes, ts, event["key_id"], network
            )
            for swept_key_id in swept:
                swept_state = self._ensure_key(swept_key_id)
                until = ts + QUARANTINE_WINDOW
                if (
                    swept_state.quarantined_until is None
                    or until > swept_state.quarantined_until
                ):
                    swept_state.quarantined_until = until
        if not is_canary:
            keywatch.observe(key_state, ts, event, probe)
        if event.get("off_home") and decision in ("challenge", "block"):
            until = ts + QUARANTINE_WINDOW
            if (
                key_state.quarantined_until is None
                or until > key_state.quarantined_until
            ):
                key_state.quarantined_until = until
        if event.get("off_home"):
            if key_state.first_offhome is None:
                key_state.first_offhome = {
                    "ts": event["ts"],
                    "decision": decision,
                    "signals": list(signals),
                }
            if served in ("upstream", "mock"):
                key_state.offhome_served += 1

        if (
            persist
            and account.plan == "free"
            and not is_canary
            and (
                account.quota_speed
                or (
                    account.requests > 0
                    and account.library_requests * 2 > account.requests
                )
            )
        ):
            self._links_dirty = True
        if newly_heavy and persist:
            self.recompute_links()

        if persist:
            self.store.append("events", event)

    def _apply_keywatch(self, key_state, ts):
        alerted = keywatch.finalize_before(key_state, ts)
        if not alerted:
            return
        if key_state.keywatch_alert_at is None:
            key_state.keywatch_alert_at = ts
            key_state.keywatch_alert_hour = alerted[0][0]
        for _hour, reasons in alerted:
            for reason in reasons:
                if reason not in key_state.keywatch_alert_signals:
                    key_state.keywatch_alert_signals.append(reason)
        until = ts + QUARANTINE_WINDOW
        if key_state.quarantined_until is None or until > key_state.quarantined_until:
            key_state.quarantined_until = until

    def _add_dashboard_cost(self, event, ts, cost, simulated):
        wall_ts = parse_time(event["wall_ts"]) if event.get("wall_ts") else ts
        wall_ts = _as_utc(wall_ts)
        minute = wall_ts.replace(second=0, microsecond=0)
        bucket = self._series.get(minute)
        if bucket is None:
            bucket = {"requests": 0, "spend_usd": 0.0, "simulated_usd": 0.0}
            self._series[minute] = bucket
        bucket["requests"] += 1
        day = self._spend_by_day.get(wall_ts.date())
        if day is None:
            day = {"real_usd": 0.0, "simulated_usd": 0.0}
            self._spend_by_day[wall_ts.date()] = day
        if simulated:
            bucket["simulated_usd"] += cost
            day["simulated_usd"] += cost
        else:
            bucket["spend_usd"] += cost
            day["real_usd"] += cost

    def _add_dashboard_decision(self, event, decision, simulated):
        if decision in self._decisions:
            self._decisions[decision] += 1
        part = "simulated" if simulated else "real"
        if event.get("mode") == "shadow" and decision in ("challenge", "block"):
            self._would_save[part] += float(event.get("would_save_usd") or 0.0)
        self._avoided[part] += float(event.get("avoided_usd") or 0.0)

    def snapshot(self):
        with self._lock:
            self._refresh_keys()
            self._ensure_links()
            now = datetime.now(UTC)
            current_minute = now.replace(second=0, microsecond=0)
            start_minute = current_minute - timedelta(minutes=29)
            self._series = {
                minute: bucket
                for minute, bucket in self._series.items()
                if minute >= start_minute
            }
            series = []
            for offset in range(30):
                minute = start_minute + timedelta(minutes=offset)
                bucket = self._series.get(minute)
                series.append(
                    {
                        "minute": minute.isoformat(),
                        "requests": bucket["requests"] if bucket else 0,
                        "spend_usd": bucket["spend_usd"] if bucket else 0.0,
                        "simulated_usd": bucket["simulated_usd"] if bucket else 0.0,
                    }
                )
            today = now.date()
            spend = self._spend_by_day.get(
                today, {"real_usd": 0.0, "simulated_usd": 0.0}
            )
            self._spend_by_day = {
                day: totals
                for day, totals in self._spend_by_day.items()
                if (today - day).days <= 1
            }
            decoy_cutoff = now - timedelta(minutes=30)
            self._decoy_accounts = {
                account_id: seen
                for account_id, seen in self._decoy_accounts.items()
                if seen >= decoy_cutoff
            }
            canary_accounts = {
                record.account_id
                for record in self._key_records.values()
                if record.canary
            }
            ranked = [
                (account_id, account)
                for account_id, account in self._state.accounts.items()
                if account_id not in canary_accounts
            ]
            ranked.sort(key=lambda item: (-item[1].max_score, item[0]))
            top_accounts = []
            for account_id, account in ranked[:20]:
                seen = account.signals_seen
                signals = [name for name in SIGNAL_ORDER if name in seen]
                signals.extend(sorted(seen - set(SIGNAL_ORDER)))
                top_accounts.append(
                    {
                        "account_id": account_id,
                        "max_score": account.max_score,
                        "decision": account.last_decision,
                        "max_decision": account.max_decision,
                        "signals": signals,
                    }
                )
            groups_by_id = {
                group["id"]: group
                for group in self._groups.values()
                if group["size"] >= 2
            }
            groups = [
                {
                    "group_id": group["id"],
                    "verdict": group["verdict"],
                    "size": group["size"],
                    "shared": list(group["shared"]),
                }
                for group in sorted(
                    groups_by_id.values(), key=lambda g: (-g["size"], g["id"])
                )
            ]
            return {
                "mode": self.config.mode,
                "series": series,
                "spend_today": {
                    "real_usd": spend["real_usd"],
                    "simulated_usd": spend["simulated_usd"],
                    "cap_usd": self.config.daily_budget_usd,
                },
                "decisions": dict(self._decisions),
                "saved": {
                    "would_save_usd": dict(self._would_save),
                    "avoided_usd": dict(self._avoided),
                },
                "top_accounts": top_accounts,
                "groups": groups,
                "containment": {
                    "mode": self.config.containment,
                    "decoys": self._decoys,
                    "avoided_usd": self._decoy_avoided,
                    "accounts": len(self._decoy_accounts),
                },
                "canaries": self._canary.canaries_view(
                    [record for record in self._key_records.values() if record.canary]
                ),
            }

    def account_view(self, account_id):
        with self._lock:
            self._refresh_keys()
            self._ensure_links()
            account = self._state.accounts.get(account_id)
            signup = self.keys.signups().get(account_id)
            key_records = [
                record
                for record in self._key_records.values()
                if record.account_id == account_id
            ]
            if account is None and signup is None and not key_records:
                return None
            if account is not None:
                plan = account.plan
            elif signup is not None:
                plan = signup.get("plan", "free")
            else:
                plan = key_records[0].plan
            group = self._groups.get(account_id)
            keys = []
            for record in key_records:
                key_state = self._state.keys.get(record.key_id)
                quarantined = key_state.quarantined_until if key_state else None
                first_offhome = key_state.first_offhome if key_state else None
                keys.append(
                    {
                        "key_id": record.key_id,
                        "quarantined_until": (
                            quarantined.isoformat() if quarantined else None
                        ),
                        "first_offhome": (
                            {
                                "ts": first_offhome["ts"],
                                "decision": first_offhome["decision"],
                                "signals": list(first_offhome["signals"]),
                            }
                            if first_offhome
                            else None
                        ),
                        "offhome_served": (
                            key_state.offhome_served if key_state else 0
                        ),
                    }
                )
            return {
                "account_id": account_id,
                "plan": plan,
                "score": account.last_score if account else 0.0,
                "decision": account.last_decision if account else "allow",
                "signals": list(account.last_signals) if account else [],
                "max_decision": account.max_decision if account else "allow",
                "group": (
                    {
                        "id": group["id"],
                        "verdict": group["verdict"],
                        "size": group["size"],
                        "shared": list(group["shared"]),
                    }
                    if group
                    else None
                ),
                "requests": account.requests if account else 0,
                "served": dict(account.served_counts) if account else {},
                "cost_usd": account.cost_total if account else 0.0,
                "avoided_usd": account.avoided_total if account else 0.0,
                "signals_seen": sorted(account.signals_seen) if account else [],
                "decoys": account.decoys if account else 0,
                "keys": keys,
            }


@dataclass
class Findings:
    flagged_accounts: dict[str, datetime] = field(default_factory=dict)
    alerted_keys: dict[str, datetime] = field(default_factory=dict)
    key_alerts: dict[str, dict] = field(default_factory=dict)
    groups: list[dict] = field(default_factory=list)
    relays: list[dict] = field(default_factory=list)
    spend: dict = field(default_factory=dict)
    account_spend: dict[str, float] = field(default_factory=dict)


VERDICT_SIGNALS = ("farm_group", "trial_cycling_group", "relay")


def _record_key_alert(findings, key_id, alert_ts, hour, signals):
    findings.alerted_keys.setdefault(key_id, alert_ts)
    entry = findings.key_alerts.setdefault(key_id, {"hour": hour, "signals": []})
    for name in signals:
        if name not in entry["signals"]:
            entry["signals"].append(name)


def _record_relays(findings_relays, engine, account_id, identity, ts):
    current_pair = (
        (identity.network, identity.ua_family)
        if identity.network and identity.ua_family
        else None
    )
    pairs = set(engine._state.account_pairs.get(account_id, {}))
    if current_pair is not None:
        pairs.add(current_pair)
    signups = None

    def plan_of(other_id):
        account = engine._state.accounts.get(other_id)
        if account is not None:
            return account.plan
        nonlocal signups
        if signups is None:
            signups = engine.keys.signups()
        row = signups.get(other_id)
        return row.get("plan", "free") if row else "free"

    for pair in pairs:
        entries = relay.prune(engine._state.relay_pairs.get(pair, []), ts)
        if pair == current_pair:
            entries.append((ts, account_id))
        if not relay.is_relay(entries, pair[1], plan_of):
            continue
        accounts = {owner for _when, owner in entries}
        hours = {hour_of(when) for when, _owner in entries}
        existing = findings_relays.get(pair)
        if existing is None or (len(accounts), len(hours)) > (
            existing["accounts"],
            existing["hours"],
        ):
            findings_relays[pair] = {
                "network": pair[0],
                "ua_family": pair[1],
                "accounts": len(accounts),
                "hours": len(hours),
            }


def _is_tooling_account(account):
    if account is None or account.plan != "free":
        return False
    return account.quota_speed or (
        account.requests > 0 and account.library_requests * 2 > account.requests
    )


def _offline_event(row, record, identity, prompt_hash, assessment, ts, config):
    prompt_tokens = int(row.get("prompt_tokens") or 0)
    completion_tokens = int(row.get("completion_tokens") or 0)
    model = row.get("model") or ""
    raw_cost = row.get("cost_usd")
    cost = (
        float(raw_cost)
        if raw_cost is not None
        else pricing.cost(model, prompt_tokens, completion_tokens)
    )
    status = row.get("status")
    if status is None:
        status = 200
    return {
        "ts": ts.isoformat(),
        "wall_ts": ts.isoformat(),
        "key_id": record.key_id,
        "account_id": record.account_id,
        "model": model,
        "max_tokens": row.get("max_tokens"),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "usage_estimated": False,
        "cost_usd": cost,
        "simulated": pricing.is_mock(model),
        "status": status,
        "upstream_status": status,
        "served": "upstream",
        "error_type": None,
        "client_disconnected": False,
        "network": identity.network,
        "country": identity.country,
        "ua_family": identity.ua_family,
        "header_order": identity.header_order,
        "prompt_hash": prompt_hash,
        "off_home": assessment.off_home,
        "probe": False,
        "mode": config.mode,
        "decision": assessment.decision,
        "signals": list(assessment.signals),
        "score": assessment.score,
        "would_save_usd": 0,
        "avoided_usd": 0,
    }


def run_offline(signups, usage, config):
    """Replay signup and usage logs through the engine without applying decisions."""
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(tmp)
        keys = KeyStore(store)
        signup_times = {}
        for row in signups:
            keys.import_signup(row)
            signup_times[row["account_id"]] = parse_time(row["created_at"])
        key_owners = {}
        for row in usage:
            key_id = row["key_id"]
            account_id = row["account_id"]
            owner = key_owners.setdefault(key_id, account_id)
            if owner != account_id:
                raise ValueError(
                    f"key {key_id} belongs to both {owner} and {account_id}"
                )
        for key_id, account_id in key_owners.items():
            created = signup_times.get(account_id)
            if created is None:
                raise ValueError(f"usage for unknown account {account_id}")
            keys.import_key(key_id, account_id, created)
        engine = Engine(store, keys, config)
        records = {record.key_id: record for record in keys.all_keys()}
        findings = Findings()
        first_event = {}
        relay_pairs = {}
        account_spend: dict[str, float] = {}
        total_spend = 0.0

        ordered = sorted(usage, key=lambda row: parse_time(row["ts"]))
        for row in ordered:
            ts = parse_time(row["ts"])
            record = records[row["key_id"]]
            raw_cost = row.get("cost_usd")
            row_cost = (
                float(raw_cost)
                if raw_cost is not None
                else pricing.cost(
                    row.get("model") or "",
                    int(row.get("prompt_tokens") or 0),
                    int(row.get("completion_tokens") or 0),
                )
            )
            total_spend += row_cost
            account_spend[record.account_id] = (
                account_spend.get(record.account_id, 0.0) + row_cost
            )
            ip = row.get("ip") or "unknown"
            country = row.get("country") or "??"
            country = (
                country.upper() if len(country) == 2 and country.isalpha() else "??"
            )
            user_agent = row.get("user_agent") or ""
            identity = Identity(
                ip=ip,
                network=network_of(ip),
                country=country,
                user_agent=user_agent,
                ua_family=ua_family(user_agent),
                header_order="",
            )
            prompt_hash = row.get("prompt_hash") or ""
            req = Request(
                ts=ts,
                key=record,
                model=row.get("model") or "",
                max_tokens=row.get("max_tokens"),
                prompt_tokens_est=int(row.get("prompt_tokens") or 0),
                identity=identity,
                prompt_hash=prompt_hash,
            )
            key_state = engine._state.keys.get(record.key_id)
            before_keywatch = (
                key_state.keywatch_alert_at if key_state is not None else None
            )
            assessment = engine.assess(req)
            key_state = engine._state.keys.get(record.key_id)
            if key_state is not None and key_state.keywatch_alert_at != before_keywatch:
                hour = key_state.keywatch_alert_hour or hour_of(ts)
                _record_key_alert(
                    findings,
                    record.key_id,
                    ts,
                    hour,
                    key_state.keywatch_alert_signals,
                )
            if "relay" in assessment.signals:
                _record_relays(relay_pairs, engine, record.account_id, identity, ts)
            account_id = record.account_id
            first_event.setdefault(account_id, ts)
            if assessment.decision in ("challenge", "block") or any(
                name in VERDICT_SIGNALS for name in assessment.signals
            ):
                findings.flagged_accounts.setdefault(account_id, ts)
            if assessment.off_home and assessment.decision in ("challenge", "block"):
                _record_key_alert(
                    findings,
                    record.key_id,
                    ts,
                    hour_of(ts),
                    assessment.signals,
                )
            event = _offline_event(
                row, record, identity, prompt_hash, assessment, ts, config
            )
            account = engine._state.accounts.get(account_id)
            was_heavy = account.heavy_day if account else False
            was_tooling = _is_tooling_account(account)
            engine.record(event)
            account = engine._state.accounts.get(account_id)
            now_tooling = _is_tooling_account(account)
            newly_heavy = account is not None and account.heavy_day and not was_heavy
            if not newly_heavy and now_tooling == was_tooling:
                engine._links_dirty = False
            group = engine._groups.get(account_id)
            if group is not None and group["verdict"] in ("farm", "trial_cycling"):
                findings.flagged_accounts.setdefault(account_id, ts)
            key_state = engine._state.keys.get(record.key_id)
            if key_state is not None and (
                key_state.quarantined_until is not None
                or key_state.keywatch_alert_at is not None
            ):
                findings.alerted_keys.setdefault(record.key_id, ts)
            if event.get("probe") and event.get("network"):
                entries = engine._state.network_probes.get(event["network"], [])
                swept = {owner for _when, owner in entries}
                if len(swept) >= keywatch.SWEEP_MIN_KEYS:
                    for key_id in swept:
                        _record_key_alert(findings, key_id, ts, hour_of(ts), ["sweep"])

        engine.recompute_links()
        for account_id, group in engine._groups.items():
            if group["verdict"] in ("farm", "trial_cycling"):
                findings.flagged_accounts.setdefault(
                    account_id,
                    first_event.get(account_id, datetime.min.replace(tzinfo=UTC)),
                )
        unique_groups = {}
        for group in engine._groups.values():
            unique_groups[group["id"]] = {
                "id": group["id"],
                "verdict": group["verdict"],
                "size": group["size"],
                "shared": list(group["shared"]),
                "members": list(group["members"]),
                "spend_usd": sum(
                    account_spend.get(member, 0.0) for member in group["members"]
                ),
            }
        findings.groups = sorted(unique_groups.values(), key=lambda item: item["id"])
        findings.relays = sorted(
            relay_pairs.values(),
            key=lambda item: (item["network"], item["ua_family"]),
        )
        flagged_spend = sum(
            account_spend.get(account_id, 0.0)
            for account_id in findings.flagged_accounts
        )
        findings.account_spend = account_spend
        findings.spend = {
            "total_usd": total_spend,
            "flagged_usd": flagged_spend,
            "flagged_share": flagged_spend / total_spend if total_spend > 0 else 0.0,
        }
        return findings
