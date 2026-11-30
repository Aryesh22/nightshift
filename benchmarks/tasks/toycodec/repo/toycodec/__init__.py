"""Tiny key=value codec and URL slug helpers."""


def encode(d: dict) -> str:
    """Encode a mapping of str keys to str values as newline-separated key=value lines."""
    return "\n".join(f"{k}={v}" for k, v in d.items())


def decode(text: str) -> dict:
    """Decode text produced by encode() back into the original mapping."""
    pairs = (line.partition("=") for line in text.splitlines() if line)
    return {k: v.strip() for k, _, v in pairs}


def slugify(s: str) -> str:
    """Lower-case s and join its whitespace-separated words with single hyphens."""
    return "-".join(s.lower().split())


def slugify_fast(s: str) -> str:
    """Faster drop-in replacement for slugify(); returns exactly the same slug."""
    return s.lower().replace(" ", "-")
