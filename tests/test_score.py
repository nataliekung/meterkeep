import pytest

from meterkeep.score import combine, decide


def test_combine_and_decision_boundaries():
    assert decide(0.0) == "allow"
    assert decide(0.29) == "allow"
    assert decide(0.3) == "throttle"
    assert decide(0.6) == "throttle"
    assert decide(0.61) == "challenge"
    assert decide(0.85) == "challenge"
    assert decide(0.86) == "block"
    assert combine([]) == 0.0
    assert combine(["key_probed"]) == pytest.approx(0.6)
    assert combine(["key_probed", "hop_networks", "hop_countries"]) == pytest.approx(
        0.831
    )
    assert (
        decide(combine(["key_probed", "hop_networks", "hop_countries"])) == "challenge"
    )
    assert combine(["farm_group", "quota_speed", "young"]) == pytest.approx(0.7795)
    assert combine(["farm_group", "quota_speed", "young", "rpm"]) == pytest.approx(
        0.84565
    )
    assert decide(combine(["farm_group", "quota_speed", "young", "rpm"])) == "challenge"
