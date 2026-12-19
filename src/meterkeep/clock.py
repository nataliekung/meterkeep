from datetime import UTC, datetime

from meterkeep.identity import header_value

SIM_TIME_HEADER = "X-Meterkeep-Sim-Time"


def parse_time(value):
    parsed = datetime.fromisoformat(value.strip())
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def request_time(headers, peer_trusted, sim_enabled):
    if peer_trusted and sim_enabled:
        raw = header_value(headers, SIM_TIME_HEADER)
        if raw:
            try:
                return parse_time(raw)
            except ValueError:
                pass
    return datetime.now(UTC)
