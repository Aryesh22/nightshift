"""Offline Core v1.1 contract, investigator, credit-ledger and integration regressions."""

import asyncio
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import respx

from nightshift.config import Settings
from nightshift.contracts import Contract, Evidence, Harness
from nightshift.contracts.model import sha256_text
from nightshift.contracts.runner import run_contract
from nightshift.llm import Budget, BudgetExceeded, NemotronClient, ResponseCache
from nightshift.llm.client import LLMResult
from nightshift.pipeline.contracts_stage import (
    ADAPTER_REVIEW_SYSTEM, CONTRACT_SYSTEM, DOMAIN_RULE_SYSTEM, DOMAIN_SYSTEM, HARNESS_SYSTEM, ApprovedHarness,
    build_documentation, literal_value, parse_contracts, retrieve_documentation,
)
from nightshift.pipeline.investigator import (
    CAP_REACHED, INVESTIGATE_PREAMBLE, MAX_TOOL_CALLS, RefutationTools, investigate_candidate,
)
from nightshift.pipeline.read import source_revision
from nightshift.pipeline.run import RunConfig, run_nightshift
from nightshift.report import Report
from nightshift.sandbox.local import UnsafeLocalSandbox
from nightshift.tavily import AirgapViolation, CreditLedger, CreditLimitExceeded, TavilyClient, content_hash

PROMISE = "For supported strings, decode(encode(x)) returns x without losing characters."
BODY_SENTINEL = "IMPLEMENTATION_BODY_MUST_NEVER_REACH_ORACLE"
LIBRARY = f'''"""Module documentation: stateless string transformations."""
def encode(x: str) -> str:
    """Encode a supported string; decode(encode(x)) returns x."""
    marker = {BODY_SENTINEL!r}
    return x.replace(chr(92), '')

def decode(x: str) -> str:
    """Decode a string produced by encode."""
    return x
'''
ADAPTER = "import reviewlib\ndef forward(x):\n    return reviewlib.encode(x)\ndef backward(x):\n    return reviewlib.decode(x)\n"
STRATEGY = "def inputs():\n    return st.sampled_from(['ok', chr(92)])\n"


@pytest.fixture
def core_repo(tmp_path):
    repo = tmp_path / "source"
    (repo / "reviewlib").mkdir(parents=True)
    (repo / "reviewlib/__init__.py").write_text(LIBRARY)
    (repo / "README.md").write_text("# reviewlib\n" + PROMISE + "\n")
    for command in (["git", "init", "-q", "-b", "main"], ["git", "add", "."],
                    ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "fixture"]):
        subprocess.run(command, cwd=repo, check=True)
    return repo


def contract_payload(source="README.md"):
    return {"contracts": [{"contract_id": "reviewlib.roundtrip", "family": "roundtrip",
        "apis": ["reviewlib.encode", "reviewlib.decode"], "claim": PROMISE,
        "evidence": [{"source": source, "excerpt": PROMISE}], "precondition": "isinstance(x, str)",
        "example_input": repr("ok"),
        "equivalence": "type_and_value", "status": "explicit"}]}


class ScriptedCore:
    def __init__(self, *, decision="accept", broken_first=False, always_broken=False, no_tools=False,
                 ultra_unavailable=False, decorated_keys=False, review_rejects=False, at_cap=None,
                 outside_domain=False, domain_null_first=False, varied_strategies=False, control=repr("ok"),
                 domain=None):
        self.calls, self.contexts = [], []
        self.domain = domain  # propose a structured domain instead of a precondition
        self.control = control  # the harness's control and the contract's example input
        self.decision, self.broken_first, self.always_broken = decision, broken_first, always_broken
        self.no_tools, self.ultra_unavailable = no_tools, ultra_unavailable
        self.decorated_keys, self.review_rejects = decorated_keys, review_rejects
        self.at_cap = at_cap  # None, "heeds" or "ignores": keep requesting tools past the call cap
        self.strategy_calls = 0
        self.outside_domain = outside_domain  # reject the candidate as outside the documented domain
        self.domain_null_first, self.domain_calls = domain_null_first, 0
        self.varied_strategies = varied_strategies  # later harnesses fail on another backslash input

    def __call__(self, request):
        body = json.loads(request.content)
        self.calls.append(body)
        self.contexts.append(body["messages"])
        system = body["messages"][0]["content"]
        if system == CONTRACT_SYSTEM:
            context = json.loads(body["messages"][1]["content"].split("\nPropose", 1)[0])
            remote = [d["source"] for d in context["documents"] if d["source"].startswith("https://")]
            payload = contract_payload(remote[0] if remote else "README.md")
            payload["contracts"][0]["example_input"] = self.control
            if self.domain is not None:
                del payload["contracts"][0]["precondition"]
                payload["contracts"][0]["domain"] = self.domain
        elif system == DOMAIN_RULE_SYSTEM:
            self.domain_calls += 1
            payload = {"part": "x", "rule": {"excludes": "\\"}, "evidence": [{"source": "README.md", "excerpt": PROMISE}]}
        elif system == DOMAIN_SYSTEM:
            self.domain_calls += 1
            payload = ({"rule": None} if self.domain_null_first and self.domain_calls == 1 else
                       {"rule": "'\\\\' not in x", "evidence": [{"source": "README.md", "excerpt": PROMISE}]})
        elif system == HARNESS_SYSTEM:
            self.strategy_calls += 1
            bad = self.always_broken or self.broken_first and self.strategy_calls == 1
            strategy = (STRATEGY.replace("chr(92)", "'a' + chr(92)")
                        if self.varied_strategies and self.strategy_calls > 1 else STRATEGY)
            payload = {"adapter_source": ADAPTER.replace("reviewlib.encode(x)", "missing_helper(x)") if bad else ADAPTER,
                       "strategy_source": strategy, "control_input": self.control}
        elif system == ADAPTER_REVIEW_SYSTEM:
            payload = ({"approved": False, "reason": "The strategy generates values outside the contract domain."}
                       if self.review_rejects else
                       {"approved": True, "reason": "Direct declared calls preserve their inputs/results; immutable claim."})
        elif system.startswith(INVESTIGATE_PREAMBLE):
            initial = json.loads(body["messages"][1]["content"])
            turns = sum(m["role"] == "assistant" for m in body["messages"])
            actions = [
                {"tool": "run_control_input", "arguments": {"adapter_id": initial["adapter_id"], "input_literal": repr("ok")},
                 "question": "Does a documented normal input work in this environment?"},
                {"tool": "inspect_doc_and_source", "arguments": {"symbol": "reviewlib.encode"},
                 "question": "Does the pinned documentation support the claimed semantics?"},
                {"tool": "check_boundary_neighborhood", "arguments": {"candidate_id": initial["candidate_id"], "profile": "length"},
                 "question": "Is the discrepancy localized around the reduced boundary?"},
                {"tool": "search_known_issues_tavily", "arguments": {"candidate_id": initial["candidate_id"], "terms": "backslash information loss"},
                 "question": "Is the behavior documented in an existing issue or release note?"},
            ]
            reminded = any(m["role"] == "user" and CAP_REACHED in m["content"] for m in body["messages"][2:])
            if self.at_cap and not (self.at_cap == "heeds" and reminded):
                payload = actions[turns % 3]  # cycles; never the disabled search tool
            elif turns < len(actions) and not self.no_tools:
                payload = actions[turns]
            else:
                payload = {"verdict": self.decision, "reason": "Decision cites the recorded control, pinned docs and replays.",
                           "check_ids": [0] if self.no_tools else [0, 1, 2, 3, 4]}
                if self.outside_domain:
                    payload["outside_domain"] = True
            if self.decorated_keys:  # as Nemotron Super VL wrote them on NVIDIA's API
                payload = {f":{key}": value for key, value in payload.items()}
        else:
            if self.ultra_unavailable:
                raise httpx.ConnectError("offline optional Ultra", request=request)
            payload = {"root_cause": "encode drops backslashes", "patch_diff": ""}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}, "finish_reason": "stop"}],
                                       "usage": {"prompt_tokens": 10, "completion_tokens": 10}})


def model_client(tmp_path):
    return NemotronClient(Settings("offline", 1, tmp_path / "cache", tmp_path / "runs"),
                           cache=ResponseCache(":memory:"), max_retries=0)


def core_config(repo, tmp_path, **options):
    return RunConfig(f"file://{repo}", "reviewlib", mode="core", runs_dir=tmp_path / "runs",
                      setup_cmds=(), variants_per_target=1, max_examples=5, python=sys.executable, **options)


async def test_docs_only_digest_never_contains_function_bodies(core_repo):
    revision = await source_revision(core_repo)
    bundle, index = build_documentation(core_repo, "reviewlib", revision)
    digest = bundle.digest()
    assert PROMISE in digest and "def encode" in digest
    assert "Module documentation: stateless string transformations." in digest
    assert BODY_SENTINEL not in digest and "x.replace" not in digest
    assert BODY_SENTINEL in index.lookup("reviewlib.encode")[1]
    assert bundle.pair_hints[0]["family_hint"] == "roundtrip"
    assert all(d.revision == revision for d in bundle.documents.values())


async def test_signature_defaults_and_decorators_cannot_leak_implementation(core_repo):
    path = core_repo / "reviewlib/__init__.py"
    path.write_text(path.read_text() + '\n@decorator("DECORATOR_SECRET")\ndef special(x=(lambda: "DEFAULT_BODY_SECRET")()):\n    return "BODY_SECRET"\n')
    bundle, _ = build_documentation(core_repo, "reviewlib", "pinned-fixture")
    digest = bundle.digest()
    assert "DECORATOR_SECRET" not in digest and "DEFAULT_BODY_SECRET" not in digest
    assert 'return "BODY_SECRET"' not in digest
    assert "default expression omitted" in digest


def test_docs_and_source_index_do_not_follow_symlinks_outside_the_checkout(core_repo, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text('def hidden():\n    """PRIVATE_OUTSIDE_DOCSTRING"""\n    return "PRIVATE_OUTSIDE_BODY"\n')
    (core_repo / "reviewlib/escape.py").symlink_to(outside)
    bundle, index = build_documentation(core_repo, "reviewlib", "pinned")
    assert "PRIVATE_OUTSIDE" not in bundle.digest()
    assert not any("escape" in name for name in index.functions)


@pytest.mark.parametrize("mutation", ["quote", "revision", "family", "api", "precondition"])
async def test_contract_records_are_runtime_validated(core_repo, mutation):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    payload = contract_payload()
    record = payload["contracts"][0]
    if mutation == "quote":
        record["evidence"][0]["excerpt"] = "a hallucinated promise"
    elif mutation == "revision":
        record["package_revision"] = "wrong-version"
    elif mutation == "family":
        record["family"] = "arbitrary Python"
    elif mutation == "api":
        record["apis"][0] = "os.system"
    else:
        record["precondition"] = "__import__('os').system('bad')"
    with pytest.raises(ValueError):
        parse_contracts(payload, bundle, "reviewlib", 2)


@respx.mock
@pytest.mark.parametrize("decision", ["accept", "reject", "unresolved"])
async def test_core_end_to_end_real_contract_tools_and_v1(core_repo, tmp_path, monkeypatch, decision):
    script = ScriptedCore(decision=decision)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    monkeypatch.setattr("nightshift.pipeline.router.Router.start", lambda *a: (_ for _ in ()).throw(AssertionError("Core consulted bandit")))
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path, airgapped=True), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    parsed = Report.from_dict(json.loads(json.dumps(payload)))
    assert payload["mode"] == "core" and parsed.library.version == await source_revision(core_repo)
    [finding] = parsed.findings
    assert finding.status == {"accept": "ai_reviewed", "reject": "rejected", "unresolved": "unresolved"}[decision]
    assert finding.replays_passed == finding.replays_attempted == 3
    assert finding.control == repr("ok")
    assert {c.tool for c in finding.checks} >= {"run_control_input", "inspect_doc_and_source", "check_boundary_neighborhood", "search_known_issues_tavily"}
    assert finding.known_behaviour.outcome == "lookup_unavailable"
    assert parsed.cost_per_validated_finding is None
    assert payload["stats"]["body_entries"] > 0 and payload["stats"]["assertions_reached"] > 0
    assert all(c["contract_hash"] == payload["contracts"][0]["hash"] for c in payload["campaigns"])
    assert payload["harness_approvals"][0]["contract_hash"] == finding.contract.hash
    for messages in script.contexts:
        joined = json.dumps(messages)
        if messages[0]["content"] in {CONTRACT_SYSTEM, ADAPTER_REVIEW_SYSTEM}:
            assert BODY_SENTINEL not in joined
        if messages[0]["content"] == HARNESS_SYSTEM:
            assert BODY_SENTINEL in joined
    tiers = {t["stage"]: t["model"] for t in payload["model_trace"]}
    assert tiers["contract"] == tiers["strategy"] == "lightning"
    assert tiers["adapter_review"] == tiers["investigate"] == "super"
    assert "ultra" not in tiers.values()
    run_dir = tmp_path / "runs" / payload["run_id"]
    assert (run_dir / "findings/f1/repro.py").exists()
    assert (run_dir / "investigations/f1.json").exists()
    assert len(json.loads((run_dir / "rejected.json").read_text())) == (decision == "reject")
    assert len(json.loads((run_dir / "unresolved.json").read_text())) == (decision == "unresolved")


