# iniparser

A small INI reader and writer.

```python
from iniparser import dumps_ini, loads_ini

data = {"server": {"host": "example.org", "motd": "  welcome  "}}
assert loads_ini(dumps_ini(data)) == data
```

## Guarantees

`dumps_ini` writes each section as a `[name]` header followed by `key = value` lines.
`loads_ini` reads that text back: for any `data` in the supported domain,
`loads_ini(dumps_ini(data)) == data`. Values are preserved exactly, including leading
and trailing spaces.

Supported domain:

- Section names and keys are non-empty strings with no leading or trailing whitespace and
  no line-boundary characters (anything `str.splitlines()` splits on).
- Section names do not contain `[` or `]`.
- Keys do not contain `=` and do not start with `;`, `#` or `[`.
- Values are any strings without line-boundary characters.

Lines starting with `;` or `#` are comments.
