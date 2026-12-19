import hashlib
import ipaddress
from dataclasses import dataclass

END_USER_IP_HEADER = "X-Meterkeep-End-User-IP"
END_USER_UA_HEADER = "X-Meterkeep-End-User-Agent"
COUNTRY_HEADER = "X-Meterkeep-Country"

_UA_RULES = (
    ("openai/", "openai-sdk"),
    ("python-requests/", "python-requests"),
    ("python-httpx/", "httpx"),
    ("aiohttp/", "aiohttp"),
    ("curl/", "curl"),
    ("node-fetch", "node-fetch"),
    ("undici", "node-fetch"),
    ("go-http-client/", "go-http-client"),
    ("mozilla/", "browser"),
)


@dataclass(frozen=True)
class Identity:
    ip: str
    network: str
    country: str
    user_agent: str
    ua_family: str
    header_order: str


def header_value(headers, name):
    if headers is None:
        return None
    value = headers.get(name)
    if value is not None:
        return value
    lowered = name.lower()
    for key in headers:
        if key.lower() == lowered:
            return headers[key]
    return None


def _parse_ip(value):
    try:
        address = ipaddress.ip_address(value.strip())
    except (ValueError, AttributeError):
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def is_trusted(peer_ip, trusted):
    address = _parse_ip(peer_ip) if isinstance(peer_ip, str) else None
    if address is None:
        return False
    for entry in trusted:
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue
        if address.version == network.version and address in network:
            return True
    return False


def network_of(ip):
    address = _parse_ip(ip) if isinstance(ip, str) else None
    if address is None:
        return "unknown"
    prefix = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network((address, prefix), strict=False))


def ua_family(user_agent):
    lowered = (user_agent or "").lower()
    for needle, family in _UA_RULES:
        if needle in lowered:
            return family
    return "other"


def identify(headers, peer_ip, trusted, ip_header=END_USER_IP_HEADER):
    if trusted:
        raw_ip = header_value(headers, ip_header)
        ip = peer_ip
        if raw_ip:
            candidate = raw_ip.split(",")[-1].strip()
            if _parse_ip(candidate) is not None:
                ip = str(_parse_ip(candidate))
        user_agent = header_value(headers, END_USER_UA_HEADER)
        if user_agent is None:
            user_agent = header_value(headers, "User-Agent") or ""
        raw_country = (header_value(headers, COUNTRY_HEADER) or "").strip()
        country = (
            raw_country.upper()
            if len(raw_country) == 2 and raw_country.isalpha()
            else "??"
        )
        header_order = ""
    else:
        ip = peer_ip
        user_agent = header_value(headers, "User-Agent") or ""
        country = "??"
        names = ",".join(key.lower() for key in headers)
        header_order = hashlib.sha256(names.encode("utf-8")).hexdigest()[:12]
    return Identity(
        ip=ip,
        network=network_of(ip),
        country=country,
        user_agent=user_agent,
        ua_family=ua_family(user_agent),
        header_order=header_order,
    )