@respx.mock
async def test_an_input_rejected_as_outside_the_domain_narrows_the_next_campaign(core_repo, tmp_path):
    # Seen live on iniparser: both variants shrank to whitespace section names the README excludes,
    # so the in-domain defect (values losing their spaces) was never reached.
    script = ScriptedCore(decision="reject", outside_domain=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path, airgapped=True), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    [finding] = payload["findings"]
    assert finding["status"] == "rejected" and finding["contract"]["version"] == 1
    [revised] = payload["contracts"]
    assert revised["version"] == 2 and revised["supersedes"] == finding["contract"]["hash"]
    assert revised["precondition"] == "(isinstance(x, str)) and ('\\\\' not in x)"
    [refinement] = [c["domain_refinement"] for c in payload["campaigns"] if "domain_refinement" in c]
    assert refinement["refined"] is True and refinement["contract_hash"] == revised["hash"]
    # variants_per_target is 1, so the narrowed contract gets one extra variant, and only one.
    assert {c["variant"] for c in payload["campaigns"]} == {0, 1}
    assert all(c["contract_hash"] == revised["hash"] for c in payload["campaigns"] if c["variant"] == 1)
    for messages in script.contexts:
        if messages[0]["content"] == DOMAIN_SYSTEM:  # documentation only, like contract extraction
            joined = json.dumps(messages)
            assert BODY_SENTINEL not in joined and "Decision cites" not in joined


