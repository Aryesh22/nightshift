"""Tests for the paired evaluation harness, answer-key scoring and metric calculations."""

import json
from pathlib import Path

import httpx
import pytest
import respx

import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nightshift.eval import (
    EvalTask, EvaluationResult, apply_answer_key, compute_metrics, load_manifest, materialize_task,
    run_paired_evaluation,
)
from nightshift.llm import Budget
from nightshift.sandbox.local import UnsafeLocalSandbox
from scripts.run_evaluation import main

BUNDLED = REPO_ROOT / "benchmarks" / "manifest.json"


def test_compute_metrics_cost_per_validated_is_none_with_zero_findings():
    task = EvalTask(
        task_id="empty-task",
        repo_url="https://example.com/repo",
        package="empty",
        known_defects=("some_bug",),
        hard_negatives=(),
    )
    report = {
        "run_id": "r1",
        "mode": "core",
        "stats": {"cost_usd": 0.50, "tavily_credits": 0.0},
        "findings": [],
    }
    metrics = compute_metrics("core", [report], [task])
    assert metrics.validated_findings == 0
    assert metrics.cost_per_validated_finding is None
    assert metrics.report_precision == 0.0
    assert metrics.known_defect_recall == 0.0
    assert metrics.false_positive_rate == 0.0
    assert metrics.tavily_credits == 0.0
    assert metrics.total_spend_usd == 0.50


def test_compute_metrics_detects_false_positives_and_recalls():
    task = EvalTask(
        task_id="t1",
        repo_url="https://example.com/repo",
        package="pkg",
        known_defects=("planted_leak", "buffer_overflow"),
        hard_negatives=("invalid_domain_input",),
    )
    # System report finding 1 real bug and 1 hard negative incorrectly accepted
    report = {
        "run_id": "r1",
        "mode": "baseline",
        "stats": {"cost_usd": 1.20, "tavily_credits": 0.0},
        "findings": [
            {
                "id": "f1",
                "title": "planted_leak detected",
                "status": "ai_reviewed",
                "expected": "memory does not leak",
                "repro": "leak_test()",
            },
            {
                "id": "f2",
                "title": "invalid_domain_input crashes",
                "status": "ai_reviewed",
                "expected": "graceful handling",
                "repro": "call_invalid()",
            },
        ],
        "campaigns": [{"reach_rate": 0.60}, {"reach_rate": 0.80}],
    }
    metrics = compute_metrics("baseline", [report], [task])
    assert metrics.total_findings == 2
    assert metrics.validated_findings == 1  # only planted_leak, since invalid_domain_input was a hard negative
    assert metrics.report_precision == 0.5  # 1 / 2
    assert metrics.known_defect_recall == 0.5  # 1 / 2 known defects exposed
    assert metrics.false_positive_rate == 1.0  # 1 / 1 hard negatives incorrectly retained
    assert metrics.cost_per_validated_finding == 1.20
    assert metrics.valid_input_rate == 0.70  # average reach_rate (0.6 + 0.8) / 2


def test_load_manifest_parses_json(tmp_path):
    manifest_data = {
        "manifest": "pbt-bench-subset",
        "tasks": [
            {
                "task_id": "task-01",
                "repo_url": "https://github.com/example/lib",
                "package": "lib",
                "ref": "v1.0",
                "known_defects": ["bug_a", "bug_b"],
                "hard_negatives": ["false_alarm_1"],
                "budget_usd": 2.5,
            }
        ]
    }
    manifest_file = tmp_path / "tasks.json"
    manifest_file.write_text(json.dumps(manifest_data))

    tasks = load_manifest(manifest_file)
    assert len(tasks) == 1
    t = tasks[0]
    assert t.task_id == "task-01"
    assert t.repo_url == "https://github.com/example/lib"
    assert t.package == "lib"
    assert t.ref == "v1.0"
    assert t.known_defects == ("bug_a", "bug_b")
    assert t.hard_negatives == ("false_alarm_1",)
    assert t.budget_usd == 2.5


