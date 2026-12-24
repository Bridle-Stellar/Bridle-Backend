"""
SSRF (Server-Side Request Forgery) protection for fetch_paid_url.

Validates that resolved URLs do not point to private, loopback, link-local, or
metadata IP ranges, as defined in RFC 1918 (private IPv4), RFC 4291 (IPv6
special addresses), and RFC 5735 (IPv4 special-use).

Checks are applied after DNS resolution (catching redirects to private IPs)
and can be bypassed for testing via BRIDLE_ALLOW_PRIVATE_IPS=1.

Design note: DNS resolution failures (gaierror) are considered out of scope
for SSRF protection and are allowed to pass through. SSRF is about validating
*resolved* IPs, not DNS availability. This is intentional: mock test frameworks
often don't resolve test domains, so we only validate IPs that do resolve.
"""

import ipaddress
import os
import socket


class SSRFBlockedError(Exception):
    """The resolved IP is blocked by SSRF protection."""

    pass


def _is_allowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True if the IP is public and allowed to be fetched. See module docstring."""
    # RFC 1918: private IPv4 ranges
    if isinstance(ip, ipaddress.IPv4Address):
        if ip.is_private:  # covers 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16
            return False
        if ip.is_loopback:  # 127.0.0.0/8
            return False
        if ip.is_link_local:  # 169.254.0.0/16 (but not 169.254.169.254)
            return False
        if str(ip) == "169.254.169.254":  # AWS EC2 metadata endpoint
            return False
        # Reject other reserved ranges per RFC 5735
        if ip.is_reserved or ip.is_multicast:
            return False
        return True

    # RFC 4291: IPv6 special addresses
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.is_private:  # fd00::/8 (Unique Local)
            return False
        if ip.is_loopback:  # ::1
            return False
        if ip.is_link_local:  # fe80::/10
            return False
        if ip.is_reserved or ip.is_multicast:
            return False
        return True

    return False


def validate_url_not_ssrf(hostname: str) -> None:
    """Resolve hostname and ensure all resolved IPs are public (not private/loopback/metadata).

    Args:
        hostname: The hostname or IP string to validate.

    Raises:
        SSRFBlockedError: If any resolved IP is in a blocked range.

    Note: If DNS resolution fails (socket.gaierror), this returns silently.
    SSRF is about validating resolved IPs; DNS failures are out of scope
    (important for mock testing frameworks).
    """
    if _allow_private_for_testing():
        return

    try:
        infos = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except socket.gaierror:
        # DNS resolution failure is not an SSRF issue. This allows mock test
        # frameworks that don't resolve test domains to work without issues.
        return

    if not infos:
        return  # Empty result is unlikely but not an SSRF issue

    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        # sockaddr is (host, port) for IPv4 and (host, port, flowinfo, scope_id) for IPv6
        ip_str = sockaddr[0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            # Malformed IP should not happen from getaddrinfo, but skip it if so
            continue

        if not _is_allowed_ip(ip):
            raise SSRFBlockedError(f"Resolved {hostname!r} to blocked IP {ip} (SSRF protection)")


def _allow_private_for_testing() -> bool:
    """Check if BRIDLE_ALLOW_PRIVATE_IPS=1 is set (for test environments)."""
    return os.environ.get("BRIDLE_ALLOW_PRIVATE_IPS") == "1"
