from datetime import UTC, datetime

import pytest

from meterkeep.clock import parse_time, request_time


def test_parse_time_naive_is_utc():
    parsed = parse_time("2026-12-01T10:00:00")
    assert parsed == datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    assert parsed.tzinfo is not None


def test_parse_time_z_and_offset():
    assert parse_time("2026-12-01T10:00:00Z") == datetime(
        2026, 12, 1, 10, 0, tzinfo=UTC
    )
    assert parse_time("2026-12-01T12:00:00+02:00") == datetime(
        2026, 12, 1, 10, 0, tzinfo=UTC
    )


def test_parse_time_invalid_raises():
    with pytest.raises(ValueError):
        parse_time("not a time")


def test_simulated_time_requires_trusted_and_enabled():
    headers = {"X-Meterkeep-Sim-Time": "2026-12-01T10:00:00Z"}
    sim = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    assert request_time(headers, peer_trusted=True, sim_enabled=True) == sim
    assert request_time(headers, peer_trusted=False, sim_enabled=True) != sim
    assert request_time(headers, peer_trusted=True, sim_enabled=False) != sim


def test_request_time_defaults_to_now_when_header_invalid():
    before = datetime.now(UTC)
    result = request_time(
        {"X-Meterkeep-Sim-Time": "garbage"}, peer_trusted=True, sim_enabled=True
    )
    after = datetime.now(UTC)
    assert before <= result <= after
    assert result.tzinfo is not None


def test_request_time_naive_header_is_utc():
    result = request_time(
        {"X-Meterkeep-Sim-Time": "2026-12-01T10:00:00"},
        peer_trusted=True,
        sim_enabled=True,
    )
    assert result == datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
