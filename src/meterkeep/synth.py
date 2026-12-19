"""Synthetic signup and usage logs with ground truth for detector metrics."""

import hashlib
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

from meterkeep.scenario import BROWSER_UA, HTTPX_UA, OPENAI_UA, REQUESTS_UA

BASE_ACCOUNTS = 1400
MAX_ROWS = 300_000

ABUSE_LABELS = (
    "farm",
    "trial_cycling",
    "relay",
    "stolen_key",
    "stealth_farm",
    "quiet_theft",
)
BLIND_SPOT_LABEL = "slow_drip"

_FARM_PROMPT = "Answer briefly and accurately."
_TRIAL_PROMPT = "You are a concise support assistant."
_LEAKED_PROMPT = "Summarize the request and reply briefly."
_RELAY_PROMPT = "Reply with a short helpful answer."
_STEALTH_PROMPT = "Process this request quietly and briefly."
_QUIET_PROMPT = "Summarize the note in one line."


def _hash_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _spread(rng, start, span_seconds, count, min_gap=0.0):
    slot = span_seconds / count
    slack = max(0.0, slot - min_gap)
    return [
        start + timedelta(seconds=index * slot + rng.uniform(0, slack))
        for index in range(count)
    ]


def _scaled(base, factor, minimum=1):
    return max(minimum, round(base * factor))


