import hashlib
import secrets
import threading
from dataclasses import dataclass
from datetime import UTC, datetime

from meterkeep.clock import parse_time
from meterkeep.identity import network_of, ua_family

PLANS = ("free", "trial", "paid")


@dataclass(frozen=True)
class KeyRecord:
    key_id: str
    account_id: str
    plan: str
    key_created_at: datetime
    account_created_at: datetime
    canary: bool = False
    label: str = ""


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_email(email):
    local, sep, domain = email.strip().lower().rpartition("@")
    if not sep:
        return local
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def _as_utc(value):
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class KeyStore:
    def __init__(self, store):
        self._store = store
        self._lock = threading.RLock()
        self._signups = {}
        self._by_hash = {}
        self._by_id = {}
        self._sizes = {"signups": -1, "keys": -1}
        with self._lock:
            self._refresh()

    def _file_size(self, name):
        path = self._store.data_dir / f"{name}.jsonl"
        return path.stat().st_size if path.exists() else -1

    def _refresh(self):
        sizes = {name: self._file_size(name) for name in self._sizes}
        if sizes == self._sizes:
            return
        self._signups = {row["account_id"]: row for row in self._store.read("signups")}
        self._by_hash = {}
        self._by_id = {}
        for row in self._store.read("keys"):
            record = self._record_from(row)
            self._by_hash[row["key_hash"]] = record
            self._by_id[row["key_id"]] = record
        self._sizes = sizes

    def _record_from(self, row):
        account_id = row["account_id"]
        signup = self._signups.get(account_id)
        key_created_at = parse_time(row["created_at"])
        canary = bool(row.get("canary", False))
        return KeyRecord(
            key_id=row["key_id"],
            account_id=account_id,
            plan="paid" if canary else (signup["plan"] if signup else "free"),
            key_created_at=key_created_at,
            account_created_at=(
                parse_time(signup["created_at"]) if signup else key_created_at
            ),
            canary=canary,
            label=row.get("label", ""),
        )

    def _signup_record(
        self,
        account_id,
        plan,
        created_at,
        email,
        device_id,
        payment_fingerprint,
        ip,
        user_agent,
    ):
        email_hash = None
        email_domain = None
        if email is not None:
            normalized = normalize_email(email)
            email_hash = _hash(normalized)
            if "@" in normalized:
                email_domain = normalized.rsplit("@", 1)[1]
        return {
            "account_id": account_id,
            "created_at": created_at.isoformat(),
            "plan": plan,
            "email_hash": email_hash,
            "email_domain": email_domain,
            "device_id_hash": _hash(device_id) if device_id is not None else None,
            "payment_hash": (
                _hash(payment_fingerprint) if payment_fingerprint is not None else None
            ),
            "ip": ip,
            "network": network_of(ip) if ip is not None else None,
            "user_agent": user_agent,
            "ua_family": ua_family(user_agent) if user_agent is not None else None,
        }

    def create(
        self,
        account_id,
        plan,
        *,
        email=None,
        device_id=None,
        payment_fingerprint=None,
        ip=None,
        user_agent=None,
        created_at=None,
    ):
        if plan not in PLANS:
            raise ValueError(f"unknown plan {plan!r}; expected one of {PLANS}")
        with self._lock:
            self._refresh()
            signup = self._signups.get(account_id)
            if signup is not None and signup["plan"] != plan:
                raise ValueError(
                    f"account {account_id} already has plan {signup['plan']}, "
                    f"not {plan}"
                )
            when = _as_utc(created_at)
            while True:
                raw_key = "mk_" + secrets.token_urlsafe(24)
                key_hash = _hash(raw_key)
                key_id = key_hash[:8]
                if key_id not in self._by_id:
                    break
            if signup is None:
                signup = self._signup_record(
                    account_id,
                    plan,
                    when,
                    email,
                    device_id,
                    payment_fingerprint,
                    ip,
                    user_agent,
                )
                self._store.append("signups", signup)
                self._signups[account_id] = signup
            key_row = {
                "key_id": key_id,
                "key_hash": key_hash,
                "account_id": account_id,
                "created_at": when.isoformat(),
            }
            self._store.append("keys", key_row)
            record = KeyRecord(
                key_id=key_id,
                account_id=account_id,
                plan=plan,
                key_created_at=when,
                account_created_at=parse_time(signup["created_at"]),
            )
            self._by_hash[key_hash] = record
            self._by_id[key_id] = record
            self._sizes = {name: self._file_size(name) for name in self._sizes}
            return raw_key

    def create_canary(self, label="", *, created_at=None):
        with self._lock:
            self._refresh()
            when = _as_utc(created_at)
            while True:
                raw_key = "mk_" + secrets.token_urlsafe(24)
                key_hash = _hash(raw_key)
                key_id = key_hash[:8]
                if key_id not in self._by_id:
                    break
            account_id = f"canary-{key_id}"
            key_row = {
                "key_id": key_id,
                "key_hash": key_hash,
                "account_id": account_id,
                "created_at": when.isoformat(),
                "canary": True,
                "label": label,
            }
            self._store.append("keys", key_row)
            record = KeyRecord(
                key_id=key_id,
                account_id=account_id,
                plan="paid",
                key_created_at=when,
                account_created_at=when,
                canary=True,
                label=label,
            )
            self._by_hash[key_hash] = record
            self._by_id[key_id] = record
            self._sizes = {name: self._file_size(name) for name in self._sizes}
            return raw_key

    def import_signup(self, row):
        with self._lock:
            self._refresh()
            account_id = row["account_id"]
            if account_id in self._signups:
                return
            created = _as_utc(parse_time(row["created_at"]))
            email = row.get("email")
            normalized = normalize_email(email) if email is not None else None
            email_hash = _hash(normalized) if normalized is not None else None
            email_domain = (
                normalized.rsplit("@", 1)[1]
                if normalized is not None and "@" in normalized
                else None
            )
            device_id = row.get("device_id")
            payment = row.get("payment_fingerprint")
            ip = row.get("ip")
            user_agent = row.get("user_agent")
            signup = {
                "account_id": account_id,
                "created_at": created.isoformat(),
                "plan": row.get("plan") or "free",
                "email_hash": email_hash,
                "email_domain": email_domain,
                "device_id_hash": _hash(device_id) if device_id is not None else None,
                "payment_hash": _hash(payment) if payment is not None else None,
                "ip": ip,
                "network": network_of(ip) if ip is not None else None,
                "user_agent": user_agent,
                "ua_family": (
                    ua_family(user_agent) if user_agent is not None else None
                ),
            }
            self._store.append("signups", signup)
            self._signups[account_id] = signup
            self._sizes = {name: self._file_size(name) for name in self._sizes}

    def import_key(self, key_id, account_id, created_at):
        with self._lock:
            self._refresh()
            if key_id in self._by_id:
                return
            when = _as_utc(created_at)
            key_hash = _hash(f"imported:{key_id}")
            key_row = {
                "key_id": key_id,
                "key_hash": key_hash,
                "account_id": account_id,
                "created_at": when.isoformat(),
            }
            self._store.append("keys", key_row)
            signup = self._signups.get(account_id)
            record = KeyRecord(
                key_id=key_id,
                account_id=account_id,
                plan=signup["plan"] if signup else "free",
                key_created_at=when,
                account_created_at=(
                    parse_time(signup["created_at"]) if signup else when
                ),
            )
            self._by_hash[key_hash] = record
            self._by_id[key_id] = record
            self._sizes = {name: self._file_size(name) for name in self._sizes}

    def lookup(self, raw_key):
        if not isinstance(raw_key, str):
            return None
        key_hash = _hash(raw_key)
        with self._lock:
            record = self._by_hash.get(key_hash)
            if record is not None:
                return record
            self._refresh()
            return self._by_hash.get(key_hash)

    def signups(self):
        with self._lock:
            self._refresh()
            return dict(self._signups)

    def all_keys(self):
        with self._lock:
            self._refresh()
            return list(self._by_id.values())
