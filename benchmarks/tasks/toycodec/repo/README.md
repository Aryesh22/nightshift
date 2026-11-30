# toycodec

A tiny codec for flat string mappings, plus slug helpers.

## Codec

`encode(d)` writes a mapping as newline-separated `key=value` lines and `decode(text)`
reads them back.

Round-trip guarantee: for any dict `d` with str keys and str values, `decode(encode(d)) == d`.

Supported domain:

- Keys must not contain `=` or any line-boundary character (anything `str.splitlines()` splits on).
- Values may contain any characters except line-boundary characters, including spaces and `=`.

## Slugs

`slugify(s)` lower-cases `s` and joins its whitespace-separated words with single hyphens.

`slugify_fast(s)` is a faster drop-in replacement: for any str `s`, `slugify_fast(s) == slugify(s)`.
