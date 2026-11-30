"""Regenerate the synthetic sample reports.

Usage: uv run python samples/make_sample_report.py

Every library, finding, cost and receipt here is invented ("fakelib", "quillparse",
example.org URLs) and each report carries "synthetic": true, so the viewer labels it.
Never put invented findings under a real library's name.

Writes:
  - samples/report.json: the schema reference used by tests and docs
  - src/nightshift/web/samples/*.json: reports bundled with `nightshift serve`
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from nightshift.contracts.model import sha256_text
from nightshift.report import (
    Check, ContractRef, EvidenceRef, Finding, KnownBehaviour, Library, Report, RouteStep, Stats,
)
from nightshift.tavily import RetrievalReceipt


def make_fakelib_report() -> Report:
    docs = "https://docs.example.org/fakelib/1.4.2/api.html"
    repo = "https://github.com/example/fakelib"

    roundtrip = ContractRef(
        contract_id="fakelib.codec.roundtrip",
        version=1,
        hash=sha256_text("fakelib.codec.roundtrip:v1"),
        family="roundtrip",
        claim="For any dict of str to str without '=' or newlines in keys, decode(encode(d)) == d.",
        status="explicit",
        evidence=[
            EvidenceRef(
                source=docs + "#fakelib.decode",
                excerpt="decode() is the exact inverse of encode().",
                retrieved="live 2026-10-23T02:14:00Z",
                content_hash=sha256_text("decode() is the exact inverse of encode()."),
            ),
        ],
    )

    equivalent = ContractRef(
        contract_id="fakelib.slug.equivalent",
        version=1,
        hash=sha256_text("fakelib.slug.equivalent:v1"),
        family="equivalent",
        claim="slugify_fast(s) returns the same result as slugify(s) for every str.",
        status="explicit",
        evidence=[
            EvidenceRef(
                source=docs + "#fakelib.slugify_fast",
                excerpt="A faster drop-in replacement for slugify().",
                retrieved="live 2026-10-23T02:15:00Z",
                content_hash=sha256_text("A faster drop-in replacement for slugify()."),
            ),
        ],
    )

    merge = ContractRef(
        contract_id="fakelib.merge.associative",
        version=2,
        hash=sha256_text("fakelib.merge.associative:v2"),
        family="composition",
        claim="merge(merge(a, b), c) == merge(a, merge(b, c)) for dicts of lists.",
        status="inferred",
        evidence=[
            EvidenceRef(
                source=docs + "#fakelib.merge",
                excerpt="Merging is order-independent for list values.",
                retrieved="cache 2026-10-23T02:15:00Z",
                content_hash=sha256_text("Merging is order-independent for list values."),
            ),
        ],
    )

    ranges = ContractRef(
        contract_id="fakelib.ranges.domain",
        version=1,
        hash=sha256_text("fakelib.ranges.domain:v1"),
        family="roundtrip",
        claim="parse_range(format_range(r)) == r for valid ranges.",
        status="explicit",
        evidence=[
            EvidenceRef(
                source=docs + "#fakelib.parse_range",
                excerpt="parse_range(r) expects a non-empty range string.",
                retrieved="live 2026-10-23T02:16:00Z",
                content_hash=sha256_text("parse_range(r) expects a non-empty range string."),
            ),
        ],
    )

    receipt_extract = RetrievalReceipt(
        url=docs + "#fakelib.decode",
        retrieved_at="2026-10-23T02:14:00Z",
        content_hash=sha256_text("Fakelib API Reference v1.4.2: decode(encode(d)) == d. decode() is the exact inverse of encode()."),
        excerpt="decode() is the exact inverse of encode().",
        request_id="tvly-req-extract-48201",
        status="live",
        endpoint="extract",
        text="Fakelib API Reference v1.4.2: decode(encode(d)) == d. decode() is the exact inverse of encode().",
        response_hash=sha256_text("raw_extract_response_48201"),
        credits=1.0,
        credit_status="reported",
        source_version="1.4.2",
        version_match=True,
    )

    receipt_search = RetrievalReceipt(
        url="https://github.com/example/fakelib/issues/88",
        retrieved_at="2026-10-23T02:15:30Z",
        content_hash=sha256_text("Issue #88: slugify with tab characters produces unexpected output."),
        excerpt="Issue #88: slugify with tab characters produces unexpected output.",
        request_id="tvly-req-search-91304",
        status="live",
        endpoint="search",
        text="Discussion on Issue #88 regarding slugify whitespace normalization with tabs vs spaces.",
        response_hash=sha256_text("raw_search_response_91304"),
        query="https://github.com/example/fakelib/ slugify whitespace tab",
        credits=1.0,
        credit_status="reported",
        source_version=None,
        version_match=False,
    )

    receipt_search_codec = RetrievalReceipt(
        url="https://github.com/example/fakelib/issues?q=strip+whitespace",
        retrieved_at="2026-10-23T02:14:45Z",
        content_hash=sha256_text("No issues matching 'strip whitespace' found in fakelib repository."),
        excerpt="No matching issues or PRs found.",
        request_id="tvly-req-search-91305",
        status="live",
        endpoint="search",
        text="No matching issues or PRs found.",
        response_hash=sha256_text("raw_search_response_91305"),
        query="https://github.com/example/fakelib/ fakelib.decode strip whitespace",
        credits=1.0,
        credit_status="reported",
        source_version=None,
        version_match=False,
    )

    receipt_extract_ranges = RetrievalReceipt(
        url=docs + "#fakelib.parse_range",
        retrieved_at="2026-10-23T02:16:00Z",
        content_hash=sha256_text("Fakelib API Reference: parse_range(r) expects a non-empty range string. Empty strings raise ValueError."),
        excerpt="parse_range(r) expects a non-empty range string.",
        request_id="tvly-req-extract-48202",
        status="live",
        endpoint="extract",
        text="Fakelib API Reference: parse_range(r) expects a non-empty range string. Empty strings raise ValueError.",
        response_hash=sha256_text("raw_extract_response_48202"),
        credits=1.0,
        credit_status="reported",
        source_version="1.4.2",
        version_match=True,
    )

    retrieval_receipts = [
        receipt_extract.to_dict(),
        receipt_search.to_dict(),
        receipt_search_codec.to_dict(),
        receipt_extract_ranges.to_dict(),
    ]

    sample_contracts = [
        {
            "contract_id": roundtrip.contract_id, "version": roundtrip.version, "hash": roundtrip.hash,
            "family": roundtrip.family, "claim": roundtrip.claim, "status": roundtrip.status,
            "evidence": [asdict(e) for e in roundtrip.evidence],
        },
        {
            "contract_id": equivalent.contract_id, "version": equivalent.version, "hash": equivalent.hash,
            "family": equivalent.family, "claim": equivalent.claim, "status": equivalent.status,
            "evidence": [asdict(e) for e in equivalent.evidence],
        },
        {
            "contract_id": merge.contract_id, "version": merge.version, "hash": merge.hash,
            "family": merge.family, "claim": merge.claim, "status": merge.status,
            "evidence": [asdict(e) for e in merge.evidence],
        },
        {
            "contract_id": ranges.contract_id, "version": ranges.version, "hash": ranges.hash,
            "family": ranges.family, "claim": ranges.claim, "status": ranges.status,
            "evidence": [asdict(e) for e in ranges.evidence],
        },
    ]

    findings = [
        Finding(
            id="f1",
            title="decode(encode(d)) drops trailing whitespace in values",
            status="human_validated",
            contract=roundtrip,
            repro="from fakelib import decode, encode\nd = {'a': ' '}\nprint(decode(encode(d)))  # {'a': ''}",
            actual="{'a': ''}",
            expected="{'a': ' '}",
            traceback="AssertionError: contract fakelib.codec.roundtrip violated: backward(forward(x)) != x",
            control="{'a': 'b'} round-trips correctly",
            replays_passed=3,
            replays_attempted=3,
            checks=[
                Check("Does a documented normal input work in this environment?", "run_control_input",
                      json.dumps({"execution": {"exit_code": 0, "output": "", "status": "pass"}, "kind": "passed", "reach_rate": 1.0}), "supports"),
                Check("Does the pinned documentation support claimed semantics?", "inspect_doc_and_source",
                      json.dumps({"docstring": "Values may be any str; ' ' is allowed.", "path": "fakelib/codec.py"}), "supports"),
                Check("Is the discrepancy localized around the reduced boundary?", "check_boundary_neighborhood",
                      json.dumps({"inputs": ["{'a': 'b'}", "{'a': ''}"], "outcome": {"kind": "passed"}}), "supports"),
                Check("Has this whitespace-dropping issue already been reported upstream?", "search_known_issues_tavily",
                      json.dumps({"outcome": "no_match_found", "query": "fakelib decode strip whitespace"}), "neutral"),
            ],
            known_behaviour=KnownBehaviour(outcome="no_match_found", links=[], note="Searched issues for whitespace stripping."),
            uncertainty="Maintainers may consider stripping intentional; docs do not say so.",
            root_cause="decode() calls .strip() on each value (codec.py:44) but encode() never escapes whitespace.",
            patch_diff="--- a/fakelib/codec.py\n+++ b/fakelib/codec.py\n@@ -44 +44 @@\n-    return {k: v.strip() for k, _, v in pairs}\n+    return {k: v for k, _, v in pairs}\n",
            patch_validation="Discovery test, 212 project tests, 500 fresh hidden inputs: all pass.",
            cost_usd=0.061,
            route_trace=[
                RouteStep("contract", "lightning", 0, 0.0011),
                RouteStep("strategy", "lightning", 0, 0.0014),
                RouteStep("investigate", "super", 1024, 0.0118, escalation_reason="candidate survived replay"),
                RouteStep("review", "ultra", 2048, 0.0467, escalation_reason="validated survivor; root-cause review"),
            ],
        ),
        Finding(
            id="f2",
            title="slugify_fast disagrees with slugify on repeated spaces",
            status="ai_reviewed",
            contract=equivalent,
            repro="from fakelib import slugify, slugify_fast\nprint(slugify('a  b'), slugify_fast('a  b'))",
            actual="'a--b'",
            expected="'a-b'",
            control="'a b' agrees: 'a-b'",
            replays_passed=3,
            replays_attempted=3,
            checks=[
                Check("Does slugify_fast agree with slugify on single spaces?", "run_control_input", json.dumps({"kind": "passed"}), "supports"),
                Check("Is slugify_fast documented as equivalent?", "inspect_doc_and_source", json.dumps({"doc": "drop-in replacement"}), "supports"),
                Check("Is the discrepancy specific to adjacent spaces?", "check_boundary_neighborhood", json.dumps({"inputs": ["'a b'"]}), "supports"),
                Check("Are there existing issues about space handling?", "search_known_issues_tavily", json.dumps({"outcome": "related_issue"}), "supports"),
            ],
            known_behaviour=KnownBehaviour("related_issue", ["https://github.com/example/fakelib/issues/88"], "Issue #88 mentions tabs, not repeated spaces."),
            uncertainty="Awaiting human review.",
            cost_usd=0.014,
            route_trace=[RouteStep("strategy", "lightning", 0, 0.0012), RouteStep("investigate", "super", 512, 0.0128)],
        ),
        Finding(
            id="f3",
            title="merge() not associative for nested lists",
            status="unresolved",
            contract=merge,
            repro="from fakelib import merge\na, b, c = {'k': [1]}, {'k': [2]}, {'k': [3]}\nprint(merge(merge(a, b), c), merge(a, merge(b, c)))",
            actual="{'k': [1, 2, 3]}",
            expected="{'k': [1, [2, 3]]}",
            replays_passed=3,
            replays_attempted=3,
            checks=[
                Check("Does merge work for basic non-nested dicts?", "run_control_input", json.dumps({"kind": "passed"}), "supports"),
                Check("Do the docs promise associativity for nested lists?", "inspect_doc_and_source", json.dumps({"doc": "order-independent"}), "neutral"),
                Check("Does associativity hold for flat list elements?", "check_boundary_neighborhood", json.dumps({"kind": "passed"}), "neutral"),
                Check("Has nested list associativity been clarified upstream?", "search_known_issues_tavily", json.dumps({"outcome": "lookup_unavailable"}), "neutral"),
            ],
            uncertainty="The contract was inferred; the docs are ambiguous about grouping.",
            cost_usd=0.009,
            route_trace=[RouteStep("investigate", "super", 1024, 0.009)],
        ),
        Finding(
            id="f4",
            title="parse_range('') raises IndexError",
            status="rejected",
            contract=ranges,
            repro="from fakelib import parse_range\nparse_range('')",
            actual="IndexError",
            expected="ValueError",
            rejection_reason="Input outside the contract: docs say the argument must be a non-empty range string.",
            checks=[
                Check("Does a documented normal input format work?", "run_control_input", json.dumps({"kind": "passed"}), "supports"),
                Check("Does documentation declare empty string as valid?", "inspect_doc_and_source", json.dumps({"doc": "must be non-empty"}), "refutes"),
                Check("Does failure persist for non-empty boundary inputs?", "check_boundary_neighborhood", json.dumps({"kind": "passed"}), "neutral"),
                Check("Are there existing issues discussing empty range string?", "search_known_issues_tavily", json.dumps({"outcome": "related_issue"}), "refutes"),
            ],
            cost_usd=0.003,
            route_trace=[RouteStep("investigate", "super", 256, 0.003)],
        ),
    ]

    return Report(
        run_id="sample-fakelib-core",
        library=Library(name="fakelib", version="1.4.2", repo=repo),
        stats=Stats(
            contracts=12,
            campaigns=31,
            infra_failures=4,
            cost_usd=0.87,
            tavily_credits=23,
            human_review_minutes=18,
        ),
        cost_by_model={"lightning": 0.21, "super": 0.44, "ultra": 0.22},
        findings=findings,
        mode="core",
        retrieval_receipts=retrieval_receipts,
        contracts=sample_contracts,
        _extra={
            "synthetic": True,
            "stopped_reason": None,
            "airgapped": False,
            "tavily_ledger": {
                "limit": 1000.0,
                "used": 23.0,
                "blocked": False,
                "reported": 23.0,
                "estimated": 0.0,
                "pending": 0.0,
            },
        },
        _include_fields={"mode", "retrieval_receipts", "contracts"},
    )



def make_stopped_report() -> Report:
    """A fictional run that hit its budget mid-investigation: nothing validated, one open lead."""
    docs = "https://docs.example.org/quillparse/0.9.0/reference.html"
    repo = "https://github.com/example/quillparse"
    contract = ContractRef(
        contract_id="quillparse.tokens.roundtrip",
        version=1,
        hash=sha256_text("quillparse.tokens.roundtrip:v1"),
        family="roundtrip",
        claim="For any list of tokens produced by tokenize(), render(tokens) reproduces the input text.",
        status="explicit",
        evidence=[EvidenceRef(
            source=docs + "#quillparse.render",
            excerpt="render() is the inverse of tokenize(): render(tokenize(text)) == text.",
            retrieved="pinned repository",
            content_hash=sha256_text("render() is the inverse of tokenize(): render(tokenize(text)) == text."),
        )],
    )
    finding = Finding(
        id="f1",
        title="render(tokenize(text)) loses a trailing backslash",
        status="unresolved",
        contract=contract,
        repro=("from quillparse import render, tokenize\n"
               "text = 'path\\\\'\n"
               "assert render(tokenize(text)) == text\n"),
        actual="'path'",
        expected="'path\\\\'",
        replays_passed=3,
        replays_attempted=3,
        checks=[
            Check("Does the same frozen violation replay in three fresh processes?", "fresh_process_replay",
                  json.dumps([{"matched": True}, {"matched": True}, {"matched": True}]), "supports"),
            Check("Does a documented normal input work in this environment?", "run_control_input",
                  json.dumps({"input": "'plain text'", "kind": "passed"}), "supports"),
        ],
        uncertainty="budget: call needs up to $0.0031 but only $0.0004 of $0.25 remains",
        cost_usd=0.21,
        route_trace=[RouteStep("contract", "lightning", 0, 0.02), RouteStep("strategy", "lightning", 0, 0.03),
                     RouteStep("adapter_review", "super", 512, 0.06), RouteStep("investigate", "super", 512, 0.10)],
    )
    return Report(
        run_id="sample-quillparse-budget-stop",
        library=Library(name="quillparse", version="0.9.0", repo=repo),
        stats=Stats(contracts=1, campaigns=4, infra_failures=1, cost_usd=0.2496, tavily_credits=0),
        cost_by_model={"lightning": 0.05, "super": 0.1996},
        findings=[finding],
        mode="core",
        contracts=[{"contract_id": contract.contract_id, "package": "quillparse", "package_revision": "0.9.0",
                    "family": "roundtrip", "apis": ["quillparse.tokenize", "quillparse.render"],
                    "claim": contract.claim, "status": "explicit", "version": 1, "hash": contract.hash}],
        _extra={"synthetic": True,
                "stopped_reason": "budget: call needs up to $0.0031 but only $0.0004 of $0.25 remains",
                "airgapped": True},
        _include_fields={"mode", "contracts"},
    )


def sample_reports() -> list[Report]:
    return [make_fakelib_report(), make_stopped_report()]


if __name__ == "__main__":
    samples_dir = Path(__file__).resolve().parent
    bundled = samples_dir.parent / "src" / "nightshift" / "web" / "samples"
    bundled.mkdir(parents=True, exist_ok=True)
    for old in bundled.glob("*.json"):
        old.unlink()

    # samples/report.json stays the schema reference used by tests and docs.
    showcase = make_fakelib_report()
    (samples_dir / "report.json").write_text(json.dumps(showcase.to_dict(), indent=2) + "\n")
    print(f"wrote {samples_dir / 'report.json'}")

    # The viewer ships these so `nightshift serve` has something to show before the first run,
    # and the static build (public site) reads samples/index.json instead of the live API.
    from nightshift.web.server import summarize

    rows = []
    for report in sample_reports():
        path = bundled / f"{report.run_id}.json"
        payload = report.to_dict()
        path.write_text(json.dumps(payload, indent=2) + "\n")
        rows.append({**summarize(payload, run_id=f"sample/{report.run_id}", mtime=0, source="sample"),
                     "file": path.name})
        print(f"wrote {path}")
    (bundled / "index.json").write_text(json.dumps({"runs": rows, "live": False}, indent=2) + "\n")
    print(f"wrote {bundled / 'index.json'}")
