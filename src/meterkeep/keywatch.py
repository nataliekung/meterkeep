"""Stolen-key alerts per clock hour and the sliding-window sweep check."""

import math
from datetime import timedelta

from meterkeep.state import HOME_WINDOW, hour_of

PROBE_MIN = 3
COST_MULTIPLIER = 10.0
NEW_COUNTRIES_MIN = 2
SWEEP_WINDOW = timedelta(minutes=30)
SWEEP_MIN_KEYS = 5


def _new_hour():
    return {
        "probes": 0,
        "cost": 0.0,
        "new_network": False,
        "new_countries": set(),
        "new_ua": set(),
        "model_costs": {},
    }


def observe(key_state, ts, event, probe):
    """Fold one recorded event into the key's baseline or hour statistics."""
    hour = hour_of(ts)
    network = event.get("network")
    country = event.get("country")
    ua = event.get("ua_family")
    model = event.get("model")
    cost = float(event.get("cost_usd") or 0.0)
    if ts <= key_state.key_created_at + HOME_WINDOW:
        if network:
            key_state.normal_networks.add(network)
        if country and country != "??":
            key_state.normal_countries.add(country)
        if ua:
            key_state.normal_ua_families.add(ua)
        if model:
            key_state.normal_models.add(model)
        baseline = key_state.baseline_cost_by_hour
        baseline[hour] = baseline.get(hour, 0.0) + cost
        return
    stats = key_state.keywatch_hours.get(hour)
    if stats is None:
        stats = _new_hour()
        key_state.keywatch_hours[hour] = stats
    if probe:
        stats["probes"] += 1
    stats["cost"] += cost
    if network and network not in key_state.normal_networks:
        stats["new_network"] = True
    if country and country != "??" and country not in key_state.normal_countries:
        stats["new_countries"].add(country)
    if ua and ua not in key_state.normal_ua_families:
        stats["new_ua"].add(ua)
    if model:
        costs = stats["model_costs"]
        costs[model] = costs.get(model, 0.0) + cost


def baseline_p95(key_state):
    values = sorted(key_state.baseline_cost_by_hour.values())
    if not values:
        return 0.0
    index = math.ceil(0.95 * len(values)) - 1
    return values[max(0, index)]


def _hour_reasons(stats, key_state, p95):
    new_infra = (
        stats["new_network"]
        or len(stats["new_countries"]) >= NEW_COUNTRIES_MIN
        or bool(stats["new_ua"])
    )
    if not new_infra:
        return []
    reasons = []
    if stats["probes"] >= PROBE_MIN:
        reasons.append("keywatch_probes")
    cost = stats["cost"]
    if cost > 0:
        if cost > COST_MULTIPLIER * p95:
            reasons.append("keywatch_cost_spike")
        new_model_cost = sum(
            value
            for model, value in stats["model_costs"].items()
            if model not in key_state.normal_models
        )
        if new_model_cost > 0.5 * cost:
            reasons.append("keywatch_new_model")
    return reasons


def finalize_before(key_state, ts):
    """Evaluate completed clock hours strictly before ``ts`` and return the
    ``(hour, reasons)`` pairs that alerted. Hours are popped so each is
    evaluated once."""
    hour = hour_of(ts)
    pending = sorted(h for h in key_state.keywatch_hours if h < hour)
    if not pending:
        return []
    p95 = baseline_p95(key_state)
    alerted = []
    for old_hour in pending:
        stats = key_state.keywatch_hours.pop(old_hour)
        reasons = _hour_reasons(stats, key_state, p95)
        if reasons:
            alerted.append((old_hour, reasons))
    return alerted


def sweep_keys(network_probes, ts, key_id, network):
    """Record a probe and return every key in a sweep window ending at ``ts``.

    The window slides: probes from the last 30 minutes count regardless of
    clock-hour boundaries. An empty set means no sweep.
    """
    cutoff = ts - SWEEP_WINDOW
    entries = [
        (when, owner)
        for when, owner in network_probes.get(network, [])
        if cutoff <= when <= ts
    ]
    entries.append((ts, key_id))
    network_probes[network] = entries
    keys = {owner for _when, owner in entries}
    if len(keys) >= SWEEP_MIN_KEYS:
        return keys
    return set()
