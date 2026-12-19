"""Canary key trips, armed client fingerprints and alert webhooks."""

import json
import sys
import threading
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import timedelta

from meterkeep.clock import parse_time

ARM_WINDOW = timedelta(days=7)
WEBHOOK_TIMEOUT = 3


def alert(url, payload):
    """POST a canary alert from a background thread; never blocks the caller."""

    def send():
        data = json.dumps(payload).encode()
        request = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=WEBHOOK_TIMEOUT) as response:
                response.read()
        except (urllib.error.URLError, OSError, ValueError) as exc:
            sys.stderr.write(f"canary alert failed: {exc}\n")

    threading.Thread(target=send, daemon=True).start()


class CanaryManager:
    def __init__(self, store):
        self._store = store
        self._lock = threading.RLock()
        self._trips = []
        self._alerted = set()
        self._real_hits = defaultdict(set)
        for row in store.read("canary"):
            self._index(row)

    def _index(self, row):
        self._trips.append(row)
        self._alerted.add((row.get("key_id"), row.get("network")))

    def record_trip(self, record, ts, identity, model, prompt_hash):
        """Store a trip and return True when it is this key's first from the
        network."""
        with self._lock:
            row = {
                "ts": ts.isoformat(),
                "key_id": record.key_id,
                "label": record.label,
                "network": identity.network,
                "country": identity.country,
                "ua_family": identity.ua_family,
                "header_order": identity.header_order,
                "model": model,
                "prompt_hash": prompt_hash,
            }
            first = (record.key_id, identity.network) not in self._alerted
            self._store.append("canary", row)
            self._index(row)
            return first

    def _matching_trips(self, network, ua_family, header_order, ts):
        matches = []
        with self._lock:
            for row in self._trips:
                if row.get("network") != network:
                    continue
                armed_at = parse_time(row["ts"])
                if not armed_at <= ts < armed_at + ARM_WINDOW:
                    continue
                same_ua = row.get("ua_family") == ua_family
                same_order = (
                    bool(header_order) and row.get("header_order") == header_order
                )
                if same_ua or same_order:
                    matches.append(row)
        return matches

    def match_key_ids(self, network, ua_family, header_order, ts):
        return sorted(
            {
                row["key_id"]
                for row in self._matching_trips(network, ua_family, header_order, ts)
            }
        )

    def record_real_hit(self, canary_key_ids, real_key_id):
        with self._lock:
            for canary_key_id in canary_key_ids:
                self._real_hits[canary_key_id].add(real_key_id)

    def canaries_view(self, canary_records):
        with self._lock:
            view = []
            for record in sorted(canary_records, key=lambda item: item.key_id):
                trips = [row for row in self._trips if row["key_id"] == record.key_id]
                last = trips[-1] if trips else None
                armed_until = (
                    max(parse_time(row["ts"]) for row in trips) + ARM_WINDOW
                    if trips
                    else None
                )
                view.append(
                    {
                        "key_id": record.key_id,
                        "label": record.label,
                        "trips": len(trips),
                        "first_trip": trips[0]["ts"] if trips else None,
                        "last_trip": last["ts"] if last else None,
                        "network": last.get("network") if last else None,
                        "country": last.get("country") if last else None,
                        "ua_family": last.get("ua_family") if last else None,
                        "armed_until": armed_until.isoformat() if armed_until else None,
                        "real_keys_hit": len(self._real_hits.get(record.key_id, ())),
                    }
                )
            return view