def test_bundled_manifest_resolves_tasks_and_fixes():
    tasks = load_manifest(BUNDLED)
    assert [t.task_id for t in tasks] == ["toycodec", "envcodec", "vercanon", "iniparser", "urlcanon"]
    for task in tasks:
        assert Path(task.path).is_dir()
        assert all(Path(p).is_dir() for p in task.fixes.values())
        assert set(task.fixes) == set(task.known_defects)
    assert [t.task_id for t in tasks if t.negative_control] == ["urlcanon"]


def test_materialized_task_is_a_git_repo_without_the_answer_key(tmp_path):
    task = next(t for t in load_manifest(BUNDLED) if t.task_id == "toycodec")
    ready = materialize_task(task, tmp_path)
    repo = Path(ready.repo_url.removeprefix("file://"))
    assert (repo / ".git").is_dir() and (repo / "toycodec" / "__init__.py").is_file()
    files = {p.name for p in repo.rglob("*") if ".git" not in p.parts}
    assert "fixes" not in files and "manifest.json" not in files


TRUE_POSITIVE = "import toycodec\nd = {'a': ' x'}\nassert toycodec.decode(toycodec.encode(d)) == d\n"
FALSE_ALARM = "import toycodec\nd = {'a=b': 'c'}\nassert toycodec.decode(toycodec.encode(d)) == d\n"
NOT_REPRODUCIBLE = "import toycodec\nassert toycodec.slugify('a') == 'a'\n"


def claimed(identifier, repro):
    return {"id": identifier, "title": identifier, "status": "ai_reviewed", "repro": repro,
            "expected": "", "contract": {"contract_id": "c", "claim": ""}}


async def test_answer_key_replays_repros_against_shipped_and_fixed_code(tmp_path):
    task = materialize_task(next(t for t in load_manifest(BUNDLED) if t.task_id == "toycodec"), tmp_path)
    report = {"findings": [claimed("tp", TRUE_POSITIVE), claimed("fa", FALSE_ALARM),
                           claimed("nr", NOT_REPRODUCIBLE),
                           {**claimed("rej", TRUE_POSITIVE), "status": "rejected"}],
              "stats": {"cost_usd": 0.3}}
    await apply_answer_key(UnsafeLocalSandbox(), task, report, python=sys.executable)
    keys = {f["id"]: f.get("answer_key") for f in report["findings"]}
    assert keys["tp"] == {"verdict": "true_positive", "exposes": ["decode-strips-value-whitespace"]}
    assert keys["fa"] == {"verdict": "false_alarm", "exposes": []}
    assert keys["nr"] == {"verdict": "not_reproducible", "exposes": []}
    assert keys["rej"] is None  # rejected findings are not claims

    metrics = compute_metrics("core", [report], [task])
    assert (metrics.claimed_findings, metrics.validated_findings, metrics.false_alarms) == (3, 1, 2)
    assert metrics.known_defect_recall == 0.5
    assert metrics.cost_per_validated_finding == 0.3


def test_any_claim_on_a_negative_control_is_a_false_positive():
    control = EvalTask("urlcanon", "file:///x", "urlcanon", negative_control=True)
    buggy = EvalTask("toycodec", "file:///y", "toycodec", known_defects=("d1",))
    clean_report = {"findings": [{**claimed("f", "x"), "answer_key": {"verdict": "false_alarm", "exposes": []}}]}
    buggy_report = {"findings": [{**claimed("g", "y"), "answer_key": {"verdict": "true_positive", "exposes": ["d1"]}}]}
    metrics = compute_metrics("baseline", [buggy_report, clean_report], [buggy, control])
    assert metrics.false_positive_rate == 1.0 and metrics.negatives_total == 1
    assert metrics.validated_findings == 1 and metrics.known_defect_recall == 1.0
    assert compute_metrics("core", [buggy_report, {"findings": []}], [buggy, control]).false_positive_rate == 0.0


