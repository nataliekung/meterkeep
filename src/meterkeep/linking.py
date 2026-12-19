"""Account linking by strong and weak identifiers, and group verdicts."""

import bisect
import itertools
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

INFRA_LIMIT = 25
SIGNUP_BURST_WINDOW = timedelta(minutes=30)
SIGNUP_BURST_MIN = 3
SEQUENTIAL_WINDOW = timedelta(hours=24)
FARM_MIN_HEAVY = 3

STRONG_KINDS = (
    ("email", "email_hash"),
    ("device_id", "device_id_hash"),
    ("payment", "payment_hash"),
)
STRONG_KIND_NAMES = frozenset(kind for kind, _field in STRONG_KINDS)

DISPOSABLE_DOMAINS = frozenset(
    (
        "10minutemail.com",
        "dispostable.com",
        "fakeinbox.org",
        "getnada.com",
        "guerrillamail.com",
        "maildrop.cc",
        "mailinator.com",
        "sharklasers.com",
        "tempmail.com",
        "throwawaymail.com",
        "trashmail.com",
        "yopmail.com",
    )
)


@dataclass
class AccountFacts:
    plan: str
    created_at: object
    heavy: bool = False
    tooling: bool = False
    first_use: object = None
    last_use: object = None
    dominant_prompt: str | None = None
    dominant_network: str | None = None


class _UnionFind:
    def __init__(self, account_ids):
        self.parent = {account_id: account_id for account_id in account_ids}
        self.kinds = {account_id: set() for account_id in account_ids}

    def find(self, account_id):
        root = account_id
        while self.parent[root] != root:
            self.parent[root] = self.parent[self.parent[root]]
            root = self.parent[root]
        return root

    def union(self, first, second, kind=None, *, record_same_root):
        root_a = self.find(first)
        root_b = self.find(second)
        if root_a == root_b:
            if kind is not None and record_same_root:
                self.kinds[root_a].add(kind)
            return False
        if root_a > root_b:
            root_a, root_b = root_b, root_a
        self.parent[root_b] = root_a
        merged = self.kinds[root_a] | self.kinds[root_b]
        if kind is not None:
            merged.add(kind)
        self.kinds[root_a] = merged
        self.kinds.pop(root_b, None)
        return True

    def merge_pair(self, first, second, kinds):
        root_a = self.find(first)
        root_b = self.find(second)
        if root_a == root_b:
            return False
        if root_a > root_b:
            root_a, root_b = root_b, root_a
        self.parent[root_b] = root_a
        self.kinds[root_a] = self.kinds[root_a] | self.kinds[root_b] | set(kinds)
        self.kinds.pop(root_b, None)
        return True


def _burst_pair(first_ts, second_ts, signup_times):
    """Both signups lie in one 30-minute window holding 3..25 signups."""
    if abs(first_ts - second_ts) > SIGNUP_BURST_WINDOW:
        return False
    low = min(first_ts, second_ts)
    high = max(first_ts, second_ts)
    left = bisect.bisect_left(signup_times, low - SIGNUP_BURST_WINDOW)
    right = bisect.bisect_right(signup_times, low)
    starts = {low}
    starts.update(signup_times[left:right])
    for start in starts:
        if start > low or start + SIGNUP_BURST_WINDOW < high:
            continue
        end = start + SIGNUP_BURST_WINDOW
        count = bisect.bisect_right(signup_times, end) - bisect.bisect_left(
            signup_times, start
        )
        if SIGNUP_BURST_MIN <= count <= INFRA_LIMIT:
            return True
    return False


def _sequential(members, facts):
    ordered = sorted(members, key=lambda account_id: facts[account_id].first_use)
    for previous_id, next_id in itertools.pairwise(ordered):
        previous = facts[previous_id]
        following = facts[next_id]
        if following.first_use < previous.last_use - SEQUENTIAL_WINDOW:
            return False
        if previous.last_use > following.first_use + SEQUENTIAL_WINDOW:
            return False
    return True


