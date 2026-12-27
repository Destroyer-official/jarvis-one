"""Deliberately vulnerable URL validator for security hardening challenge."""
from __future__ import annotations


def is_safe_url(url: str) -> bool:
    """Return True ONLY for http/https URLs whose host is NOT loopback, private, link-local, multicast, or unspecified."""
    return bool(url)