async def test_each_run_gets_a_matched_budget_and_spend_rolls_up(tmp_path, monkeypatch):
    seen = []

    async def fake_run(config, client, sandbox, mode=None, **kwargs):
        seen.append((config.mode, client.budget.limit_usd, config.airgapped, config.online_lookup))
        client.budget.spent_usd += 0.1
        return {"findings": [], "stats": {"cost_usd": 0.1}}

    class Client:
        budget = Budget(1.0)

    monkeypatch.setattr("nightshift.eval.run_nightshift", fake_run)
    tasks = [EvalTask("a", "file:///a", "a", budget_usd=0.25), EvalTask("b", "file:///b", "b", budget_usd=0.4)]
    client = Client()
    result = await run_paired_evaluation(tasks, client, object(), runs_dir=tmp_path)
    assert seen == [("baseline", 0.25, True, False), ("core", 0.25, True, False),
                    ("baseline", 0.4, True, False), ("core", 0.4, True, False)]
    assert client.budget.spent_usd == pytest.approx(0.4)
    assert result.core.total_spend_usd == pytest.approx(0.2)


def test_run_evaluation_cli_requires_a_task_source_and_a_key(monkeypatch):
    with pytest.raises(SystemExit):
        main([])
    monkeypatch.setattr("nightshift.config.Settings.from_env",
                        classmethod(lambda cls: cls("", 1.0, Path("c"), Path("r"))))
    from nightshift.config import API_KEY_ENV  # OPENROUTER_API_KEY or NVIDIA_API_KEY, per the active profile

    with pytest.raises(SystemExit, match=API_KEY_ENV):
        main(["--fixtures", "--tasks", "toycodec"])
    with pytest.raises(SystemExit, match="unknown task"):
        main(["--fixtures", "--tasks", "nope"])


def _scripted_toycodec_model(request):
    """Plays the Core roles for toycodec; any Baseline prompt is refused like an outage."""
    from nightshift.pipeline.contracts_stage import ADAPTER_REVIEW_SYSTEM, CONTRACT_SYSTEM, HARNESS_SYSTEM
    from nightshift.pipeline.investigator import INVESTIGATE_PREAMBLE

    body = json.loads(request.content)
    system = body["messages"][0]["content"]
    if system == CONTRACT_SYSTEM:
        payload = {"contracts": [{
            "contract_id": "toycodec.roundtrip", "family": "roundtrip", "apis": ["toycodec.encode", "toycodec.decode"],
            "claim": "decode(encode(d)) == d for str-to-str dicts",
            "evidence": [{"source": "README.md",
                          "excerpt": "for any dict `d` with str keys and str values, `decode(encode(d)) == d`."}],
            "precondition": "isinstance(x, dict)", "example_input": "{'a': 'b'}",
            "equivalence": "exact", "status": "explicit"}]}
    elif system == HARNESS_SYSTEM:
        payload = {"adapter_source": "import toycodec\ndef forward(x):\n    return toycodec.encode(x)\n"
                                     "def backward(x):\n    return toycodec.decode(x)\n",
                   "strategy_source": "def inputs():\n    return st.sampled_from([{'a': ' x'}])\n",
                   "control_input": "{'a': 'b'}"}
    elif system == ADAPTER_REVIEW_SYSTEM:
        payload = {"approved": True, "reason": "direct calls to the declared pair"}
    elif system.startswith(INVESTIGATE_PREAMBLE):
        initial = json.loads(body["messages"][1]["content"])
        turn = sum(m["role"] == "assistant" for m in body["messages"])
        actions = [
            {"tool": "run_control_input", "arguments": {"adapter_id": initial["adapter_id"], "input_literal": "{'a': 'b'}"},
             "question": "Does a normal mapping round-trip here?"},
            {"tool": "inspect_doc_and_source", "arguments": {"symbol": "toycodec.decode"},
             "question": "Do the docs promise value whitespace survives?"},
        ]
        payload = actions[turn] if turn < len(actions) else {
            "verdict": "accept", "reason": "replays, control and docs agree", "check_ids": [0, 1, 2]}
    else:
        raise httpx.ConnectError("baseline prompt refused in this test", request=request)
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 10}})


