EPS = 1e-9

WEIGHTS = {
    "farm_group": 0.65,
    "trial_cycling_group": 0.4,
    "relay": 0.65,
    "canary_match": 0.9,
    "canary_key": 1.0,
    "key_probed": 0.6,
    "hop_networks": 0.35,
    "hop_countries": 0.35,
    "rpm": 0.3,
    "quota_speed": 0.3,
    "young": 0.1,
    "quarantined_key": 1.0,
}

SIGNAL_ORDER = tuple(WEIGHTS)

CONFIRMED_SIGNALS = frozenset(
    ("farm_group", "relay", "quarantined_key", "canary_match")
)


def combine(signals):
    remaining = 1.0
    for name in signals:
        remaining *= 1.0 - WEIGHTS[name]
    return 1.0 - remaining


def decide(score):
    if score < 0.3 - EPS:
        return "allow"
    if score <= 0.6 + EPS:
        return "throttle"
    if score <= 0.85 + EPS:
        return "challenge"
    return "block"
