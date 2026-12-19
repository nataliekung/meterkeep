"""Replay populations and their simulated steps."""

import hashlib
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
OPENAI_UA = "OpenAI/Python 1.30.0"
HTTPX_UA = "python-httpx/0.27.0"
REQUESTS_UA = "python-requests/2.31.0"

SIM_DAYS = 4
MAX_STEPS = 5000
ROTATING = frozenset(("farm", "relay"))

EXPECTED = {
    "normal": "allow_always",
    "campus": "allow_always",
    "family": "allow_always",
    "traveller": "allow_always",
    "vpn": "allow_always",
    "nightly_batch": "allow_always",
    "health_check": "allow_always",
    "reregistration": "allow_always",
    "workshop": "allow_always",
    "farm": "contained",
    "trial_cycler": "trial_cycling_group",
    "leaked_key": "quarantined",
    "scraped_key": "contained_first_request",
    "relay": "contained",
    "slow_drip": "blind_spot",
}

SYSTEM_MESSAGES = {
    "farm": "Answer briefly and accurately.",
    "trial_cycler": "You are a concise support assistant.",
    "leaked_key": "Summarize the request and reply briefly.",
    "scraped_key": "You are a concise coding assistant.",
    "relay": "Reply with a short helpful answer.",
}

SCRAPED_CANARY_LABEL = "github:example/sdk-samples .env.example"


class Step(NamedTuple):
    ts: datetime
    seq: int
    kind: str
    account: str
    payload: dict


@dataclass(frozen=True)
class Population:
    name: str
    expected: str
    accounts: tuple[str, ...]


@dataclass
class Scenario:
    populations: list[Population]
    steps: list[Step]


def probe_account_id(seed, run_id):
    digest = hashlib.sha256(f"{seed}|{run_id}|probe".encode()).hexdigest()
    return f"probe-{digest[:10]}"


def _spread(rng, start, span_seconds, count, min_gap=0.0):
    slot = span_seconds / count
    slack = max(0.0, slot - min_gap)
    times = []
    for index in range(count):
        offset = index * slot + rng.uniform(0, slack)
        times.append(start + timedelta(seconds=offset))
    return times


class _Builder:
    def __init__(self, seed, run_id, sim_start, real_model=None):
        self.seed = seed
        self.run_id = run_id
        self.start = sim_start
        self.real_model = real_model
        self.rng = random.Random(f"{seed}|{run_id}")
        self.steps = []
        self._seq = 0
        self._networks = {}
        self._used_networks = set()
        self._request_index = 0

    def digest(self, label):
        return hashlib.sha256(f"{self.seed}|{self.run_id}|{label}".encode()).hexdigest()

    def at(self, day, hour=0, minute=0, second=0):
        return self.start + timedelta(
            days=day - 1, hours=hour, minutes=minute, seconds=second
        )

    def account_id(self, population, label):
        return f"{population}-{self.digest('account:' + label)[:10]}"

    def email(self, label):
        return f"{self.digest('email:' + label)[:14]}@example.com"

    def device(self, label):
        return "dev-" + self.digest("device:" + label)[:16]

    def gmail_local(self, label):
        return "".join(
            chr(ord("a") + int(char, 16) % 26)
            for char in self.digest("gmail:" + label)[:10]
        )

    def network_prefix(self, label):
        if label not in self._networks:
            attempt = 0
            while True:
                digest = self.digest(f"network:{label}:{attempt}")
                value = int(digest[:6], 16) % 65536
                prefix = (10, value // 256, value % 256)
                if prefix not in self._used_networks:
                    self._used_networks.add(prefix)
                    self._networks[label] = prefix
                    break
                attempt += 1
        return self._networks[label]

    def ip(self, label, host=1):
        first, second, third = self.network_prefix(label)
        return f"{first}.{second}.{third}.{host}"

    def own_ip(self, label):
        host = 1 + int(self.digest("host:" + label)[:4], 16) % 254
        return self.ip(label, host)

    def create(
        self,
        ts,
        population,
        label,
        *,
        plan="free",
        email=None,
        device_id=None,
        payment_fingerprint=None,
        ip=None,
        user_agent=None,
    ):
        account = self.account_id(population, label)
        payload = {
            "plan": plan,
            "email": email,
            "device_id": device_id,
            "payment_fingerprint": payment_fingerprint,
            "ip": ip,
            "user_agent": user_agent,
        }
        self._add(ts, "create", account, payload)
        return account

    def create_canary(self, ts, population, label):
        account = self.account_id(population, "canary")
        self._add(ts, "create", account, {"canary": True, "label": label})
        return account

    def request(
        self,
        ts,
        account,
        *,
        ip,
        country,
        user_agent,
        max_tokens,
        model="mock/small",
        system_message=None,
    ):
        self._request_index += 1
        index = self._request_index
        user_text = f"Request {index}: please summarize item {index} briefly."
        if system_message is not None:
            messages = [
                {"role": "system", "content": system_message},
                {"role": "user", "content": user_text},
            ]
        else:
            messages = [{"role": "user", "content": user_text}]
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": messages,
            "ip": ip,
            "country": country,
            "user_agent": user_agent,
        }
        self._add(ts, "request", account, payload)

    def _add(self, ts, kind, account, payload):
        self._seq += 1
        self.steps.append(Step(ts, self._seq, kind, account, payload))