@respx.mock
async def test_a_failed_domain_narrowing_gets_one_more_chance(core_repo, tmp_path):
    # toycodec: the first rule had an unmatched bracket, the second variant shrank to '\x85' after '\r',
    # and with one attempt per contract the in-domain bug was never reached.
    script = ScriptedCore(decision="reject", outside_domain=True, domain_null_first=True, varied_strategies=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(replace(core_config(core_repo, tmp_path, airgapped=True), variants_per_target=2),
                                       client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    refinements = [c["domain_refinement"]["refined"] for c in payload["campaigns"] if "domain_refinement" in c]
    assert refinements == [False, True] and script.domain_calls == 2
    assert [f["status"] for f in payload["findings"]] == ["rejected", "rejected"]
    assert payload["contracts"][0]["version"] == 2
    # The success came on the last of two variants, so one more ran, on the narrowed contract.
    assert {c["variant"] for c in payload["campaigns"]} == {0, 1, 2}
    assert all(c["contract_hash"] == payload["contracts"][0]["hash"] for c in payload["campaigns"] if c["variant"] == 2)


@respx.mock
async def test_the_same_out_of_domain_input_again_gets_the_second_narrowing_attempt(core_repo, tmp_path):
    # toycodec: the second variant shrank to the same {'0': '\r'}, a duplicate, so the second attempt never ran.
    script = ScriptedCore(decision="reject", outside_domain=True, domain_null_first=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(replace(core_config(core_repo, tmp_path, airgapped=True), variants_per_target=2),
                                       client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    rows = [c for c in payload["campaigns"] if "domain_refinement" in c]
    assert [c["domain_refinement"]["refined"] for c in rows] == [False, True] and script.domain_calls == 2
    assert rows[1]["duplicate_of"] == "f1" and len(payload["findings"]) == 1
    assert {c["variant"] for c in payload["campaigns"]} == {0, 1, 2}


@respx.mock
@pytest.mark.parametrize("decision, outside", [("reject", False), ("accept", True)])
async def test_only_an_outside_domain_rejection_narrows_the_contract(core_repo, tmp_path, decision, outside):
    script = ScriptedCore(decision=decision, outside_domain=outside)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path, airgapped=True), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["contracts"][0]["version"] == 1
    assert not any(messages[0]["content"] == DOMAIN_SYSTEM for messages in script.contexts)


@respx.mock
@pytest.mark.parametrize("first_rule, refusal", [
    ("len(x) > 0", "the rule must be False for 'a\\\\b'"),
    ("len(x) < 0", "with the rule the precondition accepts no input"),
    ("x[0] == 'q' and all(c for c in y)", "refers to y, which nothing defines"),
    # toycodec: the existing key restriction, restated, while the value broke the value one.
    ("isinstance(s, str)", "that rule is already part of the precondition, so it excludes nothing new"),
])
async def test_a_rule_must_exclude_the_input_and_still_accept_some(core_repo, tmp_path, first_rule, refusal):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import refine_domain

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0]
    evidence = [{"source": "README.md", "excerpt": PROMISE}]
    replies = [{"rule": first_rule, "evidence": evidence},
               {"rule": "'\\\\' not in s", "evidence": evidence}]
    seen = []

    def respond(request):
        seen.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(replies[len(seen) - 1])}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        revised, _ = await refine_domain(client, contract, bundle, repr("a\\b"), control_input=repr("ok"),
                                         namespace="t")
    finally:
        await client.aclose()
    assert refusal in seen[1][-1]["content"]
    assert revised.version == 2 and revised.contract_id == contract.contract_id
    assert revised.precondition == "(isinstance(x, str)) and ('\\\\' not in x)"
    assert revised.revision_reason.startswith("review judged 'a\\\\b' outside the documented domain")
    with pytest.raises(ValueError, match="cannot set"):
        contract.revise("r", version=3)


@respx.mock
async def test_core_one_bounded_harness_repair_keeps_contract_frozen(core_repo, tmp_path):
    script = ScriptedCore(broken_first=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    assert script.strategy_calls == 2
    assert [r["kind"] for r in payload["campaigns"]] == ["setup_error", "violation"]
    assert len({r["contract_hash"] for r in payload["campaigns"]}) == 1
    assert payload["findings"][0]["status"] == "ai_reviewed"


@respx.mock
async def test_core_harness_repair_cannot_loop_forever(core_repo, tmp_path):
    script = ScriptedCore(always_broken=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert script.strategy_calls == 2 and len(payload["campaigns"]) == 2
    assert payload["findings"] == []
    assert payload["stats"]["infra_failures"] == 2
    assert payload["stats"]["harness_rejections"] == 0


@respx.mock
async def test_rejected_harnesses_are_not_counted_as_infrastructure_failures(core_repo, tmp_path):
    script = ScriptedCore(review_rejects=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    assert [r["kind"] for r in payload["campaigns"]] == ["harness_rejected", "harness_rejected"]
    assert payload["stats"]["harness_rejections"] == 2
    assert payload["stats"]["infra_failures"] == 0 and payload["stats"]["campaigns"] == 0
    assert payload["findings"] == []


@respx.mock
async def test_investigator_repairs_decorated_action_keys(core_repo, tmp_path):
    script = ScriptedCore(decorated_keys=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    assert payload["findings"][0]["status"] == "ai_reviewed"
    final = [c for c in script.contexts if c[0]["content"].startswith(INVESTIGATE_PREAMBLE)][-1]
    echoed = [json.loads(m["content"]) for m in final if m["role"] == "assistant"]
    assert len(echoed) == 4 and all(set(e) == {"tool", "arguments", "question"} for e in echoed)


@respx.mock
@pytest.mark.parametrize("behaviour, status", [("heeds", "ai_reviewed"), ("ignores", "unresolved")])
async def test_investigator_is_asked_for_a_verdict_once_at_the_call_cap(core_repo, tmp_path, behaviour, status):
    script = ScriptedCore(at_cap=behaviour)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    assert payload["findings"][0]["status"] == status
    contexts = [c for c in script.contexts if c[0]["content"].startswith(INVESTIGATE_PREAMBLE)]
    assert len(contexts) == MAX_TOOL_CALLS + 2  # six tools, one request past the cap, then the last chance
    assert "search_known_issues_tavily" not in contexts[0][0]["content"]  # lookup is off in this campaign
    assert sum(CAP_REACHED in m["content"] for m in contexts[-1] if m["role"] == "user") == 1
    investigation = json.loads((tmp_path / "runs" / payload["run_id"] / "investigations/f1.json").read_text())
    assert investigation["calls"] == MAX_TOOL_CALLS
    if behaviour == "ignores":
        assert investigation["reason"] == "investigation tool/model-turn budget exhausted"


def test_investigator_prompt_lists_known_issue_search_only_when_it_can_run():
    from nightshift.pipeline.investigator import investigate_system

    on, off = investigate_system(True), investigate_system(False)
    assert on.startswith(INVESTIGATE_PREAMBLE) and off.startswith(INVESTIGATE_PREAMBLE)
    assert "search_known_issues_tavily" in on and "2 known-issue searches" in on
    assert "search_known_issues_tavily" not in off and "known-issue" not in off
    assert all("already replayed" in p and "calls_remaining" in p for p in (on, off))


def test_normalize_action_repairs_key_spelling_only():
    from nightshift.pipeline.investigator import normalize_action

    assert normalize_action({":tool": "t", " Arguments ": {}, '"question"': "q", "extra": 1}) == {
        "tool": "t", "arguments": {}, "question": "q"}
    assert normalize_action({"tool": "exact", ":tool": "decorated"})["tool"] == "exact"
    assert normalize_action({":tool": "decorated", "tool": "exact"})["tool"] == "exact"
    assert normalize_action({"tools": "t", 1: "x"}) == {}


async def test_unknown_investigator_tool_tells_the_model_the_expected_shape():
    tools = RefutationTools(None, None, None, None, None, "f1", repr(" "))
    response = await tools.execute(None, None, None)
    result = json.loads(response["result"])
    assert result["error"] == "ValueError" and result["submitted"] is False
    assert '"tool"' in result["message"] and "inspect_doc_and_source" in result["message"]
    assert tools.result.calls == 1  # a rejected call still uses the call cap
    assert response["calls_remaining"] == MAX_TOOL_CALLS - 1


@respx.mock
async def test_controller_runs_the_control_and_inspection_before_the_verdict(core_repo, tmp_path):
    # Every `unresolved` benchmark finding was a real bug whose investigator never ran a passing control; the
    # controller now gathers that evidence itself, so a verdict that requests no tools can stand on it.
    script = ScriptedCore(no_tools=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    finding = payload["findings"][0]
    assert finding["status"] == "ai_reviewed" and finding["control"] == repr("ok")
    assert [c["tool"] for c in finding["checks"]] == ["fresh_process_replay", "run_control_input",
                                                      "inspect_doc_and_source", "inspect_doc_and_source"]
    assert finding["checks"][1]["effect"] == "supports"
    first = next(m for m in script.contexts[-1] if m["role"] == "user")
    assert json.loads(first["content"])["controller_checks"][0] == {
        "check_id": 1, "tool": "run_control_input", "input": repr("ok"), "passed": True}


@respx.mock
async def test_investigator_cannot_accept_without_a_passing_control(core_repo, tmp_path, monkeypatch):
    # No control the controller runs passes (here: only failing ones), so acceptance stays unresolved.
    import nightshift.pipeline.core as core_module

    monkeypatch.setattr(core_module, "investigation_controls", lambda contract, failing, control: [repr(chr(92))])
    script = ScriptedCore(no_tools=True, control=repr(chr(92)))
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["findings"][0]["status"] == "unresolved"
    assert "passing control" in payload["findings"][0]["uncertainty"]


@respx.mock
async def test_a_plainer_copy_of_the_failing_input_is_the_control_when_nothing_else_passes(core_repo, tmp_path):
    # The harness's control is the failing input, as in iniparser run 2; the controller now runs a plainer
    # copy of it instead, which passes, so the real finding is no longer left unresolved.
    script = ScriptedCore(no_tools=True, control=repr(chr(92)))
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    finding = payload["findings"][0]
    assert finding["status"] == "ai_reviewed" and finding["control"] == repr("a")


async def make_tools(repo):
    revision = await source_revision(repo)
    bundle, index = build_documentation(repo, "reviewlib", revision)
    contract = parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0]
    approved = ApprovedHarness(Harness(ADAPTER, STRATEGY), repr("ok"), {"contract_hash": contract.hash})
    sandbox = UnsafeLocalSandbox()
    base = await sandbox.prepare(f"file://{repo}", revision, [])
    return RefutationTools(sandbox, base, contract, approved, index, "f1", repr(chr(92)), python=sys.executable)


async def test_invalid_investigator_requests_consume_call_cap_without_execution(core_repo, tmp_path):
    tools = await make_tools(core_repo)
    marker = tmp_path / "must-not-exist"
    try:
        for _ in range(6):
            response = await tools.execute("run_control_input", {"adapter_id": tools.contract.hash,
                "input_literal": f"__import__('pathlib').Path({str(marker)!r}).touch()"}, "Can this unsafe expression execute?")
            assert "error" in response["result"]
        assert tools.result.calls == 6 and tools.result.runtime_experiments == 0
        assert not marker.exists()
        with pytest.raises(ValueError, match="cap"):
            await tools.execute("inspect_doc_and_source", {"symbol": "os.system"}, "One more call?")
    finally:
        await tools.sandbox.close(tools.base_env)


async def test_runtime_experiments_have_a_separate_three_call_cap(core_repo):
    tools = await make_tools(core_repo)
    try:
        for value in ("ok", "a", "b"):
            await tools.execute("run_control_input", {"adapter_id": tools.contract.hash, "input_literal": repr(value)}, "Does a valid control work?")
        response = await tools.execute("run_control_input", {"adapter_id": tools.contract.hash, "input_literal": repr("c")}, "Can a fourth runtime experiment run?")
        assert tools.result.runtime_experiments == 3 and tools.result.calls == 4
        assert "runtime experiment cap" in response["result"]
        bad_symbol = await tools.execute("inspect_doc_and_source", {"symbol": "os.system"}, "Can unrelated source be inspected?")
        assert "not allowlisted" in bad_symbol["result"]
    finally:
        await tools.sandbox.close(tools.base_env)


@respx.mock
async def test_optional_ultra_unavailability_preserves_a_reviewed_survivor(core_repo, tmp_path):
    script = ScriptedCore(ultra_unavailable=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path, ultra_review=True, ultra_budget_usd=.1),
                                       client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None
    assert payload["findings"][0]["status"] == "ai_reviewed"
    assert "unavailable" in payload["findings"][0]["patch_validation"]


@respx.mock
async def test_tavily_receipts_cache_and_separate_credit_cap():
    search = respx.post("https://api.tavily.com/search").mock(return_value=httpx.Response(200, json={
        "request_id": "search-1", "usage": {"credits": 1},
        "results": [{"url": "https://example.org/v1/docs", "content": "official documentation"}]}))
    extract = respx.post("https://api.tavily.com/extract").mock(return_value=httpx.Response(200, json={
        "request_id": "extract-1", "usage": {"credits": 1},
        "results": [{"url": "https://example.org/v1/docs", "raw_content": PROMISE}], "failed_results": []}))
    client = TavilyClient("offline", ledger=CreditLedger(2))
    try:
        live = await client.search("version 1 documentation")
        cached = await client.search("version 1 documentation")
        result = await client.extract(["https://example.org/v1/docs"])
        assert live.receipts[0].status == "live" and cached.receipts[0].status == "cache"
        assert cached.receipts[0].retrieved_at == live.receipts[0].retrieved_at
        receipt = result.receipts[0]
        assert receipt.request_id == "extract-1" and receipt.content_hash == content_hash(PROMISE)
        assert receipt.excerpt == PROMISE and receipt.text == PROMISE
        assert client.ledger.used == 2 and search.call_count == extract.call_count == 1
        assert json.loads(search.calls[0].request.content)["include_usage"] is True
        assert json.loads(extract.calls[0].request.content)["include_usage"] is True
        with pytest.raises(CreditLimitExceeded):
            await client.search("a different request")
        assert search.call_count == 1
    finally:
        await client.aclose()


@respx.mock
async def test_airgap_blocks_both_live_and_cached_evidence():
    route = respx.post("https://api.tavily.com/search").mock(return_value=httpx.Response(200, json={
        "results": [{"url": "https://example.org/issues/1", "content": "hidden benchmark fix"}], "usage": {"credits": 1}}))
    client = TavilyClient("offline")
    try:
        await client.search("known issue")
        client.airgapped = True
        with pytest.raises(AirgapViolation):
            await client.search("known issue")
        with pytest.raises(AirgapViolation):
            await client.extract(["https://example.org/issues/1"])
        assert route.call_count == 1 and client.ledger.used == 1
    finally:
        await client.aclose()


@respx.mock
async def test_missing_usage_and_ambiguous_failures_retain_credit_exposure():
    route = respx.post("https://api.tavily.com/search").mock(return_value=httpx.Response(200, json={"results": []}))
    client = TavilyClient("offline", ledger=CreditLedger(2))
    try:
        await client.search("no usage in response")
        assert client.ledger.summary()["estimated"] == 1
        route.mock(side_effect=httpx.ReadTimeout("submitted, response unknown"))
        with pytest.raises(httpx.ReadTimeout):
            await client.search("ambiguous response")
        assert client.ledger.summary()["pending"] == 1
        with pytest.raises(CreditLimitExceeded):
            await client.search("must not be submitted")
        assert route.call_count == 2
    finally:
        await client.aclose()


@respx.mock
async def test_failed_or_empty_extractions_are_retained_not_promoted_to_evidence():
    respx.post("https://api.tavily.com/extract").mock(return_value=httpx.Response(200, json={
        "results": [{"url": "https://example.org/empty", "raw_content": ""},
                    {"url": "https://unrequested.example.org/secret", "raw_content": "must not become evidence"}], "usage": {"credits": 0},
        "failed_results": [{"url": "https://example.org/failure", "error": "extraction failed"}]}))
    client = TavilyClient("offline")
    try:
        result = await client.extract(["https://example.org/empty", "https://example.org/failure"])
        assert not result.receipts and len(result.failures) == 3 and client.ledger.used == 0
    finally:
        await client.aclose()


@respx.mock
async def test_concurrent_credit_reservations_cannot_both_spend_the_last_credit():
    async def answer(request):
        await asyncio.sleep(.01)
        return httpx.Response(200, json={"results": [], "usage": {"credits": 1}})
    route = respx.post("https://api.tavily.com/search").mock(side_effect=answer)
    client = TavilyClient("offline", ledger=CreditLedger(1))
    try:
        results = await asyncio.gather(client.search("first"), client.search("second"), return_exceptions=True)
        assert sum(isinstance(r, CreditLimitExceeded) for r in results) == 1
        assert route.call_count == 1 and client.ledger.used == 1
    finally:
        await client.aclose()


@respx.mock
async def test_live_receipts_bind_versioned_docs_and_known_issue_tools(core_repo, tmp_path, monkeypatch):
    revision = await source_revision(core_repo)
    origin = "https://github.com/example/reviewlib"
    url = f"{origin}/blob/{revision}/README.md"
    script = ScriptedCore()
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    def search(request):
        body = json.loads(request.content)
        issue = "official documentation" not in body["query"]
        return httpx.Response(200, json={"request_id": "issue-search" if issue else "docs-search",
            "usage": {"credits": 1}, "results": [{"url": origin + "/issues/7" if issue else url,
                                                     "content": "backslash issue" if issue else "versioned docs"}]})
    def extract(request):
        urls = json.loads(request.content)["urls"]
        return httpx.Response(200, json={"request_id": "extract-" + str(len(urls)), "usage": {"credits": 1},
            "results": [{"url": u, "raw_content": PROMISE if u == url else "Related backslash issue; applicability requires review."} for u in urls]})
    respx.post("https://api.tavily.com/search").mock(side_effect=search)
    respx.post("https://api.tavily.com/extract").mock(side_effect=extract)
    async def local_clone(*args):
        return core_repo
    monkeypatch.setattr("nightshift.pipeline.core.clone", local_clone)
    class LocalSource(UnsafeLocalSandbox):
        async def prepare(self, repo_url, ref, setup_cmds):
            return await super().prepare(f"file://{core_repo}", ref, [])
    config = replace(core_config(core_repo, tmp_path, online_lookup=True), repo_url=origin)
    client, tavily = model_client(tmp_path), TavilyClient("offline")
    try:
        payload = await run_nightshift(config, client, LocalSource(), tavily=tavily)
    finally:
        await client.aclose()
        await tavily.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    [finding] = payload["findings"]
    assert finding["contract"]["evidence"][0]["source"] == url
    assert finding["contract"]["evidence"][0]["retrieved"].startswith("live")
    assert finding["known_behaviour"]["outcome"] == "related_issue"
    assert payload["stats"]["tavily_credits"] == 4
    assert any(r["version_match"] and r["source_version"] == revision for r in payload["retrieval_receipts"])


@respx.mock
async def test_core_airgap_overrides_online_flag_before_any_retrieval(core_repo, tmp_path):
    script = ScriptedCore()
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    external = respx.post(url__regex=r"https://api.tavily.com/.*").mock(side_effect=AssertionError("benchmark leaked externally"))
    client, tavily = model_client(tmp_path), TavilyClient("offline")
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path, airgapped=True, online_lookup=True),
                                       client, UnsafeLocalSandbox(), tavily=tavily)
    finally:
        await client.aclose()
        await tavily.aclose()
    assert external.call_count == 0 and payload["stats"]["tavily_credits"] == 0
    assert payload["findings"][0]["status"] == "ai_reviewed"


def test_unsafe_literals_and_private_retrieval_urls_are_rejected():
    with pytest.raises(ValueError):
        literal_value("__import__('os').system('command')")
    from nightshift.tavily import public_url
    for value in ("http://example.org", "https://127.0.0.1/secret", "https://user:password@example.org/"):
        with pytest.raises(ValueError):
            public_url(value)


def test_cli_and_api_both_default_to_core(tmp_path, monkeypatch):
    from nightshift import cli
    seen = []
    class Client:
        def __init__(self, *args, **kwargs):
            pass
        async def aclose(self):
            pass
    async def campaign(config, *args, **kwargs):
        seen.append(config)
        return {"stats": {}, "stopped_reason": None}
    monkeypatch.setattr(cli.Settings, 'from_env', lambda: Settings('offline', 1, tmp_path / 'cache', tmp_path))
    monkeypatch.setattr(cli, 'NemotronClient', Client)
    monkeypatch.setattr(cli, 'load_sandbox', lambda name: object())
    monkeypatch.setattr(cli, 'run_nightshift', campaign)
    cli.main(['run', 'file:///unused', '--package', 'reviewlib', '--airgapped'])
    cli.main(['run', 'file:///unused', '--package', 'reviewlib', '--mode', 'baseline'])
    assert [c.mode for c in seen] == ['core', 'baseline']
    assert seen[0].airgapped and RunConfig('file:///unused', 'reviewlib').mode == 'core'


@respx.mock
async def test_core_budget_stop_preserves_a_completed_finding(core_repo, tmp_path, monkeypatch):
    script = ScriptedCore()
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    original = client.chat
    async def stop_next_strategy(*args, **kwargs):
        if kwargs.get("stage") == "strategy" and script.strategy_calls:
            raise BudgetExceeded("offline stop before second profile")
        return await original(*args, **kwargs)
    monkeypatch.setattr(client, "chat", stop_next_strategy)
    config = replace(core_config(core_repo, tmp_path), variants_per_target=2)
    try:
        payload = await run_nightshift(config, client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"].startswith("budget:")
    assert payload["findings"][0]["status"] == "ai_reviewed"
    saved = Report.load(tmp_path / "runs" / payload["run_id"] / "report.json")
    assert saved.findings[0].replays_passed == 3
    assert payload["campaigns"][-1]["kind"] == "generating"


@respx.mock
async def test_core_deduplicates_matching_frozen_failure_receipts(core_repo, tmp_path):
    script = ScriptedCore()
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(replace(core_config(core_repo, tmp_path), variants_per_target=2),
                                       client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None
    assert len(payload["findings"]) == 1 and len(payload["campaigns"]) == 2
    assert payload["campaigns"][1]["duplicate_of"] == payload["findings"][0]["id"]


@respx.mock
async def test_optional_ultra_cap_refuses_before_submission(core_repo, tmp_path):
    script = ScriptedCore()
    route = respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path, ultra_review=True, ultra_budget_usd=0),
                                       client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["findings"][0]["status"] == "ai_reviewed"
    assert payload["ultra_allowance"]["exposure_usd"] == 0
    assert any("exceeds remaining Ultra" in c["result"] for c in payload["findings"][0]["checks"])
    assert not any("Ultra" in json.loads(c.request.content)["model"] for c in route.calls)


def test_evidence_may_cite_a_document_by_its_content_hash(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    payload = contract_payload()
    payload["contracts"][0]["evidence"][0]["source"] = bundle.documents["README.md"].content_hash
    contract = parse_contracts(payload, bundle, "reviewlib", 2)[0]
    assert contract.evidence[0].source == "README.md" and contract.evidence[0].excerpt == PROMISE


def test_formatting_drift_matches_but_stores_the_documents_verbatim_text(core_repo):
    (core_repo / "README.md").write_text("# reviewlib\nThe codec keeps `x` intact:   `decode(encode(x))` returns x.\n")
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    payload = contract_payload()
    payload["contracts"][0]["evidence"][0]["excerpt"] = "The codec keeps x intact: decode(encode(x)) returns x."
    contract = parse_contracts(payload, bundle, "reviewlib", 2)[0]
    assert contract.evidence[0].excerpt == "The codec keeps `x` intact:   `decode(encode(x))` returns x."
    payload["contracts"][0]["evidence"][0]["excerpt"] = "The codec keeps x intact and never loses data."
    with pytest.raises(ValueError, match="does not appear in README.md"):
        parse_contracts(payload, bundle, "reviewlib", 2)


def test_one_bad_contract_is_dropped_with_a_reason_instead_of_sinking_the_batch(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    good = contract_payload()["contracts"][0]
    bad = {**good, "contract_id": "invented", "evidence": [{"source": "README.md", "excerpt": "a hallucinated promise"}]}
    dropped = []
    contracts = parse_contracts({"contracts": [bad, good]}, bundle, "reviewlib", 2, rejected=dropped)
    assert [c.contract_id for c in contracts] == ["reviewlib.roundtrip"]
    assert len(dropped) == 1 and dropped[0].startswith("contract invented:")


def test_baseline_tests_get_the_standard_hypothesis_imports():
    from nightshift.pipeline.propose import PREAMBLE, parse_test

    code = parse_test({"test_code": "from mylib import f\n\n@example(1)\n@given(st.integers())\ndef test_property(x):\n    assert f(x) == f(x)\n"})
    assert code.startswith(PREAMBLE)
    namespace = {}
    exec(compile(code.replace("from mylib import f", "f = abs"), "t.py", "exec"), namespace)
    namespace["test_property"]()


async def test_adapter_without_imports_still_reaches_the_tracked_api(tmp_path):
    from nightshift.contracts.library import BASE64_HARNESS, BASE64_ROUNDTRIP

    sandbox = UnsafeLocalSandbox()
    base = await sandbox.prepare(str(tmp_path), "", [])
    try:
        no_import = Harness("def forward(x):\n    return base64.b64encode(x)\n\ndef backward(y):\n    return base64.b64decode(y)\n",
                            BASE64_HARNESS.strategy_source)
        outcome = await run_contract(sandbox, base, BASE64_ROUNDTRIP, no_import, max_examples=10, python=sys.executable)
        assert outcome.kind == "passed", outcome.reason
        assert outcome.stats["api_calls"]["base64.b64encode"] > 0
    finally:
        await sandbox.close(base)


async def test_adapter_template_names_the_right_functions_and_runs(tmp_path):
    from nightshift.contracts.library import BASE64_HARNESS, BASE64_ROUNDTRIP
    from nightshift.pipeline.contracts_stage import adapter_template

    template = adapter_template(BASE64_ROUNDTRIP)
    assert "def forward(x):\n    return base64.b64encode(x)" in template
    assert "def backward(x):\n    return base64.b64decode(x)" in template
    sandbox = UnsafeLocalSandbox()
    base = await sandbox.prepare(str(tmp_path), "", [])
    try:
        outcome = await run_contract(sandbox, base, BASE64_ROUNDTRIP, Harness(template, BASE64_HARNESS.strategy_source),
                                     max_examples=10, python=sys.executable)
        assert outcome.kind == "passed", outcome.reason
    finally:
        await sandbox.close(base)


@respx.mock
async def test_harness_retry_feedback_names_the_audit_problems(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import generate_harness

    seen = []

    def wrong_family(request):
        body = json.loads(request.content)
        seen.append(json.loads(body["messages"][1]["content"]))
        payload = {"adapter_source": "def call_a(x):\n    return reviewlib.encode(x)\ndef call_b(x):\n    return reviewlib.decode(x)\n",
                   "strategy_source": STRATEGY, "control_input": repr("ok")}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=wrong_family)
    bundle, index = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0]
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        approved, _, feedback = await generate_harness(client, contract, index, namespace="t")
    finally:
        await client.aclose()
    assert approved is None
    assert "missing top-level function `forward`" in feedback
    assert seen[0]["required_functions"]["adapter"] == ["forward", "backward"]
    assert "def forward(x):" in seen[0]["adapter_template"]


@pytest.mark.parametrize("strategy, problem", [
    ("def inputs():\n    return st.dict(keys=st.text(), values=st.text())\n",
     "`st.dict` is not a hypothesis.strategies function; use st.dictionaries(keys, values)"),
    ("def inputs():\n    return st.dictionaries(st.text(alphanumeric()), st.text(alphanumeric()))\n",
     "`alphanumeric` is not defined"),
    ("def inputs():\n    return st.dictionaries(st.text(exclude_characters='='), st.text())\n",
     "st.text() has no keyword `exclude_characters`; its keywords are alphabet, max_size, min_size"),
])
def test_strategy_names_that_cannot_run_are_named(strategy, problem):
    import ast

    from nightshift.pipeline.contracts_stage import strategy_name_problems

    [found] = strategy_name_problems(ast.parse(strategy))
    assert problem in found


def test_strategy_name_check_accepts_working_strategies():
    import ast

    from nightshift.contracts import library
    from nightshift.pipeline.contracts_stage import strategy_name_problems

    example = json.loads(HARNESS_SYSTEM[HARNESS_SYSTEM.rindex('{"strategy_source"'):])
    sources = [STRATEGY, example["strategy_source"],
               *(h.strategy_source for h in vars(library).values() if isinstance(h, Harness)),
               "import string\nLINE_BREAKS = '\\n\\r'\ndef inputs():\n"
               "    keys = st.text(st.characters(exclude_characters='=' + LINE_BREAKS))\n"
               "    return st.dictionaries(keys, st.text(string.printable)).map(lambda d: {k: v for k, v in d.items()})\n"]
    for source in sources:
        assert strategy_name_problems(ast.parse(source)) == [], source
    assert isinstance(literal_value(example["control_input"]), dict)


@respx.mock
async def test_harness_takes_a_json_control_value_checked_against_the_precondition(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import generate_harness

    reviewed = []

    def respond(request):
        body = json.loads(request.content)
        if body["messages"][0]["content"] == ADAPTER_REVIEW_SYSTEM:
            reviewed.append(json.loads(body["messages"][1]["content"]))
            payload = {"approved": True, "reason": "Direct declared calls."}
        else:  # a dict written as a JSON object rather than as a literal string
            payload = {"adapter_source": ADAPTER, "strategy_source": STRATEGY, "control_input": {"a": "b c"}}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, index = build_documentation(core_repo, "reviewlib", "a" * 40)
    # Built directly: extraction would refuse a dict precondition for encode, which takes a str.
    contract = replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0], precondition="isinstance(x, dict)")
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        approved, _, feedback = await generate_harness(client, contract, index, namespace="t")
    finally:
        await client.aclose()
    assert feedback == "" and approved.control_input == "{'a': 'b c'}"
    assert "control_input" not in reviewed[0]  # checked by the controller, not by the reviewer


@respx.mock
async def test_unparseable_control_feedback_shows_the_literal_forms(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import generate_harness

    def respond(request):
        payload = {"adapter_source": ADAPTER, "strategy_source": STRATEGY, "control_input": "'{'}'hello'='world'}'"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, index = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0]
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        approved, _, feedback = await generate_harness(client, contract, index, namespace="t")
    finally:
        await client.aclose()
    assert approved is None
    assert "ast.literal_eval-safe" in feedback and "\"{'a': 'b'}\" for a dict" in feedback


@pytest.mark.parametrize("predicate", [
    "isinstance(x, dict) and all(v.splitlines() in ([], [v]) for v in x.values())",
    "all(k.isidentifier() and not k.startswith('#') for k in x.keys())",
])
def test_precondition_may_call_read_only_methods(predicate):
    from nightshift.pipeline.contracts_stage import validate_predicate

    validate_predicate(predicate)


@pytest.mark.parametrize("predicate", ["x.__class__", "x.pop()", "x.values", "x.keys().__class__", "''.join(x)"])
def test_precondition_rejects_attributes_outside_the_read_only_methods(predicate):
    from nightshift.pipeline.contracts_stage import validate_predicate

    with pytest.raises(ValueError, match="precondition may call only these methods"):
        validate_predicate(predicate)


def test_restrictions_must_live_in_one_contracts_precondition(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [good] = contract_payload()["contracts"]
    restriction = {**good, "contract_id": "reviewlib.precondition_no_backslash",
                   "claim": "all(chr(92) not in s for s in [x])"}
    repeat = {**good, "contract_id": "reviewlib.roundtrip_again", "precondition": "len(x) < 5"}
    rejected = []
    contracts = parse_contracts({"contracts": [good, restriction, repeat]}, bundle, "reviewlib", 3, rejected=rejected)
    assert [c.contract_id for c in contracts] == ["reviewlib.roundtrip"]
    assert "does not mention reviewlib.encode, reviewlib.decode" in rejected[0]
    assert "reviewlib.roundtrip already covers reviewlib.encode and reviewlib.decode" in rejected[1]


def test_investigator_prompt_defines_verdicts_by_library_bug():
    from nightshift.pipeline.investigator import investigate_system

    prompt = investigate_system(False)
    assert "accept: a real library bug" in prompt and "reject: not a library bug" in prompt
    assert "so that the documented claim is false, is an accept" in prompt


def test_precondition_is_renamed_to_x_and_must_accept_some_input(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]
    renamed = {**record, "precondition": "isinstance(s, str) and s.splitlines() == [s]"}
    [contract] = parse_contracts({"contracts": [renamed]}, bundle, "reviewlib", 1)
    assert contract.precondition == "isinstance(x, str) and x.splitlines() == [x]"
    # Today's Nemotron precondition: a list never equals a tuple, so no key can pass.
    unsatisfiable = {**record, "precondition": "isinstance(x, dict) and all(k.splitlines() == ([], [k]) for k in x)",
                     "example_input": "{'a': 'b'}"}
    with pytest.raises(ValueError, match="accepts no input: it is not True for example_input \"\\{'a': 'b'\\}\" or any"):
        parse_contracts({"contracts": [unsatisfiable]}, bundle, "reviewlib", 1)
    with pytest.raises(ValueError, match="refers to s, y"):
        parse_contracts({"contracts": [{**record, "precondition": "s == y"}]}, bundle, "reviewlib", 1)


@pytest.mark.parametrize("example", ["True", "['hello world']", "not a literal", None])
def test_a_wrong_example_does_not_cost_a_satisfiable_contract(core_repo, example):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]
    record = {k: v for k, v in record.items() if k != "example_input"}
    if example is not None:
        record["example_input"] = example
    [contract] = parse_contracts({"contracts": [record]}, bundle, "reviewlib", 1)
    assert contract.precondition == "isinstance(x, str)"


@respx.mock
async def test_dropped_contracts_get_one_repair_turn(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import extract_contracts

    shout = "shout_fast(s) returns exactly shout(s) for any str s."
    with (core_repo / "reviewlib/__init__.py").open("a") as module:
        module.write('\ndef shout(s: str) -> str:\n    return s.upper()\n\ndef shout_fast(s: str) -> str:\n    return s.upper()\n')
    with (core_repo / "README.md").open("a") as readme:
        readme.write(shout + "\n")
    [good] = contract_payload()["contracts"]
    equivalent = {**good, "contract_id": "reviewlib.same", "family": "equivalent", "apis": ["reviewlib.shout", "reviewlib.shout_fast"],
                  "claim": shout, "evidence": [{"source": "README.md", "excerpt": shout}], "precondition": "isinstance(x, str)"}
    broken = {**equivalent, "precondition": "isinstance(s, str) and len(s) < 0"}  # renamed to x; accepts nothing
    seen = []

    def respond(request):
        messages = json.loads(request.content)["messages"]
        seen.append(messages)
        contracts = [good, broken] if len(seen) == 1 else [good, equivalent]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"contracts": contracts})}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    dropped = []
    try:
        contracts, _ = await extract_contracts(client, bundle, "reviewlib", 4, namespace="t", rejected=dropped)
    finally:
        await client.aclose()
    assert [c.contract_id for c in contracts] == ["reviewlib.roundtrip", "reviewlib.same"]
    assert dropped == [] and len(seen) == 2
    assert "accepts no input" in seen[1][-1]["content"]


@respx.mock
@pytest.mark.parametrize("third_is_fixed", [True, False])
async def test_when_every_contract_is_refused_twice_one_repair_turn_follows(core_repo, tmp_path, third_is_fixed):
    # Seen live on iniparser: no evidence at all, then a precondition with one unclosed bracket.
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import extract_contracts

    [good] = contract_payload()["contracts"]
    unclosed = {**good, "precondition": "isinstance(x, str) and all(c != '\\x00' for c in x"}
    replies = [[{**good, "evidence": []}], [unclosed], [good if third_is_fixed else unclosed], [good]]
    seen = []

    def respond(request):
        seen.append(json.loads(request.content)["messages"])
        content = json.dumps({"contracts": replies[len(seen) - 1]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    dropped = []
    try:
        contracts, _ = await extract_contracts(client, bundle, "reviewlib", 1, namespace="t", rejected=dropped)
    finally:
        await client.aclose()
    assert len(seen) == 3  # bounded: the turn is not repeated
    assert "'(' was never closed at column 27" in seen[2][-1]["content"]
    if third_is_fixed:
        assert [c.contract_id for c in contracts] == ["reviewlib.roundtrip"] and dropped == []
    else:
        assert contracts is None and "was never closed" in dropped[0]


def test_too_many_proposals_keep_the_first_valid_ones(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [good] = contract_payload()["contracts"]
    invalid = {**good, "contract_id": "reviewlib.bad", "evidence": []}
    extra = {**good, "contract_id": "reviewlib.extra"}
    rejected = []
    contracts = parse_contracts({"contracts": [invalid, good, extra]}, bundle, "reviewlib", 1, rejected=rejected)
    assert [c.contract_id for c in contracts] == ["reviewlib.roundtrip"]
    assert "needs source-backed evidence" in rejected[0]
    assert "not considered; at most 1 contracts are kept" in rejected[1]


def test_quotes_may_run_across_markdown_list_markers():
    from nightshift.pipeline.contracts_stage import locate_quote

    document = "Guarantee: `f(g(x)) == x`.\n\nSupported domain:\n\n- Keys are short.\n1. Values are text.\n"
    quote = "Guarantee: f(g(x)) == x. Supported domain: Keys are short. Values are text."
    assert locate_quote(document, quote) == document.strip()
    assert locate_quote(document, "Supported domain: Keys are long.") is None


def test_quotes_written_with_escaped_line_breaks_match_the_document():
    from nightshift.pipeline.contracts_stage import locate_quote

    document = "Guarantee: `f(g(x)) == x`.\n\nSupported domain:\n\n- Keys are short.\n"
    # Lightning wrote the two characters backslash, n where the document has line breaks.
    quote = "Guarantee: `f(g(x)) == x`.\\n\\nSupported domain:\\n- Keys are short."
    assert locate_quote(document, quote) == document.strip()
    shown = "Escapes such as \\n are kept as written."  # a document that really shows backslash-n
    assert locate_quote(shown, "Escapes such as \\n are kept") == "Escapes such as \\n are kept"


def test_precondition_may_use_ord_and_names_a_call_it_cannot_use():
    from nightshift.pipeline.contracts_stage import validate_predicate

    validate_predicate("isinstance(x, str) and all(not 0xD800 <= ord(c) <= 0xDFFF for c in x)")
    with pytest.raises(ValueError, match=r"precondition calls sorted\(\); it may call only abs, all, any, isinstance"):
        validate_predicate("sorted(x) == x")


@pytest.mark.parametrize("checks, approved", [
    ({"calls_declared_apis": True, "strategy_type_matches": True, "strategy_generates": True}, True),
    ({"calls_declared_apis": True, "strategy_type_matches": False, "strategy_generates": True}, False),
])
def test_review_approval_comes_from_the_four_checks_not_domain_notes(checks, approved):
    from nightshift.pipeline.contracts_stage import review_decision

    review = review_decision({**checks, "approved": False, "reason": "Keys may contain '='.",
                              "domain_notes": "generates keys the precondition rejects"})
    assert review["approved"] is approved
    assert ("failed: strategy_type_matches" in review["reason"]) is not approved
    assert review_decision({"approved": True, "reason": "older format"})["approved"] is True
    with pytest.raises(ValueError, match="answer each check with true or false"):
        review_decision({**checks, "strategy_generates": "yes", "reason": "r"})


def test_investigator_sees_the_section_that_defines_the_documented_domain():
    from nightshift.contracts import Evidence
    from nightshift.pipeline.contracts_stage import Document
    from nightshift.pipeline.investigator import documentation_context, investigate_system

    readme = ("# lib\n\n```python\n# a comment, not a heading\n```\n\n## Guarantees\n\n"
              "For every supported string s, fast(s) == slow(s).\n\nA string is supported when it is a digit run.\n\n"
              "## Changelog\n\nunrelated\n")
    evidence = [Evidence("README.md", "For every supported string s, fast(s) == slow(s).", "h", "pinned repository")]
    [section] = documentation_context({"README.md": Document("README.md", readme, "r", "h")}, evidence)
    assert section["text"].startswith("## Guarantees") and "supported when it is a digit run" in section["text"]
    assert "Changelog" not in section["text"] and "a comment" not in section["text"]
    assert "not from the precondition" in investigate_system(False)


@respx.mock
async def test_inspection_returns_the_documentation_around_the_evidence(core_repo, tmp_path):
    script = ScriptedCore()
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(core_config(core_repo, tmp_path, airgapped=True), client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    # The controller inspects both APIs before the model's turn; the model's own request returns the same.
    inspected = [c for c in payload["findings"][0]["checks"] if c["tool"] == "inspect_doc_and_source"]
    assert len(inspected) == 3 and inspected[0]["question"].startswith("Controller:")
    for check in inspected:
        documentation = json.loads(check["result"])["documentation"]
        assert documentation == [{"source": "README.md", "text": "# reviewlib\n" + PROMISE + "\n"}]


@respx.mock
async def test_contract_repair_turn_asks_for_evidence_not_a_frozen_claim(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import CONTRACT_REPAIR_NOTE, extract_contracts

    [good] = contract_payload()["contracts"]
    seen = []

    def respond(request):
        messages = json.loads(request.content)["messages"]
        seen.append(messages)
        contracts = [{**good, "evidence": [{"source": "README.md", "excerpt": "an invented promise"}]}] if len(seen) == 1 else [good]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"contracts": contracts})}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        contracts, _ = await extract_contracts(client, bundle, "reviewlib", 1, namespace="t")
    finally:
        await client.aclose()
    assert [c.contract_id for c in contracts] == ["reviewlib.roundtrip"]
    repair = seen[1][-1]["content"]
    assert repair.startswith(CONTRACT_REPAIR_NOTE) and "frozen claim" not in repair
    assert "does not appear in README.md" in repair


VERSIONS_README = ("# verlib\n\n```python\nfrom verlib import fast\n\nfast(\"9.9\")\ntry:\n    fast(\"x.y\")\n"
                   "except ValueError:\n    pass\n```\n\n"
                   "For every supported version string v, fast(v) == slow(v).\n\nExamples: `1.0`, `v2.3`, `1.2rc1`.\n\n"
                   "Epochs are not supported, for example `1!2.0`.\n")


def versions_bundle(tmp_path):
    repo = tmp_path / "verlib-repo"
    (repo / "verlib").mkdir(parents=True)
    (repo / "verlib/__init__.py").write_text('def fast(v: str) -> str:\n    """Fast."""\n    return v\n\n'
                                             'def slow(v: str) -> str:\n    """Slow."""\n    return v\n')
    (repo / "README.md").write_text(VERSIONS_README)
    return build_documentation(repo, "verlib", "a" * 40)[0]


def versions_contract(precondition, example="1.0"):
    claim = "For every supported version string v, fast(v) == slow(v)."
    return {"contracts": [{"contract_id": "verlib.same", "family": "equivalent", "apis": ["verlib.fast", "verlib.slow"],
                           "claim": claim, "evidence": [{"source": "README.md", "excerpt": claim}],
                           "precondition": precondition, "example_input": example}]}


def test_the_documentations_own_inputs_become_seeds(tmp_path):
    # vercanon and iniparser: the README's own examples broke the guarantee, but random inputs
    # reached out-of-domain strings first. An unquoted example_input is the string for a str API.
    bundle = versions_bundle(tmp_path)
    grammar = "isinstance(x, str) and re.fullmatch(r'v?[0-9.]+(rc[0-9]+)?', x)"
    [contract] = parse_contracts(versions_contract(grammar), bundle, "verlib", 1)
    assert contract.examples == ("'1.0'", "'9.9'", "'v2.3'", "'1.2rc1'")
    # A documented input runs even where the precondition, an approximation, rejects it; last, though.
    [narrower] = parse_contracts(versions_contract("isinstance(x, str) and 'rc' not in x", example="0.1rc1"),
                                 bundle, "verlib", 1)
    assert narrower.examples == ("'9.9'", "'1.0'", "'v2.3'", "'1.2rc1'")  # the model's own example needs it


@pytest.mark.parametrize("claim, refused", [
    ("for any mapping m with keys that are non-empty Python identifiers, parse(dump(m)) == m", True),
    ("parse(dump(m)) returns m without losing characters", False),
])
def test_a_claim_that_restricts_its_input_needs_a_precondition(tmp_path, claim, refused):
    # envcodec: the restrictions went into the claim and the precondition stayed True.
    repo = tmp_path / "envlib-repo"
    (repo / "envlib").mkdir(parents=True)
    (repo / "envlib/__init__.py").write_text('def dump(m: dict) -> str:\n    """Dump."""\n    return ""\n\n'
                                            'def parse(text: str) -> dict:\n    """Parse."""\n    return {}\n')
    sentence = "For any mapping m, parse(dump(m)) == m."
    (repo / "README.md").write_text(f"# envlib\n\n{sentence}\n")
    bundle, _ = build_documentation(repo, "envlib", "a" * 40)
    payload = {"contracts": [{"contract_id": "envlib.roundtrip", "family": "roundtrip", "apis": ["envlib.dump", "envlib.parse"],
                              "claim": claim, "evidence": [{"source": "README.md", "excerpt": sentence}], "precondition": "True"}]}
    if refused:
        with pytest.raises(ValueError, match=r"the claim restricts its input \('non-empty'\), so the precondition cannot be True"):
            parse_contracts(payload, bundle, "envlib", 1)
    else:
        assert parse_contracts(payload, bundle, "envlib", 1)[0].precondition == "True"


@pytest.mark.parametrize("section, refused", [("codec", True), ("slugs", False)])
def test_a_section_that_defines_the_domain_needs_a_precondition(tmp_path, section, refused):
    # toycodec: "for any dict d with str keys and str values" was quoted, precondition True, while the
    # same section's "Supported domain:" list excluded '=' in keys; Hypothesis shrank to {'=': ''}.
    repo = tmp_path / "codec-repo"
    (repo / "codec").mkdir(parents=True)
    (repo / "codec/__init__.py").write_text("".join(f'def {n}(v: str) -> str:\n    """{n}."""\n    return v\n\n'
                                                    for n in ("encode", "decode", "slow", "fast")))
    guarantee = "Round-trip guarantee: for any str s, decode(encode(s)) == s."
    equality = "For any str s, fast(s) == slow(s)."
    (repo / "README.md").write_text(f"# codec\n\n## Codec\n\n{guarantee}\n\nSupported domain:\n\n- s must not contain `=`.\n\n"
                                    f"## Slugs\n\n{equality}\n")
    bundle, _ = build_documentation(repo, "codec", "a" * 40)
    sentence, family, apis = ((guarantee, "roundtrip", ["codec.encode", "codec.decode"]) if section == "codec"
                              else (equality, "equivalent", ["codec.fast", "codec.slow"]))
    payload = {"contracts": [{"contract_id": "c", "family": family, "apis": apis, "claim": sentence,
                              "evidence": [{"source": "README.md", "excerpt": sentence}], "precondition": "True"}]}
    if refused:
        with pytest.raises(ValueError, match=r"README.md defines this guarantee's domain \('Supported domain:'\)"):
            parse_contracts(payload, bundle, "codec", 1)
    else:
        assert parse_contracts(payload, bundle, "codec", 1)[0].precondition == "True"


def test_a_documented_equality_is_not_accepted_as_a_roundtrip(tmp_path):
    # vercanon: "normalize_version(v) == canonical_version(v)" filed as a roundtrip.
    bundle = versions_bundle(tmp_path)
    payload = versions_contract("isinstance(x, str)")
    payload["contracts"][0]["family"] = "roundtrip"
    with pytest.raises(ValueError, match=r"states fast\(v\) == slow\(v\).*family equivalent, not roundtrip"):
        parse_contracts(payload, bundle, "verlib", 1)


def test_precondition_regexes_are_ascii_only(tmp_path):
    # vercanon: \\d matched '\u0660', so '1\u0660.0' was generated and reported as a supported version.
    from nightshift.pipeline.contracts_stage import precondition_results, predicate_over_x

    rewritten = predicate_over_x(r"isinstance(v, str) and re.fullmatch(r'\d+(\.\d+)*', v.strip())")
    assert rewritten.endswith("flags=re.ASCII)")
    assert precondition_results(rewritten, [repr("1.0"), repr("1\u0660.0")]) == [True, False]
    assert predicate_over_x("re.match('a', x, re.I | re.A)") == "re.match('a', x, re.I | re.A)"
    assert predicate_over_x("re.search('a', x, re.I)") == "re.search('a', x, re.I | re.ASCII)"


@respx.mock
@pytest.mark.parametrize("family", ["equivalent", "roundtrip"])
async def test_when_no_precondition_survives_repair_the_documented_inputs_are_still_tested(tmp_path, family):
    # vercanon, two runs: a precondition in prose, then none, then an unmatched bracket; the task stopped.
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import NO_PRECONDITION, extract_contracts

    bundle = versions_bundle(tmp_path)
    payload = versions_contract("v is a supported version string")
    payload["contracts"][0]["family"] = family  # a roundtrip for a documented equality fails other checks too
    seen = []

    def respond(request):
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    dropped = []
    try:
        contracts, _ = await extract_contracts(client, bundle, "verlib", 1, namespace="t", rejected=dropped)
    finally:
        await client.aclose()
    assert len(seen) == 3 and dropped
    if family == "roundtrip":
        assert contracts is None
    else:
        [contract] = contracts
        # Only the type: a control of that type can then show the harness works.
        assert contract.precondition == "isinstance(x, str)" and contract.revision_reason == NO_PRECONDITION
        assert contract.examples == ("'9.9'", "'1.0'", "'v2.3'", "'1.2rc1'")
        assert "not a valid Python expression" in dropped[0]


@pytest.mark.parametrize("examples, kind", [(("'ok'", repr("a\\b")), "violation"), (("'ok'",), "passed")])
async def test_a_documented_inputs_only_contract_runs_just_those_inputs(core_repo, examples, kind):
    from nightshift.pipeline.contracts_stage import NO_PRECONDITION

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    # STRATEGY also generates chr(92), which this precondition admits: only the seeds may run.
    contract = replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0], precondition="isinstance(x, str)",
                       examples=examples, revision_reason=NO_PRECONDITION)
    sandbox = UnsafeLocalSandbox()
    base = await sandbox.prepare(str(core_repo), "", [])
    try:  # without explicit-only phases, generation would find nothing to run and raise Unsatisfiable
        outcome = await run_contract(sandbox, base, contract, Harness(ADAPTER, STRATEGY), max_examples=5,
                                     python=sys.executable, seeded=True)
    finally:
        await sandbox.close(base)
    assert outcome.kind == kind, outcome.reason
    assert outcome.stats["entered"] <= len(examples)


async def test_a_documented_inputs_only_contract_still_runs_a_type_correct_control(core_repo):
    # iniparser and vercanon: real findings stayed unresolved because no control input could pass.
    from nightshift.contracts.runner import run_literal_cases
    from nightshift.pipeline.contracts_stage import NO_PRECONDITION

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0], precondition="isinstance(x, str)",
                       examples=(repr("a\\b"),), revision_reason=NO_PRECONDITION)
    sandbox = UnsafeLocalSandbox()
    base = await sandbox.prepare(str(core_repo), "", [])
    try:
        outcome = await run_literal_cases(sandbox, base, contract, Harness(ADAPTER, STRATEGY), ["'ok'"],
                                          python=sys.executable)
    finally:
        await sandbox.close(base)
    assert outcome.kind == "passed", outcome.reason


def docs_only_contract(core_repo, precondition, *examples):
    from nightshift.pipeline.contracts_stage import NO_PRECONDITION

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    return replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0], precondition=precondition,
                   examples=tuple(examples), domain="", revision_reason=NO_PRECONDITION)


