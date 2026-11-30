# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Plain HTML, CSS and JavaScript with no build step (user's choice). The report viewer ships inside the
Python package and is served by `nightshift serve` (Python standard library HTTP server). The public site
is static files assembled by a Python script and can be hosted on any static host; no deploy target is
decided yet.

## Users

- **Campaign runners:** developers who run `nightshift run` against a Python library and then triage
  what came back: which findings survived, which were rejected and why, what it cost.
- **Library maintainers:** receive individual findings from campaign runners. They did not ask for the
  report, do not know Nightshift, and decide in minutes whether a finding deserves their attention.
  A single finding must stand on its own and be easy to send.
- **Evaluators (public site):** developers deciding whether to try Nightshift.

## Product Purpose

Nightshift searches for violations of documented behaviour in Python libraries, then tries to disprove
each suspected bug before reporting it. Success is a maintainer receiving a small, reproducible case
with the documentation it contradicts and a record of the checks that failed to explain it away,
rather than another noisy fuzzer report.

## Positioning

Contracts come from the documentation only, frozen before testing, so the model cannot copy an
implementation bug into its own oracle. Every candidate goes through an active refutation step that
is allowed to answer "rejected" or "unresolved". Rejected candidates and their reasons are reported,
not hidden.

## Operating Context

- `nightshift run <repo> --package <name>` writes `runs/<run_id>/report.json` (schema v1, defined in
  `src/nightshift/report.py`) plus repro scripts and investigation logs beside it.
- Finding statuses: `raw_anomaly`, `reproducible`, `ai_reviewed`, `human_validated`,
  `maintainer_confirmed`, `unresolved`, `rejected`. `ai_reviewed` is the best state the tool reaches
  on its own; human and maintainer states are set by people.
- Every finding card answers five questions: what documented behaviour seems broken (doc link and
  excerpt), the smallest repro obtained, which checks tried to disprove it and what happened, its status
  and remaining uncertainty, and what it cost including rejected candidates.
- Models are NVIDIA Nemotron via OpenRouter (free or paid profile); spend is capped per run.

## Capabilities and Constraints

- Viewer reads report.json files from a runs directory, read-only. It must never execute code from a
  report and must treat every string in a report as untrusted text.
- Works offline on localhost; the public site works as static files with bundled sample data.
- Reports can be large (repro code, logs, receipts); long text must stay readable without breaking layout.

## Evidence on Hand

- Two synthetic sample reports (`src/nightshift/web/samples/`, fictional libraries "fakelib" and
  "quillparse", marked `"synthetic": true`).
- A five-task benchmark with an answer key (`benchmarks/`), but **no benchmark results have been run yet**.
- No real campaign results, users, testimonials, maintainer confirmations or adoption numbers exist.
  None may be invented, and sample data must always be labelled as sample data.

## Product Principles

1. Evidence before verdict: show what was checked and what it found before showing a status.
2. Uncertainty is a first-class state, not a failure to hide.
3. Rejected candidates are part of the record.
4. A finding must survive being forwarded out of context.
5. Claim only what was measured, with its denominator.

## Accessibility & Inclusion

No product-specific requirement established; WCAG 2.2 AA is the working floor. Code and logs must be
readable at high zoom and in both light and dark system themes.
