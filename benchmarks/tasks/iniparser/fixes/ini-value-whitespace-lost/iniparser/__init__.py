"""A small INI reader and writer for section -> key -> value mappings."""

from __future__ import annotations


def dumps_ini(data: dict[str, dict[str, str]]) -> str:
    """Serialize a section-keyed dictionary into INI text (`key = value` lines)."""
    lines = []
    for section, mapping in sorted(data.items()):
        lines.append(f"[{section}]")
        for k, v in sorted(mapping.items()):
            lines.append(f"{k} = {v}")
        lines.append("")
    return "".join(line + "\n" for line in lines)


def loads_ini(text: str) -> dict[str, dict[str, str]]:
    """Parse INI text into a section-keyed dictionary.

    Lines starting with ';' or '#' are comments. Key/value lines before the first
    section header are ignored.
    """
    result: dict[str, dict[str, str]] = {}
    current_sec = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";") or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current_sec = line[1:-1].strip()
            result[current_sec] = {}
        elif "=" in line and current_sec:
            k, _, v = raw.partition("=")
            # dumps_ini writes exactly one space after '='; keep the value verbatim.
            result[current_sec][k.strip()] = v[1:] if v.startswith(" ") else v
    return result
