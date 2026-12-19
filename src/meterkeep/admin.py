"""Admin API helpers: token check, key creation, mode switching, account view.

Routing and HTTP plumbing live in gateway.py; these helpers stay pure so they
can be reused by later tasks.
"""

import hmac

from meterkeep.keys import PLANS


def check_token(headers, expected):
    if not expected:
        return False
    auth = headers.get("Authorization", "")
    if not isinstance(auth, str) or not auth.startswith("Bearer "):
        return False
    return hmac.compare_digest(auth[len("Bearer ") :].strip(), expected)


def create_key(keys, engine, body, ts):
    """Create a key and its signup at the request clock; returns the response
    payload or a (status, message) error tuple."""
    if not isinstance(body, dict):
        return 400, "Request body must be a JSON object."
    if body.get("canary") is True:
        label = body.get("label", "")
        if not isinstance(label, str):
            return 400, "Field 'label' must be a string."
        raw_key = keys.create_canary(label, created_at=ts)
        record = keys.lookup(raw_key)
        return {
            "key": raw_key,
            "key_id": record.key_id,
            "created_at": record.key_created_at.isoformat(),
        }
    account = body.get("account")
    plan = body.get("plan")
    if not isinstance(account, str) or not account:
        return 400, "Field 'account' is required."
    if plan not in PLANS:
        return 400, f"Field 'plan' must be one of {PLANS}."
    try:
        raw_key = keys.create(
            account,
            plan,
            email=body.get("email"),
            device_id=body.get("device_id"),
            payment_fingerprint=body.get("payment_fingerprint"),
            ip=body.get("ip"),
            user_agent=body.get("user_agent"),
            created_at=ts,
        )
    except ValueError as exc:
        return 400, str(exc)
    record = keys.lookup(raw_key)
    engine.recompute_links()
    return {
        "key": raw_key,
        "key_id": record.key_id,
        "created_at": record.key_created_at.isoformat(),
    }


def set_mode(config, body):
    if not isinstance(body, dict):
        return 400, "Field 'mode' must be 'shadow' or 'enforce'."
    has_mode = "mode" in body
    has_containment = "containment" in body
    if not has_mode and not has_containment:
        return 400, "Field 'mode' must be 'shadow' or 'enforce'."
    if has_mode and body.get("mode") not in ("shadow", "enforce"):
        return 400, "Field 'mode' must be 'shadow' or 'enforce'."
    if has_containment and body.get("containment") not in ("silent", "explicit"):
        return 400, "Field 'containment' must be 'silent' or 'explicit'."
    if has_mode:
        config.mode = body["mode"]
    if has_containment:
        config.containment = body["containment"]
    return mode_view(config)


def mode_view(config):
    return {"mode": config.mode, "containment": config.containment}