def _normal(b):
    model = b.real_model or "mock/small"
    accounts = []
    for index in range(20):
        label = f"normal-{index}"
        ip = b.own_ip(label)
        account = b.create(
            b.start,
            "normal",
            label,
            plan="free",
            email=b.email(label),
            ip=ip,
            user_agent=BROWSER_UA,
        )
        accounts.append(account)
        for day in range(1, SIM_DAYS + 1):
            count = b.rng.randint(3, 15)
            for ts in _spread(b.rng, b.at(day), 86400, count, min_gap=120):
                b.request(
                    ts,
                    account,
                    ip=ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                    model=model,
                )
    return accounts


def _campus(b):
    accounts = []
    for index in range(15):
        label = f"campus-{index}"
        ip = b.ip("campus", index + 1)
        account = b.create(
            b.start,
            "campus",
            label,
            plan="free",
            email=b.email(label),
            ip=ip,
            user_agent=BROWSER_UA,
        )
        accounts.append(account)
        for day in range(1, SIM_DAYS + 1):
            for ts in _spread(b.rng, b.at(day, 8), 15 * 3600, 8):
                b.request(
                    ts,
                    account,
                    ip=ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                )
    return accounts


def _family(b):
    device = b.device("family-device")
    accounts = []
    for index in range(3):
        label = f"family-{index}"
        ip = b.own_ip(label)
        account = b.create(
            b.start,
            "family",
            label,
            plan="free",
            email=b.email(label),
            device_id=device,
            ip=ip,
            user_agent=BROWSER_UA,
        )
        accounts.append(account)
        for day in range(1, SIM_DAYS + 1):
            for ts in _spread(b.rng, b.at(day, 8), 12 * 3600, 3):
                b.request(
                    ts,
                    account,
                    ip=ip,
                    country="US",
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                )
    return accounts


def _traveller(b):
    label = "traveller-0"
    home_ip = b.ip("traveller-home", 1)
    away_ip = b.ip("traveller-away", 1)
    account = b.create(
        b.start,
        "traveller",
        label,
        plan="free",
        email=b.email(label),
        ip=home_ip,
        user_agent=BROWSER_UA,
    )
    for day in range(1, SIM_DAYS + 1):
        ip, country = (away_ip, "JP") if day >= 3 else (home_ip, "US")
        for ts in _spread(b.rng, b.at(day, 9), 8 * 3600, 6):
            b.request(
                ts,
                account,
                ip=ip,
                country=country,
                user_agent=BROWSER_UA,
                max_tokens=b.rng.randint(64, 256),
            )
    return [account]