def test_the_failing_input_is_never_an_investigation_control(core_repo):
    # iniparser, 2026-12-04 run 2: the only documented input was the one that failed, the harness's control
    # was that same input, so the controller's only "control" failed and a real finding stayed unresolved.
    from nightshift.pipeline.contracts_stage import investigation_controls

    failing = "{'server': {'host': 'example.org', 'motd': '  welcome  '}}"
    contract = docs_only_contract(core_repo, "isinstance(x, dict)", failing)
    controls = investigation_controls(contract, failing, failing)
    assert controls and all(literal_value(c) != literal_value(failing) for c in controls)
    assert literal_value(controls[0]) == {"server": {"host": "example.org", "motd": "welcome"}}


def test_the_failing_input_is_recognised_by_value_not_spelling(core_repo):
    from nightshift.pipeline.contracts_stage import investigation_controls

    contract = docs_only_contract(core_repo, "isinstance(x, str)", '"a b "', "'ok'")
    controls = investigation_controls(contract, "'a b '", "'a b '")
    assert all(literal_value(c) != "a b " for c in controls)
    assert controls[0] == "'ok'"  # a documented input still comes first


def test_plainer_copies_of_the_failing_input_must_satisfy_the_precondition(core_repo):
    from nightshift.pipeline.contracts_stage import investigation_controls

    contract = docs_only_contract(core_repo, "isinstance(x, str) and '.' in x", "'1.2.0-rc1'")
    # stripping leaves the failing input; letters and digits only, or one letter, drop the '.' the domain needs
    assert investigation_controls(contract, "'1.2.0-rc1'", "'1.2.0-rc1'") == []


