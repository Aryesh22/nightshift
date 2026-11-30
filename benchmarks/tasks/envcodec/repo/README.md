# envcodec

Read and write `.env` files.

```python
from envcodec import dump_env, parse_env

text = dump_env({"NAME": "value with spaces"})
assert parse_env(text) == {"NAME": "value with spaces"}
```

## Guarantees

For any mapping `m` in the supported domain, `parse_env(dump_env(m)) == m`.

Supported domain:

- Keys are non-empty Python identifiers (`key.isidentifier()` is true).
- Values are strings without line-boundary characters (anything `str.splitlines()` splits on).
  Any other character is allowed, including leading or trailing whitespace, quotes, `=` and `#`.

`parse_env` ignores blank lines and comment lines that start with `#`; comments are not data.
