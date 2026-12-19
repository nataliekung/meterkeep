import hashlib

import pytest

from meterkeep.identity import identify, is_trusted, network_of, ua_family


def test_is_trusted_ip_and_cidr():
    assert is_trusted("127.0.0.1", ["127.0.0.1"])
    assert is_trusted("10.1.2.3", ["10.1.0.0/16"])
    assert not is_trusted("203.0.113.5", ["127.0.0.1", "::1"])
    assert not is_trusted("not-an-ip", ["127.0.0.1"])
    assert not is_trusted("10.1.2.3", ["garbage"])


def test_identify_trusted_peer():
    headers = {
        "X-Meterkeep-End-User-IP": "198.51.100.1, 203.0.113.7",
        "X-Meterkeep-End-User-Agent": "curl/8.0",
        "User-Agent": "ignored",
        "X-Meterkeep-Country": "us",
    }
    ident = identify(headers, "127.0.0.1", trusted=True)
    assert ident.ip == "203.0.113.7"
    assert ident.network == "203.0.113.0/24"
    assert ident.country == "US"
    assert ident.user_agent == "curl/8.0"
    assert ident.ua_family == "curl"
    assert ident.header_order == ""


def test_identify_trusted_fallbacks():
    ident = identify({"User-Agent": "Mozilla/5.0"}, "127.0.0.1", trusted=True)
    assert ident.ip == "127.0.0.1"
    assert ident.country == "??"
    assert ident.ua_family == "browser"

    ident = identify(
        {"X-Meterkeep-End-User-IP": "bad-ip", "X-Meterkeep-Country": "USA"},
        "127.0.0.1",
        trusted=True,
    )
    assert ident.ip == "127.0.0.1"
    assert ident.country == "??"


def test_identify_untrusted_peer_ignores_end_user_headers():
    headers = {
        "X-Meterkeep-End-User-IP": "203.0.113.7",
        "X-Forwarded-For": "203.0.113.7",
        "User-Agent": "openai/1.0",
    }
    ident = identify(headers, "198.51.100.20", trusted=False)
    assert ident.ip == "198.51.100.20"
    assert ident.country == "??"
    expected = hashlib.sha256(b"x-meterkeep-end-user-ip,x-forwarded-for,user-agent")
    assert ident.header_order == expected.hexdigest()[:12]


def test_identify_forwarded_for_only_when_configured():
    headers = {"X-Forwarded-For": "203.0.113.7"}
    ident = identify(
        headers,
        "127.0.0.1",
        trusted=True,
        ip_header="X-Forwarded-For",
    )
    assert ident.ip == "203.0.113.7"


def test_header_order_changes_with_order():
    a = identify({"A": "1", "B": "2"}, "198.51.100.20", trusted=False)
    b = identify({"B": "2", "A": "1"}, "198.51.100.20", trusted=False)
    assert a.header_order != b.header_order


@pytest.mark.parametrize(
    ("ip", "expected"),
    [
        ("203.0.113.77", "203.0.113.0/24"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1::/48"),
        ("::ffff:203.0.113.77", "203.0.113.0/24"),
        ("not-an-ip", "unknown"),
    ],
)
def test_network_of(ip, expected):
    assert network_of(ip) == expected


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        ("OpenAI/Python 1.0", "openai-sdk"),
        ("python-requests/2.31", "python-requests"),
        ("python-httpx/0.27", "httpx"),
        ("aiohttp/3.9", "aiohttp"),
        ("curl/8.4.0", "curl"),
        ("node-fetch/1.0", "node-fetch"),
        ("undici/6.0", "node-fetch"),
        ("Go-http-client/1.1", "go-http-client"),
        ("Mozilla/5.0 (Macintosh)", "browser"),
        ("custom-client/0.1", "other"),
        ("", "other"),
    ],
)
def test_ua_family(agent, expected):
    assert ua_family(agent) == expected