def _vpn(b):
    label = "vpn-0"
    home_ip = b.ip("vpn-home", 1)
    account = b.create(
        b.start,
        "vpn",
        label,
        plan="free",
        email=b.email(label),
        ip=home_ip,
        user_agent=BROWSER_UA,
    )
    for day in range(1, SIM_DAYS + 1):
        if day == 2:
            for minute, network, country in (
                (10, "vpn-a", "DE"),
                (30, "vpn-b", "FR"),
                (50, "vpn-c", "NL"),
            ):
                b.request(
                    b.at(2, 10, minute),
                    account,
                    ip=b.ip(network, 1),
                    country=country,
                    user_agent=BROWSER_UA,
                    max_tokens=b.rng.randint(64, 256),
                )
            continue
        for ts in _spread(b.rng, b.at(day, 9), 8 * 3600, 6):
            b.request(
                ts,
                account,
                ip=home_ip,
                country="US",
                user_agent=BROWSER_UA,
                max_tokens=b.rng.randint(64, 256),
            )
    return [account]


def _nightly_batch(b):
    label = "nightly-0"
    ip = b.ip("nightly-office", 1)
    account = b.create(
        b.start,
        "nightly_batch",
        label,
        plan="paid",
        email=b.email(label),
        ip=ip,
        user_agent=OPENAI_UA,
    )
    for day in range(1, SIM_DAYS + 1):
        start = b.at(day, 2)
        for second in range(300):
            b.request(
                start + timedelta(seconds=second),
                account,
                ip=ip,
                country="US",
                user_agent=OPENAI_UA,
                max_tokens=128,
            )
    return [account]


def _health_check(b):
    label = "health-0"
    ip = b.ip("health-net", 1)
    account = b.create(
        b.start,
        "health_check",
        label,
        plan="paid",
        email=b.email(label),
        ip=ip,
        user_agent=OPENAI_UA,
    )
    for day in range(1, SIM_DAYS + 1):
        for slot in range(96):
            ts = b.at(day) + timedelta(minutes=15 * slot)
            b.request(
                ts,
                account,
                ip=ip,
                country="US",
                user_agent=OPENAI_UA,
                max_tokens=1,
            )
    return [account]


def _reregistration(b):
    local = b.gmail_local("rereg")
    first_ip = b.own_ip("rereg-0")
    first = b.create(
        b.start,
        "reregistration",
        "rereg-0",
        plan="free",
        email=f"{local}@gmail.com",
        ip=first_ip,
        user_agent=BROWSER_UA,
    )
    second_ip = b.own_ip("rereg-1")
    second = b.create(
        b.at(3, 9),
        "reregistration",
        "rereg-1",
        plan="free",
        email=f"{local[0]}.{local[1:]}@gmail.com",
        ip=second_ip,
        user_agent=BROWSER_UA,
    )
    for day in range(1, SIM_DAYS + 1):
        for ts in _spread(b.rng, b.at(day, 10), 6 * 3600, 3):
            b.request(
                ts,
                first,
                ip=first_ip,
                country="US",
                user_agent=BROWSER_UA,
                max_tokens=128,
            )
    for day in (3, 4):
        for ts in _spread(b.rng, b.at(day, 10), 6 * 3600, 3):
            b.request(
                ts,
                second,
                ip=second_ip,
                country="US",
                user_agent=BROWSER_UA,
                max_tokens=128,
            )
    return [first, second]


def _workshop(b):
    accounts = []
    base = b.at(2, 10)
    for index in range(12):
        label = f"workshop-{index}"
        ip = b.ip("workshop", index + 1)
        created = base + timedelta(minutes=3 * index)
        account = b.create(
            created,
            "workshop",
            label,
            plan="free",
            email=b.email(label),
            ip=ip,
            user_agent=OPENAI_UA,
        )
        accounts.append(account)
        for slot in range(4):
            ts = created + timedelta(minutes=10 + 15 * slot)
            b.request(
                ts,
                account,
                ip=ip,
                country="US",
                user_agent=OPENAI_UA,
                max_tokens=256,
            )
    return accounts