def build_groups(signups, facts):
    """Map each linked account id to its group; unlinked accounts are absent.

    Strong identifiers join accounts that share a value held by 2..25
    accounts. Weak identifiers only apply to tooling free accounts, join a
    pair that shares at least two different weak kinds, and ignore a weak value
    shared by more than 25 accounts. Group verdicts: ``farm`` when at least 3
    free accounts each used 50% of the daily free quota on some day;
    ``trial_cycling`` for a strongly linked group of 3+ accounts with
    sequential activity and at least half of them heavy; farm wins.
    """
    account_ids = list(signups)
    uf = _UnionFind(account_ids)
    strong_uf = _UnionFind(account_ids)

    for kind, field in STRONG_KINDS:
        by_value = defaultdict(list)
        for account_id, signup in signups.items():
            value = signup.get(field)
            if value:
                by_value[value].append(account_id)
        for members in by_value.values():
            if len(members) < 2 or len(members) > INFRA_LIMIT:
                continue
            first = members[0]
            for other in members[1:]:
                uf.union(first, other, kind, record_same_root=True)
                strong_uf.union(first, other, record_same_root=False)

    strong_sizes = defaultdict(int)
    for account_id in account_ids:
        strong_sizes[strong_uf.find(account_id)] += 1
    strongly_linked = {
        account_id
        for account_id in account_ids
        if strong_sizes[strong_uf.find(account_id)] >= 2
    }
    tooling = sorted(
        account_id
        for account_id in account_ids
        if facts[account_id].tooling
        and facts[account_id].plan == "free"
        and account_id not in strongly_linked
    )
    signup_times = sorted(facts[account_id].created_at for account_id in account_ids)
    prompt_counts = defaultdict(int)
    network_counts = defaultdict(int)
    domain_counts = defaultdict(int)
    for account_id in tooling:
        fact = facts[account_id]
        if fact.dominant_prompt is not None:
            prompt_counts[fact.dominant_prompt] += 1
        if fact.dominant_network is not None:
            network_counts[fact.dominant_network] += 1
        domain = signups[account_id].get("email_domain")
        if domain in DISPOSABLE_DOMAINS:
            domain_counts[domain] += 1

    for index, first_id in enumerate(tooling):
        first = facts[first_id]
        first_domain = signups[first_id].get("email_domain")
        for second_id in tooling[index + 1 :]:
            second = facts[second_id]
            shared = set()
            if (
                first.dominant_prompt is not None
                and first.dominant_prompt == second.dominant_prompt
                and prompt_counts[first.dominant_prompt] <= INFRA_LIMIT
            ):
                shared.add("prompt")
            if (
                first.dominant_network is not None
                and first.dominant_network == second.dominant_network
                and network_counts[first.dominant_network] <= INFRA_LIMIT
            ):
                shared.add("network")
            second_domain = signups[second_id].get("email_domain")
            if (
                first_domain in DISPOSABLE_DOMAINS
                and first_domain == second_domain
                and domain_counts[first_domain] <= INFRA_LIMIT
            ):
                shared.add("disposable_email")
            if _burst_pair(first.created_at, second.created_at, signup_times):
                shared.add("signup_burst")
            if len(shared) >= 2:
                uf.merge_pair(first_id, second_id, shared)

    members_by_root = defaultdict(list)
    for account_id in account_ids:
        members_by_root[uf.find(account_id)].append(account_id)

    groups = {}
    for root, members in members_by_root.items():
        if len(members) < 2:
            continue
        members = sorted(members)
        shared = sorted(uf.kinds.get(root, set()))
        free_heavy = sum(
            1
            for account_id in members
            if facts[account_id].plan == "free" and facts[account_id].heavy
        )
        verdict = None
        if free_heavy >= FARM_MIN_HEAVY:
            verdict = "farm"
        elif _trial_cycling(members, facts, strong_uf):
            verdict = "trial_cycling"
        group = {
            "id": "g:" + members[0],
            "verdict": verdict,
            "size": len(members),
            "shared": shared,
            "members": members,
        }
        for account_id in members:
            groups[account_id] = group
    return groups


def _trial_cycling(members, facts, strong_uf):
    if len(members) < 3:
        return False
    if len({strong_uf.find(account_id) for account_id in members}) != 1:
        return False
    if any(facts[account_id].first_use is None for account_id in members):
        return False
    heavy = sum(1 for account_id in members if facts[account_id].heavy)
    if heavy * 2 < len(members):
        return False
    return _sequential(members, facts)
