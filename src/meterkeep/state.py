import statistics
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

HOME_WINDOW = timedelta(hours=72)
REQUEST_WINDOW = timedelta(seconds=60)
PROBE_WINDOW = timedelta(hours=24)
PROBE_CLUSTER = timedelta(minutes=10)
PROBE_CLUSTER_COUNT = 3
COST_WINDOW = timedelta(days=7)
COST_GATE_MULTIPLIER = 3.0
COST_GATE_MIN_HOURS = 3
QUARANTINE_WINDOW = timedelta(hours=24)
QUOTA_SPEED_WINDOW = timedelta(hours=6)
QUOTA_SPEED_FRACTION = 0.9
YOUNG_WINDOW = timedelta(hours=1)
RPM_WINDOW_COUNT = 30
HOP_NETWORKS_LIMIT = 3
HOP_COUNTRIES_LIMIT = 2
THROTTLE_MAX_TOKENS = 256


def hour_of(ts):
    return ts.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


@dataclass
class AccountState:
    plan: str
    created_at: datetime
    request_times: list[datetime] = field(default_factory=list)
    tokens_by_day: dict = field(default_factory=dict)
    networks_by_hour: dict = field(default_factory=dict)
    countries_by_hour: dict = field(default_factory=dict)
    cost_by_hour: dict = field(default_factory=dict)
    quota_speed: bool = False
    last_score: float = 0.0
    last_decision: str = "allow"
    last_signals: list[str] = field(default_factory=list)
    max_score: float = 0.0
    max_decision: str = "allow"
    signals_seen: set[str] = field(default_factory=set)
    requests: int = 0
    served_counts: dict[str, int] = field(default_factory=dict)
    cost_total: float = 0.0
    avoided_total: float = 0.0
    heavy_day: bool = False
    decoys: int = 0
    prompt_counts: dict[str, int] = field(default_factory=dict)
    network_counts: dict[str, int] = field(default_factory=dict)
    library_requests: int = 0
    first_use: datetime | None = None
    last_use: datetime | None = None


@dataclass
class KeyState:
    key_created_at: datetime
    home_networks: set[str] = field(default_factory=set)
    probes: dict[str, list[datetime]] = field(default_factory=dict)
    quarantined_until: datetime | None = None
    first_offhome: dict | None = None
    offhome_served: int = 0
    normal_networks: set[str] = field(default_factory=set)
    normal_countries: set[str] = field(default_factory=set)
    normal_ua_families: set[str] = field(default_factory=set)
    normal_models: set[str] = field(default_factory=set)
    baseline_cost_by_hour: dict[datetime, float] = field(default_factory=dict)
    keywatch_hours: dict[datetime, dict] = field(default_factory=dict)
    keywatch_alert_at: datetime | None = None
    keywatch_alert_hour: datetime | None = None
    keywatch_alert_signals: list[str] = field(default_factory=list)


class State:
    def __init__(self):
        self.accounts: dict[str, AccountState] = {}
        self.keys: dict[str, KeyState] = {}
        self.relay_pairs: dict[tuple[str, str], list[tuple[datetime, str]]] = {}
        self.account_pairs: dict[str, dict[tuple[str, str], datetime]] = {}
        self.network_probes: dict[str, list[tuple[datetime, str]]] = {}

    def prune_account(self, account, ts):
        cutoff = ts - REQUEST_WINDOW
        account.request_times = [t for t in account.request_times if t > cutoff]
        oldest_day = ts.date() - timedelta(days=7)
        account.tokens_by_day = {
            day: tokens
            for day, tokens in account.tokens_by_day.items()
            if day >= oldest_day
        }
        oldest_hour = hour_of(ts - COST_WINDOW)
        account.networks_by_hour = {
            hour: values
            for hour, values in account.networks_by_hour.items()
            if hour >= oldest_hour
        }
        account.countries_by_hour = {
            hour: values
            for hour, values in account.countries_by_hour.items()
            if hour >= oldest_hour
        }
        account.cost_by_hour = {
            hour: value
            for hour, value in account.cost_by_hour.items()
            if hour >= oldest_hour
        }

    def prune_key(self, key_state, ts):
        cutoff = ts - PROBE_WINDOW
        pruned = {}
        for network, times in key_state.probes.items():
            kept = [t for t in times if t > cutoff]
            if kept:
                pruned[network] = kept
        key_state.probes = pruned

    def has_probe_cluster(self, key_state, ts):
        cutoff = ts - PROBE_WINDOW
        for times in key_state.probes.values():
            recent = sorted(t for t in times if cutoff <= t <= ts)
            for index in range(len(recent) - PROBE_CLUSTER_COUNT + 1):
                if recent[index + PROBE_CLUSTER_COUNT - 1] - recent[index] <= (
                    PROBE_CLUSTER
                ):
                    return True
        return False

    def probe_in_hour(self, key_state, hour):
        end = hour + timedelta(hours=1)
        return any(
            hour <= t < end for times in key_state.probes.values() for t in times
        )

    def cost_gate_open(self, account, hour, ts):
        hourly = [
            value
            for other_hour, value in account.cost_by_hour.items()
            if other_hour != hour and other_hour >= hour_of(ts - COST_WINDOW)
        ]
        if len(hourly) < COST_GATE_MIN_HOURS:
            return False
        median = statistics.median(hourly)
        return account.cost_by_hour.get(hour, 0.0) > COST_GATE_MULTIPLIER * median