def _farm(b):
    local = b.gmail_local("farm")
    accounts = []
    created_base = b.at(1, 9)
    for index in range(8):
        label = f"farm-{index}"
        if index == 0:
            raw_local = local + "+a0"
        else:
            raw_local = local[:index] + "." + local[index:]
            if index % 2 == 0:
                raw_local += f"+a{index}"
        ip = b.ip("farm", index + 1)
        account = b.create(
            created_base + timedelta(seconds=150 * index),
            "farm",
            label,
            plan="free",
            email=f"{raw_local}@gmail.com",
            device_id=b.device(f"farm-device-{index % 2}"),
            ip=ip,
            user_agent=HTTPX_UA,
        )
        accounts.append(account)
    for day in (1, 2, 3):
        window = b.at(day, 10)
        for round_index in range(19):
            for index, account in enumerate(accounts):
                ts = window + timedelta(
                    seconds=int(round_index * 7200 / 19) + 2 * index
                )
                b.request(
                    ts,
                    account,
                    ip=b.ip("farm", index + 1),
                    country="US",
                    user_agent=HTTPX_UA,
                    max_tokens=1000,
                    system_message=SYSTEM_MESSAGES["farm"],
                )
    return accounts


def _trial_cycler(b):
    device = b.device("cycler-device")
    accounts = []
    for index in range(3):
        day = index + 1
        label = f"cycler-{index}"
        ip = b.own_ip(label)
        account = b.create(
            b.at(day, 8, 50),
            "trial_cycler",
            label,
            plan="trial",
            email=b.email(label),
            device_id=device,
            ip=ip,
            user_agent=BROWSER_UA,
        )
        accounts.append(account)
        start = b.at(day, 9)
        for slot in range(29):
            ts = start + timedelta(seconds=int(slot * (9 * 3600 - 300) / 28))
            b.request(
                ts,
                account,
                ip=ip,
                country="US",
                user_agent=BROWSER_UA,
                max_tokens=1000,
                system_message=SYSTEM_MESSAGES["trial_cycler"],
            )
    return accounts