def test_a_precondition_that_rejects_every_documented_input_is_refused(tmp_path):
    # vercanon: `'.' not in x` rejected 1.0 and every other documented version, yet passed on the probe 'a'.
    bundle = versions_bundle(tmp_path)
    with pytest.raises(ValueError, match=r"rejects every input the documentation itself uses \('9.9', '1.0', 'v2.3', '1.2rc1'\)"):
        parse_contracts(versions_contract("isinstance(x, str) and '.' not in x"), bundle, "verlib", 1)


@pytest.mark.parametrize("seeded", [True, False])
async def test_seeds_run_before_generated_inputs_only_in_discovery(core_repo, seeded):
    from nightshift.contracts.render import render_test

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0], examples=("'ok'", repr("a\\b")))
    harness = Harness(ADAPTER, "def inputs():\n    return st.just('ok')\n")  # never generates a backslash
    assert ("@_example('a\\\\b')" in render_test(contract, harness, seeded=seeded)) is seeded
    sandbox = UnsafeLocalSandbox()
    base = await sandbox.prepare(str(core_repo), "", [])
    try:
        outcome = await run_contract(sandbox, base, contract, harness, max_examples=5, python=sys.executable,
                                     seeded=seeded)
    finally:
        await sandbox.close(base)
    assert outcome.kind == ("violation" if seeded else "passed"), outcome.reason
    if seeded:
        assert outcome.stats["last_failure"]["input"] == repr("a\\b")


