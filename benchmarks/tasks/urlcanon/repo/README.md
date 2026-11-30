# urlcanon

Percent-encoding for single URI components (path segments, query values).

```python
from urlcanon import decode_component, encode_component

assert encode_component("a b/c") == "a%20b%2Fc"
assert decode_component("a%20b%2Fc") == "a b/c"
```

## Guarantees

- `encode_component(s)` escapes every character except ASCII letters, digits and `_.-~`.
  Non-ASCII characters are encoded as UTF-8 before escaping.
- For any str `s` that can be encoded as UTF-8 (no lone surrogate code points),
  `decode_component(encode_component(s)) == s`.
- `decode_component` raises `ValueError` for malformed escapes such as `%`, `%1` or `%ZZ`,
  and for escapes that are not valid UTF-8 (for example `%FF`).

Strings containing lone surrogates are outside the supported domain.
