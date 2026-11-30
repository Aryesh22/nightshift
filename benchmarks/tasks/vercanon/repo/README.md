# vercanon

Canonical spellings for version strings.

- `canonical_version(v)` is the reference normalizer.
- `normalize_version(v)` is a faster drop-in alternative.

## Guarantees

For every supported version string `v`, `normalize_version(v) == canonical_version(v)`.

A version string is supported when, after stripping surrounding whitespace, it is:

1. an optional `v` or `V` prefix,
2. a release made of one or more dot-separated non-negative integers (`1`, `1.2`, `1.2.0`),
3. optionally followed by a pre-release: an optional separator (`-`, `.` or `_`), a tag
   (`a`, `b`, `c`, `rc`, `alpha`, `beta` or `preview`, any case), an optional separator
   (`.` or `-`) and an optional number.

Examples: `1.0`, `v2.3.4`, `1.2.0rc1`, `1.2.0-rc.1`, `1.0.alpha2`, `3.1b`.

Canonical form: the release followed by a short tag (`a`, `b` or `rc`; `alpha`→`a`,
`beta`→`b`, `c` and `preview`→`rc`) and its number (`0` when omitted), with no separators.
For example `1.2.0-RC.1` becomes `1.2.0rc1` and `v1.0` becomes `1.0`.

Not supported: post-releases (`.post1`), dev releases (`.dev1`), epochs (`1!2.0`) and local
version labels (`+build.5`). Behaviour for those strings is unspecified.
