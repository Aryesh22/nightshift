"""Read and write .env style environment files."""

from __future__ import annotations


def dump_env(mapping: dict[str, str]) -> str:
    """Serialize a mapping of environment variables to .env text, one KEY=value per line.

    Values that need it are wrapped in double quotes so parse_env() reads them back unchanged.
    """
    lines = []
    for k, v in sorted(mapping.items()):
        if any(c in v for c in ' \t\n"=') or v != v.strip():
            lines.append(f'{k}="{v}"')
        else:
            lines.append(f"{k}={v}")
    return "\n".join(lines)


def parse_env(text: str) -> dict[str, str]:
    """Parse .env text into a dictionary.

    Blank lines and lines starting with '#' are ignored. A value wrapped in double quotes
    has the surrounding quotes removed.
    """
    mapping = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v.startswith('"') and v.endswith('"'):
            v = v[1:-1]
        mapping[k] = v
    return mapping