@pytest.mark.parametrize("documented", [True, False])
async def test_a_documented_input_passes_the_domain_filter_even_in_a_replay(core_repo, documented):
    # The investigator replays a seed failure unseeded; a precondition that rejects the seed must not hide it.
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0],
                       precondition="isinstance(x, str) and chr(92) not in x".replace("chr(92)", repr("\\")),
                       examples=(repr("a\\b"),) if documented else ())
    sandbox = UnsafeLocalSandbox()
    base = await sandbox.prepare(str(core_repo), "", [])
    try:
        outcome = await run_contract(sandbox, base, contract, Harness(ADAPTER, "def inputs():\n    return st.just('a\\\\b')\n"),
                                     max_examples=5, python=sys.executable)
    finally:
        await sandbox.close(base)
    assert (outcome.kind == "violation") is documented, outcome.reason


async def test_review_rejecting_a_documented_input_drops_it_from_the_seeds(core_repo):
    from nightshift.pipeline.contracts_stage import refine_domain

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0],
                       precondition="isinstance(x, str) and len(x) < 3", examples=("'ok'", repr("long one")))
    # The precondition already rejects it, so nothing is asked of a model (there is no client).
    revised, trace = await refine_domain(None, contract, bundle, repr("long one"), control_input=None, namespace="t")
    assert trace == [] and revised.examples == ("'ok'",) and revised.version == 2
    assert revised.precondition == contract.precondition and revised.supersedes == contract.hash


