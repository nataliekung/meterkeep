import pytest

from meterkeep.pricing import cost, estimate_tokens, is_mock, worst_case


def test_cost_math():
    assert cost("mock/small", 1_000_000, 1_000_000) == pytest.approx(0.20)
    assert cost("mock/large", 500_000, 0) == pytest.approx(1.50)
    assert cost("mock/other", 1_000_000, 1_000_000) == pytest.approx(1.80)
    assert cost("fireworks/llama", 1_000_000, 1_000_000) == pytest.approx(1.80)


def test_worst_case_uses_default_max_when_none():
    assert worst_case("mock/large", 0, 1000) == pytest.approx(0.003)
    assert worst_case("mock/large", 0, None, default_max=2000) == pytest.approx(0.006)
    assert worst_case("mock/large", 1000, None) == pytest.approx(
        cost("mock/large", 1000, 4096)
    )


def test_estimate_tokens():
    assert estimate_tokens("") == 1
    assert estimate_tokens("a") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_is_mock():
    assert is_mock("mock/small")
    assert not is_mock("fireworks/llama")
    assert not is_mock("")