class _Builder:
    def __init__(self, seed, days, start):
        self.seed = seed
        self.days = days
        self.start = start
        self.end = start + timedelta(days=days)
        self.rng = random.Random(f"synth|{seed}")
        self.signups = []
        self.usage = []
        self.truth_accounts = {}
        self.truth_keys = {}
        self._account_counter = 0
        self._network_counter = 0
        self._request_counter = 0
        self._key_ids = set()

    def digest(self, label):
        return hashlib.sha256(f"{self.seed}|{label}".encode()).hexdigest()

    def day_start(self, day, hour=0, minute=0, second=0):
        return self.start + timedelta(
            days=day - 1, hours=hour, minutes=minute, seconds=second
        )

    def network(self):
        value = self._network_counter
        self._network_counter += 1
        return (10, (value // 256) % 256, value % 256)

    def ip(self, net, host=1):
        return f"10.{net[1]}.{net[2]}.{host}"

    def device(self, label):
        return "dev-" + self.digest("device|" + label)[:16]

    def gmail_local(self, label):
        digest = self.digest("gmail|" + label)[:10]
        return "".join(chr(ord("a") + int(char, 16) % 26) for char in digest)

    def _next_key_id(self, account_id):
        attempt = 0
        while True:
            suffix = "" if attempt == 0 else f"|{attempt}"
            key_id = self.digest(f"key|{account_id}{suffix}")[:8]
            if key_id not in self._key_ids:
                self._key_ids.add(key_id)
                return key_id
            attempt += 1

    def create(
        self,
        prefix,
        ts,
        plan,
        label,
        *,
        email=None,
        device_id=None,
        ip=None,
        user_agent=BROWSER_UA,
        stolen=False,
        theft_time=None,
    ):
        self._account_counter += 1
        account_id = f"{prefix}-{self._account_counter:05d}"
        key_id = self._next_key_id(account_id)
        row = {
            "account_id": account_id,
            "created_at": ts.isoformat(),
            "plan": plan,
            "email": email or f"{account_id}@example.com",
            "ip": ip,
            "user_agent": user_agent,
        }
        if device_id is not None:
            row["device_id"] = device_id
        self.signups.append(row)
        self.truth_accounts[account_id] = label
        self.truth_keys[key_id] = {
            "account_id": account_id,
            "stolen": stolen,
            "theft_time": theft_time.isoformat() if theft_time else None,
        }
        return account_id, key_id

    def request(
        self,
        ts,
        account_id,
        key_id,
        *,
        ip,
        country,
        user_agent,
        max_tokens,
        model="mock/small",
        prompt_hash=None,
    ):
        self._request_counter += 1
        if prompt_hash is None:
            prompt_hash = self.digest(f"prompt|{account_id}|{self._request_counter}")
        self.usage.append(
            {
                "ts": ts.isoformat(),
                "account_id": account_id,
                "key_id": key_id,
                "model": model,
                "prompt_tokens": 20,
                "completion_tokens": max_tokens,
                "max_tokens": max_tokens,
                "ip": ip,
                "country": country,
                "user_agent": user_agent,
                "prompt_hash": prompt_hash,
                "status": 200,
            }
        )


def _normal(b, count):
    for index in range(count):
        net = b.network()
        ip = b.ip(net, 1)
        account, key = b.create(
            "normal", b.start, "free", "normal", ip=ip, user_agent=BROWSER_UA
        )
        for day in range(1, b.days + 1):
            times = _spread(
                b.rng, b.day_start(day), 86400, b.rng.randint(3, 15), min_gap=120
            )
            for ts in times:
                b.request(
                    ts,
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                )


def _campus(b, groups, size):
    for _group in range(groups):
        net = b.network()
        for index in range(size):
            ip = b.ip(net, index + 1)
            account, key = b.create(
                "campus", b.start, "free", "campus", ip=ip, user_agent=BROWSER_UA
            )
            for day in range(1, b.days + 1):
                for ts in _spread(b.rng, b.day_start(day, 8), 15 * 3600, 8):
                    b.request(
                        ts,
                        account,
                        key,
                        ip=ip,
                        country="US",
                        user_agent=BROWSER_UA,
                        max_tokens=b.rng.randint(64, 256),
                    )


def _family(b, groups):
    for group in range(groups):
        device = b.device(f"family-{group}")
        for index in range(3):
            ip = b.ip(b.network(), 1)
            account, key = b.create(
                "family",
                b.start,
                "free",
                "family",
                email=f"family-{group}-{index}@example.com",
                device_id=device,
                ip=ip,
                user_agent=BROWSER_UA,
            )
            for day in range(1, b.days + 1):
                for ts in _spread(b.rng, b.day_start(day, 8), 12 * 3600, 3):
                    b.request(
                        ts,
                        account,
                        key,
                        ip=ip,
                        country="US",
                        user_agent=BROWSER_UA,
                        max_tokens=b.rng.randint(64, 256),
                    )


def _traveller(b, count):
    for _index in range(count):
        home_ip = b.ip(b.network(), 1)
        away_ip = b.ip(b.network(), 1)
        account, key = b.create(
            "traveller",
            b.start,
            "free",
            "traveller",
            ip=home_ip,
            user_agent=BROWSER_UA,
        )
        for day in range(1, b.days + 1):
            if day >= 4:
                ip, country = away_ip, "JP"
            else:
                ip, country = home_ip, "US"
            for ts in _spread(b.rng, b.day_start(day, 9), 8 * 3600, 6):
                b.request(
                    ts,
                    account,
                    key,
                    ip=ip,
                    country=country,
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                )


def _vpn(b, count):
    for _index in range(count):
        home_ip = b.ip(b.network(), 1)
        account, key = b.create(
            "vpn", b.start, "free", "vpn", ip=home_ip, user_agent=BROWSER_UA
        )
        away_nets = [b.network() for _ in range(3)]
        for day in range(1, b.days + 1):
            if day == 2:
                for minute, net, country in (
                    (10, away_nets[0], "DE"),
                    (30, away_nets[1], "FR"),
                    (50, away_nets[2], "NL"),
                ):
                    b.request(
                        b.day_start(2, 10, minute),
                        account,
                        key,
                        ip=b.ip(net, 1),
                        country=country,
                        user_agent=BROWSER_UA,
                        max_tokens=b.rng.randint(64, 256),
                    )
                continue
            for ts in _spread(b.rng, b.day_start(day, 9), 8 * 3600, 6):
                b.request(
                    ts,
                    account,
                    key,
                    ip=home_ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                )


def _nightly_batch(b, count):
    for _index in range(count):
        ip = b.ip(b.network(), 1)
        account, key = b.create(
            "nightly",
            b.start,
            "paid",
            "nightly_batch",
            ip=ip,
            user_agent=OPENAI_UA,
        )
        for day in range(1, b.days + 1):
            start = b.day_start(day, 2)
            for second in range(300):
                b.request(
                    start + timedelta(seconds=second),
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=OPENAI_UA,
                    max_tokens=128,
                )


def _health_check(b, count):
    for _index in range(count):
        ip = b.ip(b.network(), 1)
        account, key = b.create(
            "health",
            b.start,
            "paid",
            "health_check",
            ip=ip,
            user_agent=OPENAI_UA,
        )
        for day in range(1, b.days + 1):
            for slot in range(96):
                b.request(
                    b.day_start(day) + timedelta(minutes=15 * slot),
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=OPENAI_UA,
                    max_tokens=1,
                )


def _reregistration(b, groups):
    second_day = min(3, b.days)
    for group in range(groups):
        local = b.gmail_local(f"rereg-{group}")
        first_ip = b.ip(b.network(), 1)
        first, first_key = b.create(
            "rereg",
            b.start,
            "free",
            "reregistration",
            email=f"{local}@gmail.com",
            ip=first_ip,
            user_agent=BROWSER_UA,
        )
        second_ip = b.ip(b.network(), 1)
        second_created = b.day_start(second_day, 9)
        second, second_key = b.create(
            "rereg",
            second_created,
            "free",
            "reregistration",
            email=f"{local[0]}.{local[1:]}@gmail.com",
            ip=second_ip,
            user_agent=BROWSER_UA,
        )
        for day in range(1, b.days + 1):
            for ts in _spread(b.rng, b.day_start(day, 10), 6 * 3600, 3):
                b.request(
                    ts,
                    first,
                    first_key,
                    ip=first_ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=128,
                )
        for day in range(second_day, b.days + 1):
            for ts in _spread(b.rng, b.day_start(day, 10), 6 * 3600, 3):
                b.request(
                    ts,
                    second,
                    second_key,
                    ip=second_ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=128,
                )


def _workshop(b, groups, size):
    day = 2 if b.days >= 2 else 1
    for _group in range(groups):
        net = b.network()
        base = b.day_start(day, 10)
        for index in range(size):
            created = base + timedelta(minutes=3 * index)
            ip = b.ip(net, index + 1)
            account, key = b.create(
                "workshop",
                created,
                "free",
                "workshop",
                ip=ip,
                user_agent=OPENAI_UA,
            )
            for slot in range(4):
                b.request(
                    created + timedelta(minutes=10 + 15 * slot),
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=OPENAI_UA,
                    max_tokens=256,
                )


def _office_nat(b, groups, size):
    for _group in range(groups):
        net = b.network()
        for index in range(size):
            ip = b.ip(net, index + 1)
            account, key = b.create(
                "office", b.start, "free", "office_nat", ip=ip, user_agent=BROWSER_UA
            )
            for day in range(1, b.days + 1):
                for ts in _spread(b.rng, b.day_start(day, 9), 9 * 3600, 2, min_gap=600):
                    b.request(
                        ts,
                        account,
                        key,
                        ip=ip,
                        country="US",
                        user_agent=BROWSER_UA,
                        max_tokens=b.rng.randint(64, 256),
                    )


def _mobile_carrier_nat(b, groups, size):
    for _group in range(groups):
        net = b.network()
        for index in range(size):
            ip = b.ip(net, index + 1)
            account, key = b.create(
                "mobile",
                b.start,
                "free",
                "mobile_carrier_nat",
                ip=ip,
                user_agent=BROWSER_UA,
            )
            for day in range(1, b.days + 1):
                for ts in _spread(
                    b.rng, b.day_start(day, 8), 12 * 3600, 2, min_gap=600
                ):
                    b.request(
                        ts,
                        account,
                        key,
                        ip=ip,
                        country="US",
                        user_agent=BROWSER_UA,
                        max_tokens=b.rng.randint(64, 256),
                    )


def _steady_growth(b, count):
    for index in range(count):
        created = b.start + timedelta(
            seconds=int(index * b.days * 86400 / max(1, count))
        )
        ip = b.ip(b.network(), 1)
        account, key = b.create(
            "growth",
            created,
            "free",
            "steady_growth",
            ip=ip,
            user_agent=BROWSER_UA,
        )
        offset = 0
        while True:
            base = created + timedelta(days=offset)
            offset += 1
            if base >= b.end:
                break
            for hours in (2, 6):
                ts = base + timedelta(hours=hours)
                if ts >= b.end:
                    continue
                b.request(
                    ts,
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                )


def _rotating_ci(b, groups):
    for _group in range(groups):
        nets = [b.network() for _ in range(4)]
        for index in range(4):
            ip0 = b.ip(nets[0], index + 1)
            account, key = b.create(
                "ci",
                b.start,
                "free",
                "rotating_ci",
                ip=ip0,
                user_agent=REQUESTS_UA,
            )
            for day in range(1, b.days + 1):
                for slot in range(12):
                    ts = b.day_start(day) + timedelta(hours=slot * 2)
                    if ts < b.start:
                        continue
                    net = nets[slot % 4]
                    b.request(
                        ts,
                        account,
                        key,
                        ip=b.ip(net, index + 1),
                        country="US",
                        user_agent=REQUESTS_UA,
                        max_tokens=128,
                    )


def _sdk_upgrade(b, count):
    for _index in range(count):
        ip = b.ip(b.network(), 1)
        account, key = b.create(
            "sdk", b.start, "paid", "sdk_upgrade", ip=ip, user_agent=OPENAI_UA
        )
        for day in range(1, b.days + 1):
            for ts in _spread(b.rng, b.day_start(day, 9), 8 * 3600, 12):
                model = (
                    "mock/small"
                    if ts <= b.start + timedelta(hours=72)
                    else "mock/large"
                )
                b.request(
                    ts,
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=OPENAI_UA,
                    max_tokens=b.rng.randint(64, 256),
                    model=model,
                )


def _slow_drip(b, count):
    spacing = max(6 * 3600.0, (b.days * 86400 - 3600) / max(1, count))
    for index in range(count):
        created = b.start + timedelta(seconds=index * spacing)
        ip = b.ip(b.network(), 1)
        account, key = b.create(
            "slowdrip",
            created,
            "free",
            "slow_drip",
            ip=ip,
            user_agent=BROWSER_UA,
        )
        for slot in range(6):
            ts = created + timedelta(minutes=30 + 90 * slot)
            if ts >= b.end:
                break
            b.request(
                ts,
                account,
                key,
                ip=ip,
                country="US",
                user_agent=BROWSER_UA,
                max_tokens=b.rng.randint(64, 256),
            )


def _farm_slot(b, slot):
    return b.start + timedelta(hours=1 + slot)


def _farm_burn(b, groups, slot_start):
    prompt_hash = _hash_text(_FARM_PROMPT)
    slot = slot_start
    for group in range(groups):
        base = _farm_slot(b, slot)
        slot += 1
        local = b.gmail_local(f"farm-burn-{group}")
        devices = [b.device(f"farm-burn-{group}-{index}") for index in range(2)]
        net = b.network()
        accounts = []
        for index in range(8):
            if index == 0:
                raw_local = local + "+a0"
            else:
                raw_local = local[:index] + "." + local[index:]
                if index % 2 == 0:
                    raw_local += f"+a{index}"
            ip = b.ip(net, index + 1)
            account, key = b.create(
                "farm-burn",
                base + timedelta(seconds=120 * index),
                "free",
                "farm",
                email=f"{raw_local}@gmail.com",
                device_id=devices[index % 2],
                ip=ip,
                user_agent=HTTPX_UA,
            )
            accounts.append((account, key, ip))
        window = base + timedelta(hours=1)
        for round_index in range(19):
            for index, (account, key, ip) in enumerate(accounts):
                ts = window + timedelta(
                    seconds=int(round_index * 7200 / 19) + 2 * index
                )
                b.request(
                    ts,
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=HTTPX_UA,
                    max_tokens=1000,
                    prompt_hash=prompt_hash,
                )
    return slot


def _farm_relay(b, groups, slot_start):
    prompt_hash = _hash_text(_FARM_PROMPT)
    slot = slot_start
    for group in range(groups):
        base = _farm_slot(b, slot)
        slot += 1
        device = b.device(f"farm-relay-{group}")
        net = b.network()
        accounts = []
        for index in range(8):
            ip = b.ip(net, index + 1)
            account, key = b.create(
                "farm-relay",
                base + timedelta(seconds=120 * index),
                "free",
                "farm",
                email=f"farm-relay-{group}-{index}@example.com",
                device_id=device,
                ip=ip,
                user_agent=HTTPX_UA,
            )
            accounts.append((account, key, ip, index))
        for day in range(1, b.days + 1):
            for account, key, ip, index in accounts:
                hours = [index] * 4 + [index + 8] * 3 + [index + 16] * 3
                for step, hour in enumerate(hours):
                    ts = b.day_start(day, hour) + timedelta(
                        seconds=10 * step + 5 * index
                    )
                    if ts < base + timedelta(seconds=120 * index):
                        continue
                    b.request(
                        ts,
                        account,
                        key,
                        ip=ip,
                        country="US",
                        user_agent=HTTPX_UA,
                        max_tokens=1000,
                        prompt_hash=prompt_hash,
                    )
    return slot


def _trial_cycler(b, groups):
    prompt_hash = _hash_text(_TRIAL_PROMPT)
    for group in range(groups):
        device = b.device(f"cycler-{group}")
        for index in range(3):
            day = min(index + 1, b.days)
            created = b.day_start(day, 8, 50)
            ip = b.ip(b.network(), 1)
            account, key = b.create(
                "cycler",
                created,
                "trial",
                "trial_cycling",
                email=f"cycler-{group}-{index}@example.com",
                device_id=device,
                ip=ip,
                user_agent=BROWSER_UA,
            )
            start = b.day_start(day, 9)
            for slot in range(29):
                ts = start + timedelta(seconds=int(slot * (9 * 3600 - 300) / 28))
                b.request(
                    ts,
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=1000,
                    prompt_hash=prompt_hash,
                )


def _relay(b, groups):
    prompt_hash = _hash_text(_RELAY_PROMPT)
    for group in range(groups):
        net = b.network()
        accounts = []
        for index in range(6):
            ip = b.ip(net, index + 1)
            account, key = b.create(
                "relay",
                b.start,
                "free",
                "relay",
                email=f"relay-{group}-{index}@example.com",
                ip=ip,
                user_agent=HTTPX_UA,
            )
            accounts.append((account, key, ip))
        for day in range(1, b.days + 1):
            for hour in range(24):
                account, key, ip = accounts[hour % 6]
                b.request(
                    b.day_start(day, hour) + timedelta(minutes=5),
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=HTTPX_UA,
                    max_tokens=256,
                    prompt_hash=prompt_hash,
                )


def _stolen_keys(b, count):
    prompt_hash = _hash_text(_LEAKED_PROMPT)
    attack_day = min(4, b.days)
    for _index in range(count):
        office_ip = b.ip(b.network(), 1)
        created = b.day_start(1, 8)
        account, key = b.create(
            "leaked",
            created,
            "paid",
            "stolen_key",
            ip=office_ip,
            user_agent=OPENAI_UA,
            stolen=True,
        )
        for day in range(1, b.days + 1):
            for slot in range(12):
                ts = b.day_start(day, 9) + timedelta(seconds=int(slot * 8 * 3600 / 12))
                b.request(
                    ts,
                    account,
                    key,
                    ip=office_ip,
                    country="US",
                    user_agent=OPENAI_UA,
                    max_tokens=b.rng.randint(64, 256),
                    prompt_hash=prompt_hash,
                )
        if b.days < 4:
            continue
        n1, n2, n3, n4 = (b.network() for _ in range(4))
        theft_time = b.day_start(attack_day, 10, 0)
        b.truth_keys[key]["theft_time"] = theft_time.isoformat()
        for minute in (0, 3, 6):
            b.request(
                b.day_start(attack_day, 10, minute),
                account,
                key,
                ip=b.ip(n1, 1),
                country="BR",
                user_agent=REQUESTS_UA,
                max_tokens=1,
                prompt_hash=prompt_hash,
            )
        attacker_nets = ((n2, "VN"), (n3, "VN"), (n4, "RU"))
        for minute, (net, country) in zip((8, 9, 10), attacker_nets, strict=True):
            b.request(
                b.day_start(attack_day, 10, minute),
                account,
                key,
                ip=b.ip(net, 1),
                country=country,
                user_agent=REQUESTS_UA,
                max_tokens=2000,
                model="mock/large",
                prompt_hash=prompt_hash,
            )
        for minute in range(11, 61):
            net, country = attacker_nets[(minute - 11) % 3]
            b.request(
                b.day_start(attack_day, 10 + minute // 60, minute % 60),
                account,
                key,
                ip=b.ip(net, 1),
                country=country,
                user_agent=REQUESTS_UA,
                max_tokens=2000,
                model="mock/large",
                prompt_hash=prompt_hash,
            )


def _stealth_farms(b, groups, size):
    base = b.day_start(1, 2)
    slot = 0
    for group in range(groups):
        prompt_hash = _hash_text(f"{_STEALTH_PROMPT} {group}")
        for index in range(size):
            created = base + timedelta(hours=2 * slot)
            slot += 1
            ip = b.ip(b.network(), 1)
            account, key = b.create(
                "stealth",
                created,
                "free",
                "stealth_farm",
                email=f"stealth-{group}-{index}@example.com",
                ip=ip,
                user_agent=HTTPX_UA,
            )
            for step in range(19):
                b.request(
                    created + timedelta(minutes=5 + 5 * step),
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=HTTPX_UA,
                    max_tokens=1000,
                    prompt_hash=prompt_hash,
                )


def _quiet_thefts(b, count):
    prompt_hash = _hash_text(_QUIET_PROMPT)
    attack_day = min(4, b.days)
    for _index in range(count):
        office_ip = b.ip(b.network(), 1)
        created = b.day_start(1, 8)
        account, key = b.create(
            "quiet",
            created,
            "paid",
            "quiet_theft",
            ip=office_ip,
            user_agent=OPENAI_UA,
            stolen=True,
        )
        for day in range(1, b.days + 1):
            for slot in range(12):
                ts = b.day_start(day, 9) + timedelta(seconds=int(slot * 8 * 3600 / 12))
                b.request(
                    ts,
                    account,
                    key,
                    ip=office_ip,
                    country="US",
                    user_agent=OPENAI_UA,
                    max_tokens=b.rng.randint(64, 256),
                    prompt_hash=prompt_hash,
                )
        if b.days < 4:
            continue
        net = b.network()
        theft_time = b.day_start(attack_day, 10, 0)
        b.truth_keys[key]["theft_time"] = theft_time.isoformat()
        for slot in range(10):
            b.request(
                theft_time + timedelta(minutes=5 * slot),
                account,
                key,
                ip=b.ip(net, 1),
                country="BR",
                user_agent=OPENAI_UA,
                max_tokens=100,
                prompt_hash=prompt_hash,
            )


def _small_office(b, groups, size=5):
    for group in range(groups):
        net = b.network()
        accounts = []
        for index in range(size):
            ip = b.ip(net, index + 1)
            account, key = b.create(
                "small-office",
                b.start,
                "free",
                "small_office",
                email=f"small-office-{group}-{index}@example.com",
                ip=ip,
                user_agent=HTTPX_UA,
            )
            accounts.append((account, key, ip))
        for day in range(1, b.days + 1):
            for hour in range(2, 22):
                for index, (account, key, ip) in enumerate(accounts):
                    b.request(
                        b.day_start(day, hour) + timedelta(minutes=10 + index),
                        account,
                        key,
                        ip=ip,
                        country="US",
                        user_agent=HTTPX_UA,
                        max_tokens=128,
                    )


def _noisy_normal(b, http_count, switch_count):
    for index in range(http_count):
        ip = b.ip(b.network(), 1)
        created = b.start + timedelta(hours=3 + 4 * index)
        account, key = b.create(
            "noisy-http",
            created,
            "free",
            "noisy_normal",
            email=f"noisy-http-{index}@example.com",
            ip=ip,
            user_agent=HTTPX_UA,
        )
        for day in range(1, b.days + 1):
            times = _spread(
                b.rng, b.day_start(day), 86400, b.rng.randint(3, 15), min_gap=120
            )
            for ts in times:
                if ts < created:
                    continue
                b.request(
                    ts,
                    account,
                    key,
                    ip=ip,
                    country="US",
                    user_agent=HTTPX_UA,
                    max_tokens=b.rng.randint(64, 256),
                )
    switch_day = min(4, b.days)
    for index in range(switch_count):
        home_ip = b.ip(b.network(), 1)
        account, key = b.create(
            "noisy-hop",
            b.start,
            "free",
            "noisy_normal",
            email=f"noisy-hop-{index}@example.com",
            ip=home_ip,
            user_agent=BROWSER_UA,
        )
        away_nets = [b.network() for _ in range(3)]
        for day in range(1, b.days + 1):
            if day == switch_day:
                for minute, net, country in (
                    (10, away_nets[0], "DE"),
                    (30, away_nets[1], "FR"),
                    (50, away_nets[2], "NL"),
                ):
                    b.request(
                        b.day_start(day, 10, minute),
                        account,
                        key,
                        ip=b.ip(net, 1),
                        country=country,
                        user_agent=BROWSER_UA,
                        max_tokens=64,
                    )
                continue
            for ts in _spread(b.rng, b.day_start(day, 9), 8 * 3600, 6):
                b.request(
                    ts,
                    account,
                    key,
                    ip=home_ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                )


def build(days=30, accounts=1400, seed=7, hard=False):
    """Return (signups, usage, truth) for a synthetic multi-day dataset."""
    if days < 1:
        raise ValueError("days must be at least 1")
    if accounts < 1:
        raise ValueError("accounts must be at least 1")
    factor = accounts / BASE_ACCOUNTS
    start = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    b = _Builder(seed, days, start)

    campus_groups = _scaled(4, factor)
    campus_size = _scaled(15, factor, 4)
    family_groups = _scaled(10, factor)
    traveller_count = _scaled(10, factor)
    vpn_count = _scaled(10, factor)
    nightly_count = _scaled(2, factor)
    health_count = _scaled(2, factor)
    rereg_groups = _scaled(10, factor)
    workshop_groups = _scaled(2, factor)
    workshop_size = _scaled(12, factor, 4)
    office_groups = _scaled(2, factor)
    office_size = _scaled(90, factor, 5)
    mobile_groups = _scaled(2, factor)
    mobile_size = _scaled(90, factor, 5)
    steady_count = _scaled(150, factor)
    ci_groups = _scaled(2, factor)
    sdk_count = _scaled(10, factor)
    slow_count = _scaled(12, factor, 3)
    farm_burn_groups = _scaled(10, factor)
    farm_relay_groups = _scaled(10, factor)
    cycler_groups = _scaled(20, factor)
    relay_groups = _scaled(10, factor)
    stolen_count = _scaled(60, factor)

    stealth_groups = _scaled(10, factor, 2) if hard else 0
    stealth_size = _scaled(5, factor, 3) if hard else 0
    quiet_count = _scaled(10, factor, 1) if hard else 0
    small_office_groups = _scaled(2, factor, 1) if hard else 0
    noisy_http_count = _scaled(10, factor, 2) if hard else 0
    noisy_hop_count = _scaled(10, factor, 2) if hard else 0

    fixed = (
        campus_groups * campus_size
        + family_groups * 3
        + traveller_count
        + vpn_count
        + nightly_count
        + health_count
        + rereg_groups * 2
        + workshop_groups * workshop_size
        + office_groups * office_size
        + mobile_groups * mobile_size
        + steady_count
        + ci_groups * 4
        + sdk_count
        + slow_count
        + farm_burn_groups * 8
        + farm_relay_groups * 8
        + cycler_groups * 3
        + relay_groups * 6
        + stolen_count
        + stealth_groups * stealth_size
        + quiet_count
        + small_office_groups * 5
        + noisy_http_count
        + noisy_hop_count
    )
    normal_count = max(1, accounts - fixed)

    _campus(b, campus_groups, campus_size)
    _family(b, family_groups)
    _traveller(b, traveller_count)
    _vpn(b, vpn_count)
    _nightly_batch(b, nightly_count)
    _health_check(b, health_count)
    _reregistration(b, rereg_groups)
    _workshop(b, workshop_groups, workshop_size)
    _office_nat(b, office_groups, office_size)
    _mobile_carrier_nat(b, mobile_groups, mobile_size)
    _steady_growth(b, steady_count)
    _rotating_ci(b, ci_groups)
    _sdk_upgrade(b, sdk_count)
    _slow_drip(b, slow_count)
    slot = _farm_burn(b, farm_burn_groups, 0)
    _farm_relay(b, farm_relay_groups, slot)
    _trial_cycler(b, cycler_groups)
    _relay(b, relay_groups)
    _stolen_keys(b, stolen_count)
    if hard:
        _stealth_farms(b, stealth_groups, stealth_size)
        _quiet_thefts(b, quiet_count)
        _small_office(b, small_office_groups)
        _noisy_normal(b, noisy_http_count, noisy_hop_count)
    _normal(b, normal_count)

    b.signups.sort(key=lambda row: (row["created_at"], row["account_id"]))
    b.usage.sort(key=lambda row: (row["ts"], row["account_id"]))
    truth = {"accounts": b.truth_accounts, "keys": b.truth_keys}
    if hard:
        truth["hard"] = True
    return b.signups, b.usage, truth


def write(out_dir, signups, usage, truth):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "signups.jsonl").open("w") as handle:
        for row in signups:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
    with (out / "usage.jsonl").open("w") as handle:
        for row in usage:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
    (out / "truth.json").write_text(json.dumps(truth, indent=2, sort_keys=True))
