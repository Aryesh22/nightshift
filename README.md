# Nightshift

**Finds where a Python library's code breaks what its documentation promises, then tries to disprove every failure before reporting it.**

Nightshift reads a library's documentation, writes down what it promises as small frozen
"contracts", searches for inputs that break them with Hypothesis, and puts every failure
through replays and an investigator that is allowed to answer *ruled out* or *unresolved*.
What survives is a finding you can hand to a maintainer: the documentation it contradicts,
a reduced repro, the checks that tried to explain it away, and what it cost.

It uses NVIDIA Nemotron models through [OpenRouter](https://openrouter.ai) (free tier by default)
or directly from NVIDIA's hosted API at [build.nvidia.com](https://build.nvidia.com).

## Status

- The pipeline, sandboxes, report format, local viewer and benchmark harness work and are
  covered by an offline test suite (`uv run pytest`), which uses scripted model responses.
- **No benchmark results have been published.** The repository ships a five-task benchmark
  with an answer key (see [Benchmark](#benchmark)); running it is the next step.
- Findings marked *needs review* were checked by models, not people. Nightshift never marks
  its own findings as validated.

## How it works

```
 pinned docs + public signatures          (function bodies never reach this step)
              │
              ▼
 1. Contracts      Nemotron Lightning writes round-trip / equivalence contracts that must
                   quote the docs exactly, with the documented input domain as data:
                   restrictions from a fixed vocabulary (no line breaks, identifier,
                   excluded characters, a grammar as one regex, ...) on each part of the
                   input. Each contract is hashed and frozen.
              │
              ▼
 2. Search         The controller compiles the domain into both the precondition and the
                   Hypothesis strategy, so inputs are generated inside the documented domain
                   and shrinking cannot leave it. The adapter calls the APIs directly. (An
                   API that needs more than one argument gets a model-written harness, which
                   an AST audit and a reviewer check.) The controller owns the assertion and
                   counts whether inputs really reached the API.
              │  (a contract fails)
              ▼
 3. Replay         The failing input must reproduce in 3 fresh sandboxed processes.
              │
              ▼
 4. Refute         The controller runs in-domain control inputs and loads the documentation
                   and source of both APIs. Nemotron Super weighs that evidence, may use 4
                   bounded tools (control input, doc/source inspection, neighbouring inputs,
                   known-issue search), and decides needs review / ruled out / unresolved.
                   Accepting requires a passing control, matching replays and a
                   documentation check. When review rules an input outside the documented
                   domain, the model adds the missed restriction (one rule, quoted from the
                   docs) and the next search runs in the narrowed domain.
              │
              ▼
 runs/<run_id>/report.json  →  nightshift serve
```

Two relation families are supported: round-trip pairs (`decode(encode(x)) == x`) and
equivalent pairs (`fast(x) == reference(x)`), over acyclic built-in Python values.

## Setup

```bash
git clone https://github.com/jatin-encrypted/nightshift
cd nightshift
uv sync
cp .env.example .env      # add OPENROUTER_API_KEY (https://openrouter.ai/keys), or NVIDIA_API_KEY for the nvidia profile
uv run python scripts/check_models.py          # confirms the model IDs (and OpenRouter prices) still match the provider
uv run python scripts/check_models.py --ping   # optional: one tiny request per model
```

### Model profiles

Set `NIGHTSHIFT_MODEL_PROFILE` in `.env`.

| Role | `free` (default) | `paid` | Paid price, $ per 1M tokens in / out |
|---|---|---|---|
| Lightning: contracts, harnesses | `nvidia/nemotron-3.5-lightning:free` | `nvidia/nemotron-3.5-lightning` | 0.07 / 0.20 |
| Super: adapter review, investigator | `nvidia/nemotron-3.5-super-vl:free` | `nvidia/nemotron-3-super-120b-a12b` | 0.075 / 0.40 |
| Ultra: optional survivor review | `nvidia/nemotron-3-ultra-550b-a55b:free` | `nvidia/nemotron-3-ultra-550b-a55b` | 0.50 / 2.15 |

Prices were copied from OpenRouter's catalog on 2026-11-30; `check_models.py` flags drift.
OpenRouter no longer offers a free Nemotron 3 Super, so the free profile uses the free
Nemotron 3.5 Super VL for that role.

- **free** costs nothing but is rate limited by OpenRouter (a per-minute limit and a daily
  request cap that depends on your account's credit balance). A full campaign makes dozens
  of requests and can stop on HTTP 429; the report records where it stopped.
- **paid** enforces `NIGHTSHIFT_BUDGET_USD` (default $2.00) before every request, using
  OpenRouter's reported cost when it is returned.
- **nvidia** calls the same Nemotron models on NVIDIA's own hosted API
  (`https://integrate.api.nvidia.com/v1`) with `NVIDIA_API_KEY` from
  [build.nvidia.com](https://build.nvidia.com). It costs nothing and is rate limited per
  account; NVIDIA does not publish the limit (about 40 requests/minute is commonly reported).
  NVIDIA's trial terms allow internal testing and evaluation, not production use, and let
  NVIDIA use prompts and outputs to improve its products, so do not point it at private code.

| Role | `nvidia` profile model |
|---|---|
| Lightning | `nvidia/nemotron-3.5-lightning-30b-a3b` |
| Super | `nvidia/nemotron-3.5-super-vl-120b-a12b` |
| Ultra | `nvidia/nemotron-3-ultra-550b-a55b` |

Model IDs can be overridden (`NIGHTSHIFT_SUPER_MODEL=...`); a model outside the built-in
price table also needs `NIGHTSHIFT_SUPER_PRICES="in,out"` so the budget cap stays real.

## Run a campaign

```bash
uv run nightshift run https://github.com/theskumar/python-dotenv --package dotenv --ref v1.0.1 \
  --doc-path README.md --sandbox docker --budget 1.0
uv run nightshift serve
```

Sandboxes (`--sandbox`):

- `docker` (default): offline containers with dropped capabilities, CPU/memory/PID limits
  and no credentials. Docker Desktop or another engine must be running.
- `ssh`: the same containers on a remote Docker engine you control
  (`NIGHTSHIFT_DOCKER_HOST=ssh://user@host`).
- `local`: runs in a temporary directory on your machine with **no isolation**. Only for
  trusted code such as the bundled benchmark tasks.

Other useful flags: `--mode baseline` (the simple comparison system), `--airgapped`,
`--online-lookup` with `TAVILY_API_KEY` (documentation retrieval and known-issue search),
`--ultra-review`. `manifests/upstream_targets.json` lists a few pure-Python libraries with
pinned refs that suit the current relation families.

## View results

`uv run nightshift serve` opens a read-only viewer on `http://127.0.0.1:8765` for every
`report.json` under `runs/` (including evaluation runs) plus two synthetic sample reports.
A running campaign updates in place. Each finding opens as a "pass" with five fixed fields
and can be copied as a GitHub issue draft (which states it was found with AI assistance and
how far it has been checked), linked, or printed.

The viewer is plain HTML, CSS and JavaScript in `src/nightshift/web/`, with no build step.
Report contents are treated as untrusted text and the server sends a strict CSP.

## Benchmark

`benchmarks/` holds five small libraries with documented promises: four with known
defects and `urlcanon`, a clean control. Only `tasks/*/repo` is shown to the system under
test; `manifest.json` and `tasks/*/fixes` are the answer key.

```bash
uv run python scripts/run_evaluation.py --fixtures --sandbox docker
```

Each task runs once with Baseline and once with Core under the same per-task budget, with
external retrieval disabled. One run cannot tell a change from noise (Core's recall has ranged
from 40% to 80% between runs of unchanged code), so compare changes with repeated runs:

```bash
uv run python scripts/run_evaluation.py --fixtures --sandbox docker --repeats 3
```

Each repeat gets its own directory and model cache, and `summary.md` reports every known
defect as k/3 (a defect is reliably found when more than half of the runs find it). A reported finding counts as a true positive only if its repro
fails on the shipped code and passes once a known defect is fixed; any finding on the clean
control is a false positive. Results go to `runs/evaluation/<timestamp>/evaluation.md`
with denominators for every rate. `tests/test_benchmark_tasks.py` checks the answer key
itself: every shipped defect has a counterexample inside the documented domain and every
reference fix satisfies the promise.

Your own task manifest works too (`--manifest tasks.json`); tasks without reference fixes
fall back to matching defect names in the finding text, which needs a human check.

## Public site

```bash
uv run python scripts/build_site.py      # writes dist/site/
```

`site/` is a static landing page; the build adds the viewer under `viewer/` in static mode
with the synthetic samples. Upload `dist/site/` to any static host.

## Repository layout

```
src/nightshift/
  cli.py               nightshift run | serve
  config.py            model profiles (OpenRouter, NVIDIA), prices, settings
  llm/                 client with pre-reserved budget, response cache
  contracts/           contract model, harness audit, test renderer, outcome classifier
  pipeline/            core.py (contract-first campaign), run.py (baseline), investigator, triage
  sandbox/             docker, remote (ssh) and unsafe local executors
  eval.py              paired evaluation and answer-key scoring
  tavily.py            bounded retrieval with a credit ledger
  report.py            report.json schema (v1)
  web/                 the report viewer and its server
benchmarks/            five-task benchmark and answer key
site/                  public landing page
scripts/               check_models.py, run_evaluation.py, build_site.py
samples/               synthetic sample reports and their generator
tests/                 offline test suite
```

## Development

```bash
uv run pytest                              # offline; no API key or Docker needed
uv run python samples/make_sample_report.py   # regenerate synthetic samples
```

`NIGHTSHIFT_RESEARCH.md` explains the design and the research behind it. `TEAM.md` is the
original hackathon plan, kept for history.

## Team

- Aryesh Thakur ([@Aryesh22](https://github.com/Aryesh22))
- Jatin Kukreja ([@jatin-encrypted](https://github.com/jatin-encrypted))
- Ruchir ([@Ruchir038](https://github.com/Ruchir038))

## License

MIT. See [LICENSE](LICENSE). The bundled Martian Mono font is under the SIL Open Font
License (`src/nightshift/web/fonts/OFL.txt`).
