import math
import threading
from datetime import UTC

from meterkeep import pricing
from meterkeep.clock import parse_time

_TOLERANCE = 1e-12


class Budget:
    """Daily cap on real spend: reserve the worst case, then settle actual cost."""

    def __init__(self, daily_budget_usd):
        self.cap = daily_budget_usd
        self._lock = threading.Lock()
        self._spent = {}
        self._reserved = {}

    def load_spent(self, events):
        with self._lock:
            for event in events:
                if event.get("simulated"):
                    continue
                cost = float(event.get("cost_usd") or 0.0)
                if cost <= 0:
                    continue
                wall_ts = parse_time(event.get("wall_ts") or event["ts"])
                day = wall_ts.astimezone(UTC).date().isoformat()
                self._spent[day] = self._spent.get(day, 0.0) + cost

    def _used(self, day):
        return self._spent.get(day, 0.0) + self._reserved.get(day, 0.0)

    def reserve(self, day, model, prompt_tokens, max_tokens, default_max=4096):
        """Return (reserved_usd, allowed_max_tokens) or None when refused."""
        with self._lock:
            remaining = self.cap - self._used(day)
            if remaining <= _TOLERANCE:
                return None
            worst = pricing.worst_case(model, prompt_tokens, max_tokens, default_max)
            if worst <= remaining + _TOLERANCE:
                self._reserved[day] = self._reserved.get(day, 0.0) + worst
                return worst, max_tokens
            input_cost = pricing.cost(model, prompt_tokens, 0)
            per_token = pricing.cost(model, 0, 1)
            if per_token <= 0:
                return None
            fit = math.floor((remaining - input_cost + _TOLERANCE) / per_token)
            while (
                fit > 0
                and pricing.cost(model, prompt_tokens, fit) > remaining + _TOLERANCE
            ):
                fit -= 1
            if fit < 1:
                return None
            amount = pricing.cost(model, prompt_tokens, fit)
            self._reserved[day] = self._reserved.get(day, 0.0) + amount
            return amount, fit

    def settle(self, day, reserved_usd, actual_usd):
        with self._lock:
            self._reserved[day] = max(0.0, self._reserved.get(day, 0.0) - reserved_usd)
            self._spent[day] = self._spent.get(day, 0.0) + actual_usd