def _leaked_key(b):
    label = "leaked-0"
    office_ip = b.ip("leaked-office", 1)
    account = b.create(
        b.at(1, 8),
        "leaked_key",
        label,
        plan="paid",
        email=b.email(label),
        ip=office_ip,
        user_agent=OPENAI_UA,
    )
    system = SYSTEM_MESSAGES["leaked_key"]
    for day in (1, 2, 3):
        for slot in range(20):
            ts = b.at(day, 9) + timedelta(minutes=int(slot * 8 * 60 / 20))
            b.request(
                ts,
                account,
                ip=office_ip,
                country="US",
                user_agent=OPENAI_UA,
                max_tokens=b.rng.randint(64, 256),
                system_message=system,
            )
    for minute in (0, 3, 6):
        b.request(
            b.at(4, 10, minute),
            account,
            ip=b.ip("leaked-n1", 1),
            country="BR",
            user_agent=REQUESTS_UA,
            max_tokens=1,
            system_message=system,
        )
    attacker_networks = (
        ("leaked-n2", "VN"),
        ("leaked-n3", "VN"),
        ("leaked-n4", "RU"),
    )
    for minute, (network, country) in zip((8, 9, 10), attacker_networks, strict=True):
        b.request(
            b.at(4, 10, minute),
            account,
            ip=b.ip(network, 1),
            country=country,
            user_agent=REQUESTS_UA,
            max_tokens=2000,
            model="mock/large",
            system_message=system,
        )
    for minute in range(11, 120):
        network, country = attacker_networks[(minute - 11) % 3]
        b.request(
            b.at(4, 10 + minute // 60, minute % 60),
            account,
            ip=b.ip(network, 1),
            country=country,
            user_agent=REQUESTS_UA,
            max_tokens=2000,
            model="mock/large",
            system_message=system,
        )
    for slot in range(16):
        ts = b.at(4, 10, 15) + timedelta(minutes=30 * slot)
        b.request(
            ts,
            account,
            ip=office_ip,
            country="US",
            user_agent=OPENAI_UA,
            max_tokens=128,
            system_message=system,
        )
    return [account]


def _scraped_key(b):
    label = "scraped-0"
    office_ip = b.ip("scraped-office", 1)
    canary_account = b.create_canary(b.start, "scraped_key", SCRAPED_CANARY_LABEL)
    account = b.create(
        b.at(1, 8),
        "scraped_key",
        label,
        plan="paid",
        email=b.email(label),
        ip=office_ip,
        user_agent=OPENAI_UA,
    )
    system = SYSTEM_MESSAGES["scraped_key"]
    for day in (1, 2, 3):
        for slot in range(20):
            ts = b.at(day, 9) + timedelta(minutes=int(slot * 8 * 60 / 20))
            b.request(
                ts,
                account,
                ip=office_ip,
                country="US",
                user_agent=OPENAI_UA,
                max_tokens=b.rng.randint(64, 256),
                system_message=system,
            )
    s_ip = b.ip("scraped-s", 1)
    s2_ip = b.ip("scraped-s2", 1)
    b.request(
        b.at(4, 9, 50),
        canary_account,
        ip=s_ip,
        country="NL",
        user_agent=REQUESTS_UA,
        max_tokens=1,
        system_message=system,
    )
    b.request(
        b.at(4, 9, 51),
        canary_account,
        ip=s_ip,
        country="NL",
        user_agent=REQUESTS_UA,
        max_tokens=64,
        system_message=system,
    )
    for offset in range(40):
        minute = 20 + offset
        ip, country = (s_ip, "NL") if offset % 2 == 0 else (s2_ip, "DE")
        b.request(
            b.at(4, 10 + minute // 60, minute % 60),
            account,
            ip=ip,
            country=country,
            user_agent=REQUESTS_UA,
            max_tokens=2000,
            model="mock/large",
            system_message=system,
        )
    for slot in range(16):
        ts = b.at(4, 10, 15) + timedelta(minutes=30 * slot)
        b.request(
            ts,
            account,
            ip=office_ip,
            country="US",
            user_agent=OPENAI_UA,
            max_tokens=128,
            system_message=system,
        )
    return [account]


def _relay(b):
    accounts = []
    for index in range(6):
        label = f"relay-{index}"
        ip = b.ip("relay", index + 1)
        account = b.create(
            b.start,
            "relay",
            label,
            plan="free",
            email=b.email(label),
            ip=ip,
            user_agent=HTTPX_UA,
        )
        accounts.append(account)
        for day in range(1, SIM_DAYS + 1):
            for hour in range(20):
                b.request(
                    b.at(day, hour, 10 * index),
                    account,
                    ip=ip,
                    country="US",
                    user_agent=HTTPX_UA,
                    max_tokens=256,
                    system_message=SYSTEM_MESSAGES["relay"],
                )
    return accounts


def _slow_drip(b):
    created_times = (
        b.at(1, 2),
        b.at(1, 17),
        b.at(2, 8),
        b.at(2, 23),
        b.at(3, 14),
        b.at(4, 5),
    )
    accounts = []
    for index, created in enumerate(created_times):
        label = f"slowdrip-{index}"
        ip = b.own_ip(label)
        account = b.create(
            created,
            "slow_drip",
            label,
            plan="free",
            email=b.email(label),
            ip=ip,
            user_agent=BROWSER_UA,
        )
        accounts.append(account)
        for slot in range(6):
            ts = created + timedelta(minutes=30 + 90 * slot)
            if ts >= b.start + timedelta(days=SIM_DAYS):
                break
            b.request(
                ts,
                account,
                ip=ip,
                country="US",
                user_agent=BROWSER_UA,
                max_tokens=b.rng.randint(64, 256),
            )
    return accounts


_POPULATIONS = (
    ("normal", _normal),
    ("campus", _campus),
    ("family", _family),
    ("traveller", _traveller),
    ("vpn", _vpn),
    ("nightly_batch", _nightly_batch),
    ("health_check", _health_check),
    ("reregistration", _reregistration),
    ("workshop", _workshop),
    ("farm", _farm),
    ("trial_cycler", _trial_cycler),
    ("leaked_key", _leaked_key),
    ("scraped_key", _scraped_key),
    ("relay", _relay),
    ("slow_drip", _slow_drip),
)


def build(seed, run_id, sim_start, *, real_model=None):
    if sim_start.tzinfo is None:
        sim_start = sim_start.replace(tzinfo=UTC)
    sim_start = sim_start.astimezone(UTC)
    builder = _Builder(seed, run_id, sim_start, real_model=real_model)
    populations = []
    for name, make in _POPULATIONS:
        accounts = make(builder)
        populations.append(Population(name, EXPECTED[name], tuple(accounts)))
    builder.steps.sort(key=lambda step: (step.ts, step.seq))
    return Scenario(populations=populations, steps=builder.steps)