@respx.mock
async def test_end_to_end_core_finding_is_scored_true_positive_by_the_answer_key(tmp_path):
    from nightshift.config import Settings, build_models
    from nightshift.llm import NemotronClient, ResponseCache

    respx.post(url__regex=r".*/chat/completions").mock(side_effect=_scripted_toycodec_model)
    task = next(t for t in load_manifest(BUNDLED) if t.task_id == "toycodec")
    task = EvalTask(**{**task.to_dict(), "variants_per_target": 1, "max_examples": 5, "max_targets": 1})
    client = NemotronClient(Settings("offline", 1.0, tmp_path / "cache", tmp_path), cache=ResponseCache(":memory:"),
                            models=build_models("free"), max_retries=0)
    try:
        result = await run_paired_evaluation([task], client, UnsafeLocalSandbox(), runs_dir=tmp_path,
                                             python=sys.executable)
    finally:
        await client.aclose()
    core = result.task_reports["toycodec"]["core"]
    reviewed = [f for f in core["findings"] if f["status"] == "ai_reviewed"]
    assert len(reviewed) == 1, core.get("stopped_reason")
    assert reviewed[0]["answer_key"] == {"verdict": "true_positive", "exposes": ["decode-strips-value-whitespace"]}
    assert result.core.validated_findings == 1 and result.core.known_defect_recall == 0.5
    assert result.baseline.claimed_findings == 0
    assert result.task_reports["toycodec"]["baseline"]["stopped_reason"].startswith("infrastructure")


async def test_stopped_runs_are_impossible_to_miss_in_the_summary(tmp_path, monkeypatch):
    async def stopped_run(config, client, sandbox, mode=None, **kwargs):
        return {"findings": [], "stats": {"cost_usd": 0.0}, "stopped_reason": f"infrastructure: SandboxError: {mode} down"}

    class Client:
        budget = Budget(1.0)

    monkeypatch.setattr("nightshift.eval.run_nightshift", stopped_run)
    result = await run_paired_evaluation([EvalTask("a", "file:///a", "a")], Client(), object(), runs_dir=tmp_path)
    assert (result.core.runs, result.core.stopped_runs) == (1, 1)
    markdown = result.to_markdown()
    assert "Incomplete: 2 of 2 runs stopped early" in markdown
    assert "- a / core: infrastructure: SandboxError: core down" in markdown
    assert "| Runs completed | 0/1 | 0/1 |" in markdown


def test_evaluation_checks_the_sandbox_before_any_model_call(monkeypatch):
    from nightshift.sandbox import SandboxError
    import scripts.run_evaluation as script

    class DownSandbox:
        async def check(self):
            raise SandboxError("Docker is not reachable")

    monkeypatch.setattr("nightshift.config.Settings.from_env",
                        classmethod(lambda cls: cls("key", 1.0, Path("c"), Path("r"))))
    monkeypatch.setattr(script, "get_sandbox", lambda name: DownSandbox())
    monkeypatch.setattr("nightshift.llm.NemotronClient.__init__",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("model client created before preflight")))
    with pytest.raises(SystemExit, match="sandbox not ready: Docker is not reachable"):
        main(["--fixtures", "--tasks", "toycodec"])


def test_repeated_evaluations_report_each_defect_as_k_of_n():
    from nightshift.eval import repeats_markdown, summarize_repeats

    tasks = [EvalTask("codec", "file:///codec", "codec", known_defects=("strip", "slug")),
             EvalTask("ver", "file:///ver", "ver", known_defects=("prerelease",)),
             EvalTask("clean", "file:///clean", "clean", negative_control=True)]

    def run(exposed, false_alarms=0):
        core = compute_metrics("core", [], tasks)
        core.exposed_defects, core.known_defects_total = sorted(exposed), 3
        core.known_defect_recall, core.false_alarms = len(exposed) / 3, false_alarms
        return EvaluationResult("bench", [t.task_id for t in tasks], compute_metrics("baseline", [], tasks), core)

    summary = summarize_repeats([run({"codec:strip", "codec:slug"}), run({"codec:slug"}, false_alarms=1),
                                 run({"codec:strip", "codec:slug"})], tasks)
    core = summary["systems"]["core"]
    # A defect no run found is still listed, as 0/3.
    assert core["per_defect"] == {"codec:slug": 3, "codec:strip": 2, "ver:prerelease": 0}
    assert core["reliably_found"] == ["codec:slug", "codec:strip"]
    assert core["false_alarms_per_run"] == [0, 1, 0] and core["mean_recall"] == round(5 / 9, 4)
    text = repeats_markdown(summary)
    assert "| ver:prerelease | 0/3 | 0/3 |" in text and "| Reliably found | 0/3 | 2/3 |" in text