def test_a_seed_that_is_not_a_literal_is_refused(core_repo):
    from nightshift.contracts.render import HarnessRejected, render_test

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0], examples=("__import__('os')",))
    with pytest.raises(HarnessRejected, match="is not a Python literal"):
        render_test(contract, Harness(ADAPTER, STRATEGY), seeded=True)


def test_precondition_may_state_a_grammar_with_re_fullmatch(core_repo):
    from nightshift.pipeline.contracts_stage import validate_predicate

    grammar = "isinstance(x, str) and re.fullmatch(r'v?[0-9]+(\\.[0-9]+)*(rc[0-9]+)?', x.strip(), re.IGNORECASE)"
    validate_predicate(grammar)
    validate_predicate("x.split('.')[0].isdigit() and x.replace('-', '').isalnum()")
    for unsafe in ("re.compile('a')", "re.__dict__", "re.sub('a', 'b', x)"):
        with pytest.raises(ValueError, match="only re.fullmatch, re.match, re.search"):
            validate_predicate(unsafe)
    with pytest.raises(ValueError, match="not a valid Python expression .*every bracket is closed"):
        validate_predicate("isinstance(x, str) and (x != ''")
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]
    [contract] = parse_contracts({"contracts": [{**record, "precondition": grammar.replace("x", "v"),
                                                 "example_input": "'v1.2rc1'"}]}, bundle, "reviewlib", 1)
    assert contract.precondition.startswith("isinstance(x, str) and re.fullmatch(")  # re is not taken for the input


async def test_rendered_test_evaluates_a_regex_precondition(tmp_path):
    from nightshift.contracts.library import BASE64_HARNESS, BASE64_ROUNDTRIP

    contract = replace(BASE64_ROUNDTRIP, precondition="re.fullmatch(rb'[a-z]*', x) is not None")
    sandbox = UnsafeLocalSandbox()
    base = await sandbox.prepare(str(tmp_path), "", [])
    try:
        outcome = await run_contract(sandbox, base, contract, BASE64_HARNESS, max_examples=20, python=sys.executable)
        assert outcome.kind == "passed", outcome.reason
        assert outcome.stats["precondition_ok"] > 0
    finally:
        await sandbox.close(base)


def test_a_roundtrip_in_the_undocumented_order_is_rejected(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]  # PROMISE states decode(encode(x)) returns x
    reversed_order = {**record, "apis": ["reviewlib.decode", "reviewlib.encode"]}
    with pytest.raises(ValueError, match=r"the documentation states decode\(encode\(...\)\), so the documented roundtrip's "
                                         r"apis are \['reviewlib.encode', 'reviewlib.decode'\]"):
        parse_contracts({"contracts": [reversed_order]}, bundle, "reviewlib", 1)


@pytest.mark.parametrize("apis", [["reviewlib.encode", "reviewlib.decode"], ["reviewlib.decode", "reviewlib.encode"]])
def test_a_documented_roundtrip_pair_is_not_accepted_as_equivalent(core_repo, apis):
    # Seen live: "loads_ini and dumps_ini are inverse functions" filed as equivalent, i.e. f(x) == g(x).
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]  # PROMISE states decode(encode(x)) returns x
    as_equivalent = {**record, "family": "equivalent", "apis": apis}
    with pytest.raises(ValueError, match=r"the documentation states decode\(encode\(...\)\): encode and decode are a "
                                         r"documented roundtrip"):
        parse_contracts({"contracts": [as_equivalent]}, bundle, "reviewlib", 1)


def test_quotes_may_differ_from_the_document_only_in_spacing():
    from nightshift.pipeline.contracts_stage import locate_quote

    document = "Canonical form: `alpha`→`a`,\n`beta`→`b`."
    assert locate_quote(document, "Canonical form: alpha → a, beta → b.") == document
    assert locate_quote(document, "Canonical form: alpha → b, beta → a.") is None


SUPPORTED_DOMAIN = ("## Guarantees\n\nRead back exactly.\n\nSupported domain:\n\n"
                    "- Keys are non-empty strings with no `=`.\n- Values have no line breaks.\n\nSee also the FAQ.\n")


def test_a_list_flattened_onto_one_line_is_still_the_document_text():
    from nightshift.pipeline.contracts_stage import locate_quote

    found = locate_quote(SUPPORTED_DOMAIN, "Supported domain: - Keys are non-empty strings with no =. - Values have no line breaks.")
    assert found == "Supported domain:\n\n- Keys are non-empty strings with no `=`.\n- Values have no line breaks."
    assert locate_quote(SUPPORTED_DOMAIN, "Supported keys are non-empty strings with no =.") is None


def test_a_numbered_list_flattened_onto_one_line_is_still_the_document_text():
    from nightshift.pipeline.contracts_stage import locate_quote

    document = "A string is supported when it is:\n\n1. an optional `v` prefix,\n2. a release.\n"
    found = locate_quote(document, "A string is supported when it is: 1. an optional v prefix, 2. a release.")
    assert found == document.strip()
    assert locate_quote(document, "A string is supported when it is: an optional w prefix") is None


def test_an_arrow_typed_in_ascii_still_quotes_the_document():
    from nightshift.pipeline.contracts_stage import locate_quote

    document = "Canonical form: `alpha`→`a`,\n`beta`→`b`.\nSee also: alpha -> beta."
    assert locate_quote(document, "Canonical form: `alpha`--> `a`, `beta`--> `b`.") == "Canonical form: `alpha`→`a`,\n`beta`→`b`."
    assert locate_quote(document, "See also: alpha → beta.") == "See also: alpha -> beta."
    assert locate_quote(document, "Canonical form: `alpha`--> `b`") is None


def test_a_rejecting_precondition_names_the_clause_that_rejects():
    # vercanon: `x.strip() == re.fullmatch(...) is not None` chains to x.strip() == <match>, always False.
    from nightshift.pipeline.contracts_stage import failing_clause

    chained = "isinstance(x, str) and x.strip() == re.fullmatch('[0-9.]+', x.strip()) is not None"
    assert failing_clause(chained, ["'1.0'"]) == (
        "; for '1.0', the clause \"x.strip() == re.fullmatch('[0-9.]+', x.strip()) is not None\" is False")
    assert failing_clause("isinstance(x, str) and x[5] == 'a'", ["'1.0'"]).endswith("\"x[5] == 'a'\" raises IndexError: string index out of range")
    assert failing_clause("isinstance(x, str)", ["'1.0'"]) == failing_clause(chained, []) == ""


def test_a_precondition_that_raises_names_the_error(core_repo):
    # Seen live on iniparser, three times: `for k in x[s].keys()` outside the generator that binds s.
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]
    scoped = {**record, "precondition": "isinstance(x, str) and all(c for c in x) and all(c for c in c)"}
    with pytest.raises(ValueError, match="accepts no input.*evaluating it raised NameError: name 'c' is not defined"):
        parse_contracts({"contracts": [scoped]}, bundle, "reviewlib", 1)


def test_a_misquoted_excerpt_is_refused_with_the_passage_it_was_closest_to(core_repo):
    # Seen live: "Supported domain:" and its first bullet merged into "Supported section names ...",
    # twice, because the refusal never showed the model the text it had misquoted.
    from nightshift.pipeline.contracts_stage import closest_passage, locate_quote

    misquote = "Supported keys are non-empty strings with no =. Values have no line breaks."
    near = closest_passage(SUPPORTED_DOMAIN, misquote)
    assert near == "Supported domain:\n\n- Keys are non-empty strings with no `=`.\n- Values have no line breaks."
    assert locate_quote(SUPPORTED_DOMAIN, near) == near
    assert closest_passage(SUPPORTED_DOMAIN, "The frobnicator caches every request for ten minutes.") is None

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]
    source = record["evidence"][0]["source"]
    sentence = bundle.documents[source].text.strip().splitlines()[-1]
    garbled = {**record, "evidence": [{"source": source, "excerpt": "Also, " + sentence.lower()}]}
    with pytest.raises(ValueError, match="the closest passage in .* reads"):
        parse_contracts({"contracts": [garbled]}, bundle, "reviewlib", 1)


@respx.mock
async def test_control_input_the_precondition_rejects_is_sent_back_to_lightning(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import generate_harness

    def respond(request):
        payload = {"adapter_source": ADAPTER, "strategy_source": STRATEGY, "control_input": "['ok']"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, index = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0]
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        approved, _, feedback = await generate_harness(client, contract, index, namespace="t")
    finally:
        await client.aclose()
    assert approved is None
    assert "control_input \"['ok']\" is not accepted by the precondition 'isinstance(x, str)'" in feedback


@respx.mock
@pytest.mark.parametrize("control, approved", [("'ok'", True), ("'other'", False)])
async def test_a_documented_input_is_an_accepted_control_whatever_the_precondition(core_repo, tmp_path, control, approved):
    # A contract with no usable precondition (False) can only be controlled by a documented input.
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import NO_PRECONDITION, generate_harness

    def respond(request):
        system = json.loads(request.content)["messages"][0]["content"]
        payload = ({"adapter_source": ADAPTER, "strategy_source": STRATEGY, "control_input": control}
                   if system == HARNESS_SYSTEM else
                   {"calls_declared_apis": True, "strategy_type_matches": True, "strategy_generates": True, "reason": "ok"})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, index = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = replace(parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0], precondition="False",
                       examples=("'ok'", repr("a\\b")), revision_reason=NO_PRECONDITION)
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        result, _, feedback = await generate_harness(client, contract, index, namespace="t")
    finally:
        await client.aclose()
    assert (result is not None) is approved, feedback
    if not approved:
        assert "or one of the documented inputs 'ok', 'a\\\\b'" in feedback


def test_a_precondition_over_the_wrong_type_is_refused(tmp_path):
    # iniparser: a precondition over INI text (isinstance(x, str) ...) for dumps_ini, which takes a dict, so
    # the investigator could run no passing control and a real finding stayed unresolved.
    repo = tmp_path / "envlib-repo"
    (repo / "envlib").mkdir(parents=True)
    (repo / "envlib/__init__.py").write_text('def dump(m: dict) -> str:\n    """Dump."""\n    return ""\n\n'
                                            'def parse(text: str) -> dict:\n    """Parse."""\n    return {}\n')
    sentence = "For any mapping m, parse(dump(m)) == m."
    (repo / "README.md").write_text(f"# envlib\n\n{sentence}\n")
    bundle, _ = build_documentation(repo, "envlib", "a" * 40)
    record = {"contract_id": "envlib.roundtrip", "family": "roundtrip", "apis": ["envlib.dump", "envlib.parse"],
              "claim": sentence, "evidence": [{"source": "README.md", "excerpt": sentence}],
              "precondition": "isinstance(x, str) and len(x) > 0", "example_input": "'A=1'"}
    with pytest.raises(ValueError, match=r"accepts no dict, but x is the input to envlib.dump, which takes a dict; for "
                                         r"\{'a': 'b'\}, the clause 'isinstance\(x, str\)' is False"):
        parse_contracts({"contracts": [record]}, bundle, "envlib", 1)
    [kept] = parse_contracts({"contracts": [{**record, "precondition": "isinstance(x, dict)"}]}, bundle, "envlib", 1)
    assert kept.examples == ()  # the str example of a dict API is not a seed


def test_direction_is_checked_against_the_whole_cited_document(core_repo):
    (core_repo / "README.md").write_text("# reviewlib\nencode writes a supported string as text.\n\n"
                                         "Guarantee: decode(encode(x)) == x for supported strings.\n")
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]
    describing = {**record, "apis": ["reviewlib.decode", "reviewlib.encode"],
                  "claim": "for supported text, encode(decode(text)) == text",
                  "evidence": [{"source": "README.md", "excerpt": "encode writes a supported string as text."}]}
    with pytest.raises(ValueError, match=r"the documentation states decode\(encode\(...\)\)"):
        parse_contracts({"contracts": [describing]}, bundle, "reviewlib", 1)


