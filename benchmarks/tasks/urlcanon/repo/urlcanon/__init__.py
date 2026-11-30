"""Percent-encoding for single URI components."""

from __future__ import annotations

import re
import urllib.parse

_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def encode_component(s: str) -> str:
    """Percent-encode a URI component so that every reserved character is escaped."""
    if not isinstance(s, str):
        raise TypeError("component must be a str")
    return urllib.parse.quote(s, safe="")


def decode_component(encoded: str) -> str:
    """Decode a percent-encoded URI component.

    Raises ValueError on malformed percent sequences (e.g. '%', '%1', '%ZZ') and on
    escapes that do not decode as UTF-8.
    """
    if not isinstance(encoded, str):
        raise TypeError("encoded component must be a str")
    if _ESCAPE.search(encoded):
        raise ValueError("malformed percent-encoding sequence")
    return urllib.parse.unquote(encoded, errors="strict")
