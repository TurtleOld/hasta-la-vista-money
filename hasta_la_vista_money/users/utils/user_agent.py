"""Helpers for parsing User-Agent headers and normalizing IP subnets."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from hasta_la_vista_money.constants import (
    USER_SESSION_IPV4_SUBNET_PREFIX,
    USER_SESSION_IPV6_SUBNET_PREFIX,
    USER_SESSION_MAX_UA_LENGTH,
)


@dataclass(frozen=True)
class ParsedUserAgent:
    """Normalized browser, OS, and human-readable device label."""

    browser: str
    os: str
    device_label: str


_BROWSER_MARKERS: tuple[tuple[str, str], ...] = (
    ('edg/', 'Edge'),
    ('edge/', 'Edge'),
    ('opr/', 'Opera'),
    ('opera', 'Opera'),
    ('yabrowser/', 'Yandex Browser'),
    ('samsungbrowser/', 'Samsung Internet'),
    ('chrome/', 'Chrome'),
    ('crios/', 'Chrome'),
    ('firefox/', 'Firefox'),
    ('fxios/', 'Firefox'),
    ('safari/', 'Safari'),
)

_OS_MARKERS: tuple[tuple[str, str], ...] = (
    ('iphone', 'iOS'),
    ('ipad', 'iPadOS'),
    ('ipod', 'iOS'),
    ('android', 'Android'),
    ('cros', 'ChromeOS'),
    ('windows', 'Windows'),
    ('mac os x', 'macOS'),
    ('macintosh', 'macOS'),
    ('linux', 'Linux'),
)

_IPV4_VERSION = 4


def parse_user_agent(raw_user_agent: str | None) -> ParsedUserAgent:
    """Parse a raw User-Agent string without external services."""
    ua = (raw_user_agent or '').strip()[:USER_SESSION_MAX_UA_LENGTH]
    lowered = ua.lower()

    browser = ''
    for marker, label in _BROWSER_MARKERS:
        if marker in lowered:
            browser = label
            break

    os_name = ''
    for marker, label in _OS_MARKERS:
        if marker in lowered:
            os_name = label
            break

    if not browser and not os_name:
        device_label = ''
    elif not os_name:
        device_label = browser
    elif not browser:
        device_label = os_name
    else:
        device_label = f'{browser} · {os_name}'

    return ParsedUserAgent(
        browser=browser,
        os=os_name,
        device_label=device_label,
    )


def normalize_client_ip(raw_ip: str | None) -> tuple[str | None, str]:
    """Validate an IP string and return ``(ip_address, ip_subnet)``.

    Invalid values return ``(None, '')`` so PostgreSQL ``inet`` never fails.
    """
    if not raw_ip:
        return None, ''
    try:
        parsed = ipaddress.ip_address(raw_ip.strip())
    except ValueError:
        return None, ''
    prefix = (
        USER_SESSION_IPV4_SUBNET_PREFIX
        if parsed.version == _IPV4_VERSION
        else USER_SESSION_IPV6_SUBNET_PREFIX
    )
    subnet = str(ipaddress.ip_network(f'{parsed}/{prefix}', strict=False))
    return str(parsed), subnet


def normalize_ip_subnet(ip_address: str | None) -> str:
    """Normalize IPv4 to /24 and IPv6 to /48 subnet CIDR notation."""
    _validated_ip, subnet = normalize_client_ip(ip_address)
    return subnet