def test_a_guarantee_for_supported_inputs_cannot_have_precondition_true(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = contract_payload()["contracts"]  # PROMISE: "For supported strings, ..."
    with pytest.raises(ValueError, match="holds only for supported inputs, so the precondition cannot be True"):
        parse_contracts({"contracts": [{**record, "precondition": "True"}]}, bundle, "reviewlib", 1)


@respx.mock
async def test_harness_code_is_compiled_before_it_runs(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import generate_harness

    repeated = "def inputs():\n    return st.text(st.characters(exclude_characters='a', exclude_characters='b'))\n"

    def respond(request):
        payload = {"adapter_source": ADAPTER, "strategy_source": repeated, "control_input": repr("ok")}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, index = build_documentation(core_repo, "reviewlib", "a" * 40)
    contract = parse_contracts(contract_payload(), bundle, "reviewlib", 1)[0]
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        approved, _, feedback = await generate_harness(client, contract, index, namespace="t")
    finally:
        await client.aclose()
    assert approved is None and "strategy_source line 2: keyword argument repeated" in feedback


def test_investigator_accepts_only_claims_the_documentation_makes():
    from nightshift.pipeline.investigator import investigate_system

    assert "Accept only when the\ndocumentation makes the contract's claim itself" in investigate_system(False)


@respx.mock
async def test_a_hinted_pair_without_a_contract_gets_one_repair_turn(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import extract_contracts

    shout = "shout_fast(s) returns exactly shout(s) for any str s."
    with (core_repo / "reviewlib/__init__.py").open("a") as module:
        module.write('\ndef shout(s: str) -> str:\n    return s.upper()\n\ndef shout_fast(s: str) -> str:\n    return s.upper()\n')
    with (core_repo / "README.md").open("a") as readme:
        readme.write(shout + "\n")
    [good] = contract_payload()["contracts"]
    equivalent = {**good, "contract_id": "reviewlib.same", "family": "equivalent", "apis": ["reviewlib.shout", "reviewlib.shout_fast"],
                  "claim": shout, "evidence": [{"source": "README.md", "excerpt": shout}], "precondition": "isinstance(x, str)"}
    seen = []

    def respond(request):
        seen.append(json.loads(request.content)["messages"])
        contracts = [good] if len(seen) == 1 else [good, equivalent]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"contracts": contracts})}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    assert any(set(h["apis"]) == {"reviewlib.shout", "reviewlib.shout_fast"} for h in bundle.pair_hints)
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        contracts, _ = await extract_contracts(client, bundle, "reviewlib", 4, namespace="t")
    finally:
        await client.aclose()
    assert [c.contract_id for c in contracts] == ["reviewlib.roundtrip", "reviewlib.same"]
    assert len(seen) == 2 and "These API pairs have no contract" in seen[1][-1]["content"]
    assert "These contracts were dropped" not in seen[1][-1]["content"]


# --- the structured domain (2026-12-04): the model states restrictions, the controller writes the code ----------

# Generates "o", "k" and backslashes, so the reviewlib defect (encode drops backslashes) is reached at once.
OK_OR_BACKSLASH = {"type": "str", "rules": [{"pattern": r"[ok\\]{1,4}"}]}


def domain_payload(domain, **changes):
    [record] = contract_payload()["contracts"]
    record = {key: value for key, value in record.items() if key != "precondition"}
    return {"contracts": [{**record, "domain": domain, **changes}]}


def test_a_domain_is_compiled_into_the_precondition(core_repo):
    from nightshift.contracts import domain as domains

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [contract] = parse_contracts(domain_payload({"type": "string", "rules": ["no line breaks"]},
                                                unmodeled=["values are short"]), bundle, "reviewlib", 1)
    assert json.loads(contract.domain) == {"type": "str", "rules": ["no_line_breaks"]}
    assert contract.precondition == domains.compile_precondition(domains.loads(contract.domain))
    assert contract.examples == (repr("ok"),)
    assert "unmodeled restriction: values are short" in contract.exclusions


@pytest.mark.parametrize("domain, refusal", [
    ({"type": "str"}, "the domain states only types: add each documented restriction as a rule"),
    ({"type": "dict", "keys": "str", "values": {"type": "str", "rules": ["non_empty"]}},
     "the domain describes x, the input to reviewlib.encode, which takes a str, but its type is 'dict'"),
    ({"type": "str", "rules": ["sorted"]}, "domain: unknown str rule 'sorted'"),
    ({"type": "str", "rules": [{"pattern": "[0-9]+"}, {"excludes": "0123456789"}]}, "accepts no input"),
])
def test_a_domain_that_cannot_state_the_documented_one_is_refused(core_repo, domain, refusal):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    rejected = []
    with pytest.raises(ValueError, match="no valid contracts"):
        parse_contracts(domain_payload(domain), bundle, "reviewlib", 1, rejected=rejected)
    assert refusal in rejected[0], rejected


@respx.mock
async def test_a_contract_with_a_domain_runs_the_compiled_harness_without_a_harness_model(core_repo, tmp_path):
    script = ScriptedCore(domain=OK_OR_BACKSLASH)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(replace(core_config(core_repo, tmp_path, airgapped=True), max_examples=60),
                                       client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    [finding] = payload["findings"]
    assert finding["status"] == "ai_reviewed"
    assert "\\" in literal_value(payload["campaigns"][0]["stats"]["last_failure"]["input"])
    systems = {messages[0]["content"] for messages in script.contexts}
    assert HARNESS_SYSTEM not in systems and ADAPTER_REVIEW_SYSTEM not in systems
    approval = payload["harness_approvals"][0]
    assert approval["compiled"] is True and approval["contract_hash"] == finding["contract"]["hash"]
    harness = json.loads(next((tmp_path / "runs" / payload["run_id"] / "harnesses").glob("*.json")).read_text())
    assert "st.from_regex" in harness["strategy_source"] and "reviewlib.encode(x)" in harness["adapter_source"]


@respx.mock
async def test_an_input_outside_a_domain_adds_one_rule_and_recompiles_the_strategy(core_repo, tmp_path):
    script = ScriptedCore(domain=OK_OR_BACKSLASH, decision="reject", outside_domain=True)
    respx.post(url__regex=r".*/chat/completions").mock(side_effect=script)
    client = model_client(tmp_path)
    try:
        payload = await run_nightshift(replace(core_config(core_repo, tmp_path, airgapped=True), max_examples=60),
                                       client, UnsafeLocalSandbox())
    finally:
        await client.aclose()
    assert payload["stopped_reason"] is None, payload["errors"]
    [revised] = payload["contracts"]
    assert revised["version"] == 2
    assert {"excludes": "\\"} in json.loads(revised["domain"])["rules"]
    assert any(m[0]["content"] == DOMAIN_RULE_SYSTEM for m in script.contexts)
    assert not any(m[0]["content"] == DOMAIN_SYSTEM for m in script.contexts)
    # The narrowed contract's extra variant ran with a strategy compiled from the revised domain: no backslash.
    harnesses = sorted((tmp_path / "runs" / payload["run_id"] / "harnesses").glob("*.json"))
    assert len(harnesses) == 2
    assert "exclude_characters='\\\\'" in json.loads(harnesses[-1].read_text())["strategy_source"]
    assert all(c["kind"] == "passed" for c in payload["campaigns"][1:]), payload["campaigns"]


@respx.mock
async def test_a_structured_rule_must_exclude_the_input_and_keep_documented_inputs(core_repo, tmp_path):
    from nightshift.config import build_models
    from nightshift.pipeline.contracts_stage import refine_domain

    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [contract] = parse_contracts(domain_payload({"type": "str", "rules": ["no_line_breaks"]}), bundle, "reviewlib", 1)
    evidence = [{"source": "README.md", "excerpt": PROMISE}]
    replies = [{"part": "x", "rule": "non_empty", "evidence": evidence},  # still admits 'a\\b'
               {"part": "x", "rule": {"excludes": "\\o"}, "evidence": evidence},  # also excludes the documented 'ok'
               {"part": "x", "rule": {"excludes": "\\"}, "evidence": evidence}]
    seen = []

    def respond(request):
        seen.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(replies[len(seen) - 1])}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=respond)
    client = NemotronClient(Settings("offline", 1, tmp_path / "c", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        first, trace = await refine_domain(client, contract, bundle, repr("a\\b"), control_input=repr("ok"), namespace="t")
        second, _ = await refine_domain(client, contract, bundle, repr("a\\b"), control_input=repr("ok"),
                                        namespace="t", variant=2)
    finally:
        await client.aclose()
    assert "with that rule the domain still accepts 'a\\\\b'" in seen[1][-1]["content"]
    assert first is None  # its repair excluded the documented input 'ok'
    assert "that rule also excludes 'ok', an input the documentation supports" in trace[-1].escalation_reason
    assert second.version == 2 and {"excludes": "\\"} in json.loads(second.domain)["rules"]
    assert precondition_results_of(second, [repr("a\\b"), repr("ok")]) == [False, True]


def precondition_results_of(contract, literals):
    from nightshift.pipeline.contracts_stage import precondition_results
    return precondition_results(contract.precondition, literals)


async def test_investigator_tool_arguments_are_read_as_meant(core_repo):
    # 127 of 415 investigator calls in the benchmark runs failed validation, mostly for these three spellings.
    tools = await make_tools(core_repo)
    try:
        wide = await tools.execute("inspect_doc_and_source", {"symbol": "encode", "start_line": 1, "end_line": 200},
                                   "Read the whole function")
        assert json.loads(wide["result"])["symbol"] == "reviewlib.encode"
        unquoted = await tools.execute("run_control_input", {"adapter_id": tools.contract.hash, "input_literal": "ok"},
                                       "Does a plain word pass?")
        assert json.loads(unquoted["result"])["kind"] == "passed" and tools.result.control == repr("ok")
        call = await tools.execute("run_control_input", {"adapter_id": tools.contract.hash, "input_literal": "len('x')"},
                                   "An expression is still not an input")
        assert json.loads(call["result"])["error"] == "ValueError" and json.loads(call["result"])["submitted"] is False
    finally:
        await tools.sandbox.close(tools.base_env)


def test_an_api_is_never_equivalent_to_itself_and_a_prose_pattern_is_named(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    rejected = []
    selfsame = domain_payload({"type": "str", "rules": ["no_line_breaks"]}, family="equivalent",
                              apis=["reviewlib.encode", "reviewlib.encode"])
    with pytest.raises(ValueError, match="no valid contracts"):
        parse_contracts(selfsame, bundle, "reviewlib", 1, rejected=rejected)
    assert "reviewlib.encode always equals itself" in rejected[0]
    # Two documented inputs that a pattern written as a description rejects: the refusal names the pattern.
    (core_repo / "README.md").write_text("# reviewlib\n" + PROMISE + "\nExamples: `ok`, `k o`.\n")
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    rejected = []
    with pytest.raises(ValueError, match="no valid contracts"):
        parse_contracts(domain_payload({"type": "str", "rules": [{"pattern": "text without backslashes"}]}),
                        bundle, "reviewlib", 1, rejected=rejected)
    assert "the pattern 'text without backslashes' does not match the documented input 'ok'" in rejected[0]


def test_a_contract_without_a_domain_is_asked_for_one_and_one_documented_input_binds_a_domain(core_repo):
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    [record] = domain_payload({"type": "str"})["contracts"]
    del record["domain"]
    rejected = []
    with pytest.raises(ValueError, match="no valid contracts"):
        parse_contracts({"contracts": [record]}, bundle, "reviewlib", 1, rejected=rejected)
    assert 'the contract has no "domain"' in rejected[0] and "precondition" not in rejected[0]
    # The README's one example; a domain that rejects it describes some other input.
    (core_repo / "README.md").write_text("# reviewlib\n" + PROMISE + "\n```python\nencode('a b/c')\n```\n")
    bundle, _ = build_documentation(core_repo, "reviewlib", "a" * 40)
    rejected = []
    with pytest.raises(ValueError, match="no valid contracts"):
        parse_contracts(domain_payload({"type": "str", "rules": [{"pattern": "%[0-9A-F]{2}"}]}, example_input="'%41'"),
                        bundle, "reviewlib", 1, rejected=rejected)
    assert "the domain rejects every input the documentation itself uses ('a b/c')" in rejected[0]
