"""Account linking by shared strong identifiers, and farm group verdicts."""

from collections import defaultdict

INFRA_LIMIT = 25

STRONG_KINDS = (
    ("email", "email_hash"),
    ("device_id", "device_id_hash"),
    ("payment", "payment_hash"),
)


def build_groups(signups, heavy_accounts):
    """Map each linked account id to its group; unlinked accounts are absent.

    Accounts join when they share a strong identifier value that 2..25 accounts
    share. A group is a farm when at least 3 free accounts in it each used at
    least 50% of the daily free quota on some day; ``heavy_accounts`` is the set
    of free accounts that did.
    """
    parent = {}

    def find(account_id):
        parent.setdefault(account_id, account_id)
        root = account_id
        while parent[root] != root:
            parent[root] = parent[parent[root]]
            root = parent[root]
        return root

    def union(first, second):
        roots = sorted((find(first), find(second)))
        if roots[0] != roots[1]:
            parent[roots[1]] = roots[0]

    for account_id in signups:
        find(account_id)

    joins = []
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
                union(first, other)
            joins.append((kind, members))

    members_by_root = defaultdict(list)
    for account_id in signups:
        members_by_root[find(account_id)].append(account_id)
    kinds_by_root = defaultdict(set)
    for kind, members in joins:
        kinds_by_root[find(members[0])].add(kind)

    groups = {}
    for root, members in members_by_root.items():
        if len(members) < 2:
            continue
        members = sorted(members)
        farm_count = sum(1 for account_id in members if account_id in heavy_accounts)
        group = {
            "id": "g:" + members[0],
            "verdict": "farm" if farm_count >= 3 else None,
            "size": len(members),
            "shared": sorted(kinds_by_root[root]),
            "members": members,
        }
        for account_id in members:
            groups[account_id] = group
    return groups
