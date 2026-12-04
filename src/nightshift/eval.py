"""Paired evaluation: Baseline vs. Nightshift Core on the same tasks and budgets.

Each task runs once per mode with its own matched USD allowance and with external
retrieval disabled (air-gapped), so neither system can look up answers.

Scoring:
- Tasks with reference fixes (the bundled benchmark in benchmarks/) are scored by
  replay. A reported finding is a true positive only if its repro fails on the shipped
  code and passes once a known defect is fixed; otherwise it is a false alarm.
- Tasks without fixes fall back to matching known-defect names in the finding text,
  which is weaker and should be checked by a person before any number is quoted.
- A task marked `negative_control` has no known defects; any claimed finding there is
  a false positive.

Metrics: report precision, known-defect recall, false-positive rate (negative controls
and named hard negatives that were retained), false alarms, cost per validated finding
(undefined with zero), valid-input rate and Tavily credits.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Sequence

from nightshift.llm import Budget, NemotronClient
from nightshift.pipeline.run import RunConfig, run_nightshift
from nightshift.sandbox import SandboxError, SandboxExecutor

CLAIMED = ("human_validated", "maintainer_confirmed", "ai_reviewed")
ANSWER_KEY_REPRO = "nightshift_answer_key.py"


@dataclass
class EvalTask:
    task_id: str
    repo_url: str
    package: str
    ref: str = "main"
    library: str = ""
    doc_paths: tuple[str, ...] = ("README.md",)
    known_defects: tuple[str, ...] = ()
    hard_negatives: tuple[str, ...] = ()
    setup_cmds: tuple[str, ...] = ()
    budget_usd: float = 1.0
    variants_per_target: int = 2
    max_targets: int = 12
    max_examples: int = 200
    # defect id -> directory whose files overlay the repo to fix only that defect
    fixes: dict[str, str] = field(default_factory=dict)
    negative_control: bool = False
    path: str = ""  # local source directory to materialize as a git repo

    @classmethod
    def from_dict(cls, d: dict, *, base_dir: Path | None = None) -> EvalTask:
        def resolve(p: str) -> str:
            return str((base_dir / p).resolve()) if base_dir is not None and p else p

        return cls(
            task_id=d["task_id"],
            repo_url=d.get("repo_url", ""),
            package=d["package"],
            ref=d.get("ref", "main"),
            library=d.get("library", d.get("package", "")),
            doc_paths=tuple(d.get("doc_paths", ["README.md"])),
            known_defects=tuple(d.get("known_defects", [])),
            hard_negatives=tuple(d.get("hard_negatives", [])),
            setup_cmds=tuple(d.get("setup_cmds", [])),
            budget_usd=float(d.get("budget_usd", 1.0)),
            variants_per_target=int(d.get("variants_per_target", 2)),
            max_targets=int(d.get("max_targets", 12)),
            max_examples=int(d.get("max_examples", 200)),
            fixes={k: resolve(v) for k, v in d.get("fixes", {}).items()},
            negative_control=bool(d.get("negative_control", False)),
            path=resolve(d.get("path", "")),
        )

    def to_dict(self) -> dict:
        return asdict(self)


def load_manifest(path: Path | str) -> list[EvalTask]:
    path = Path(path)
    raw = json.loads(path.read_text())
    tasks_data = raw.get("tasks", raw) if isinstance(raw, dict) else raw
    if not isinstance(tasks_data, list):
        raise ValueError("manifest must be a list of tasks or an object with a 'tasks' list")
    tasks = [EvalTask.from_dict(t, base_dir=path.parent) for t in tasks_data]
    for task in tasks:
        if not task.repo_url and not task.path:
            raise ValueError(f"task {task.task_id!r} needs a repo_url or a local path")
        unknown = set(task.fixes) - set(task.known_defects)
        if unknown:
            raise ValueError(f"task {task.task_id!r} has fixes for undeclared defects: {sorted(unknown)}")
    return tasks


def materialize_task(task: EvalTask, work_dir: Path) -> EvalTask:
    """Copy a local task directory into a fresh one-commit git repository.

    Only the task's own files are copied: the answer key (manifest, fixes) stays outside.
    """
    if not task.path:
        return task
    dest = work_dir / task.task_id
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(task.path, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
    env_args = ["-c", "user.name=nightshift-benchmark", "-c", "user.email=benchmark@nightshift.invalid",
                "-c", "commit.gpgsign=false"]
    for command in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                    ["git", *env_args, "commit", "-q", "-m", f"{task.task_id} benchmark task"]):
        subprocess.run(command, cwd=dest, check=True, capture_output=True,
                       env={"GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
                            "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(work_dir)})
    return replace(task, repo_url=f"file://{dest.resolve()}", ref="main")


def _overlay_files(fix_dir: str) -> dict[str, str]:
    root = Path(fix_dir)
    if not root.is_dir():
        raise ValueError(f"fix directory does not exist: {fix_dir}")
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"}


async def apply_answer_key(sandbox: SandboxExecutor, task: EvalTask, report: dict, *,
                           python: str = "python", timeout_s: float = 60.0) -> None:
    """Annotate each claimed finding with `answer_key` by replaying its repro.

    true_positive: fails on the shipped code and passes with at least one defect fixed.
    false_alarm: fails on the shipped code and on every fixed variant.
    not_reproducible: does not fail on the shipped code at all.
    """
    claimed = [f for f in report.get("findings", []) if f.get("status") in CLAIMED]
    if not claimed or (not task.fixes and not task.negative_control):
        return
    variants = {defect: _overlay_files(path) for defect, path in task.fixes.items()}
    base = await sandbox.prepare(task.repo_url, task.ref, list(task.setup_cmds))

    async def passes(repro: str, overlay: dict[str, str]) -> bool:
        env = await sandbox.fork(base)
        try:
            for relative, content in overlay.items():
                await sandbox.put_file(env, relative, content)
            await sandbox.put_file(env, ANSWER_KEY_REPRO, repro)
            result = await sandbox.run(env, f"{python} {ANSWER_KEY_REPRO}", timeout_s)
            return result.exit_code == 0 and not result.timed_out
        finally:
            await sandbox.close(env)

    try:
        for finding in claimed:
            repro = finding.get("repro") or ""
            if await passes(repro, {}):
                finding["answer_key"] = {"verdict": "not_reproducible", "exposes": []}
                continue
            exposes = [defect for defect, overlay in variants.items() if await passes(repro, overlay)]
            finding["answer_key"] = {"verdict": "true_positive" if exposes else "false_alarm", "exposes": exposes}
    finally:
        try:
            await sandbox.close(base)
        except SandboxError:
            pass


@dataclass
class SystemMetrics:
    mode: str
    report_precision: float
    known_defect_recall: float
    false_positive_rate: float
    cost_per_validated_finding: float | None
    valid_input_rate: float
    tavily_credits: float
    total_spend_usd: float = 0.0
    total_findings: int = 0
    claimed_findings: int = 0
    validated_findings: int = 0
    false_alarms: int = 0
    rejected_findings: int = 0
    unresolved_findings: int = 0
    infra_failures: int = 0
    harness_rejections: int = 0
    raw_anomalies: int = 0
    known_defects_total: int = 0
    known_defects_exposed: int = 0
    negatives_total: int = 0
    negatives_retained: int = 0
    runs: int = 0
    stopped_runs: int = 0
    exposed_defects: list[str] = field(default_factory=list)  # "task:defect" names, for k-of-n summaries

    def to_dict(self) -> dict:
        return asdict(self)


def _pct(numerator: int, denominator: int) -> str:
    return f"{numerator / denominator:.0%} ({numerator}/{denominator})" if denominator else "n/a"


@dataclass
class EvaluationResult:
    manifest_name: str
    task_ids: list[str]
    baseline: SystemMetrics
    core: SystemMetrics
    task_reports: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "manifest_name": self.manifest_name,
            "task_ids": self.task_ids,
            "baseline": self.baseline.to_dict(),
            "core": self.core.to_dict(),
            "comparison": {
                "precision_delta": round(self.core.report_precision - self.baseline.report_precision, 4),
                "recall_delta": round(self.core.known_defect_recall - self.baseline.known_defect_recall, 4),
                "fpr_delta": round(self.core.false_positive_rate - self.baseline.false_positive_rate, 4),
                "valid_input_rate_delta": round(self.core.valid_input_rate - self.baseline.valid_input_rate, 4),
                "spend_delta_usd": round(self.core.total_spend_usd - self.baseline.total_spend_usd, 4),
            },
            "task_reports": self.task_reports,
        }

    def to_markdown(self) -> str:
        b, c = self.baseline, self.core

        def cost(m: SystemMetrics) -> str:
            return f"${m.cost_per_validated_finding:.4f}" if m.cost_per_validated_finding is not None else "undefined (0 validated)"

        rows = [
            ("Runs completed", f"{b.runs - b.stopped_runs}/{b.runs}", f"{c.runs - c.stopped_runs}/{c.runs}"),
            ("Report precision", _pct(b.validated_findings, b.claimed_findings), _pct(c.validated_findings, c.claimed_findings)),
            ("Known-defect recall", _pct(b.known_defects_exposed, b.known_defects_total),
             _pct(c.known_defects_exposed, c.known_defects_total)),
            ("False-positive rate", _pct(b.negatives_retained, b.negatives_total), _pct(c.negatives_retained, c.negatives_total)),
            ("False alarms", str(b.false_alarms), str(c.false_alarms)),
            ("Valid-input rate", f"{b.valid_input_rate:.0%}", f"{c.valid_input_rate:.0%}"),
            ("Cost per validated finding", cost(b), cost(c)),
            ("Total spend (USD)", f"${b.total_spend_usd:.4f}", f"${c.total_spend_usd:.4f}"),
            ("Findings (all statuses)", str(b.total_findings), str(c.total_findings)),
            ("Rejected / unresolved", f"{b.rejected_findings} / {b.unresolved_findings}",
             f"{c.rejected_findings} / {c.unresolved_findings}"),
            ("Infrastructure failures", str(b.infra_failures), str(c.infra_failures)),
            ("Harnesses rejected before running", str(b.harness_rejections), str(c.harness_rejections)),
            ("Tavily credits", f"{b.tavily_credits:.1f}", f"{c.tavily_credits:.1f}"),
        ]
        stopped = [(task, mode, report.get("stopped_reason")) for task, modes in self.task_reports.items()
                   for mode, report in modes.items() if isinstance(report, dict) and report.get("stopped_reason")]
        total_runs = b.runs + c.runs
        lines = [
            f"# Paired evaluation: {self.manifest_name}",
            "",
            f"Tasks ({len(self.task_ids)}): {', '.join(self.task_ids)}",
            "",
        ]
        if stopped:
            lines += [
                f"**Incomplete: {len(stopped)} of {total_runs} runs stopped early. The metrics below describe the "
                "runs that happened, not the systems.**",
                "",
                *[f"- {task} / {mode}: {reason}" for task, mode, reason in stopped],
                "",
            ]
        lines += [
            "| Metric | Baseline | Nightshift Core |",
            "|---|---|---|",
            *[f"| {name} | {left} | {right} |" for name, left, right in rows],
            "",
            "Precision and recall count findings the system itself marked as reviewed. Tasks with",
            "reference fixes are scored by replaying each repro against the shipped and fixed code;",
            "other tasks use name matching and need a human check before these numbers are quoted.",
        ]
        return "\n".join(lines) + "\n"


def _text_matches(name: str, text: str) -> bool:
    lowered = name.lower()
    tokens = [tok for tok in lowered.replace("-", "_").split("_") if len(tok) >= 3]
    return lowered in text or bool(tokens and all(tok in text for tok in tokens))


def _finding_text(finding: dict, report: dict) -> str:
    contract = finding.get("contract") or {}
    apis: list[str] = []
    for record in report.get("contracts", []) or []:
        if isinstance(record, dict) and record.get("contract_id") == contract.get("contract_id"):
            apis.extend(record.get("apis", []))
    for bug in report.get("bugs", []) or []:
        if isinstance(bug, dict) and bug.get("id") == finding.get("id"):
            apis.append(str(bug.get("target", "")))
    parts = [finding.get("title"), finding.get("expected"), finding.get("repro"),
             contract.get("claim"), contract.get("contract_id"), *apis]
    return " ".join(str(p) for p in parts if p).lower()


def compute_metrics(mode: str, reports: Sequence[dict], tasks: Sequence[EvalTask]) -> SystemMetrics:
    """Score one system. Reports pair with tasks by position when the counts match."""
    paired: list[tuple[dict, EvalTask | None]] = (
        list(zip(reports, tasks)) if len(reports) == len(tasks) else [(r, None) for r in reports])
    union_known = {d for t in tasks for d in t.known_defects}
    union_negatives = {n for t in tasks for n in t.hard_negatives}

    def qualify(task: EvalTask | None, name: str) -> str:
        return f"{task.task_id}:{name}" if task else name

    known_total = {qualify(t, d) for r, t in paired if t for d in t.known_defects} if any(t for _, t in paired) else union_known
    negatives_total = ({qualify(t, n) for r, t in paired if t for n in t.hard_negatives}
                       | {qualify(t, "<negative control>") for r, t in paired if t and t.negative_control}
                       if any(t for _, t in paired) else set(union_negatives))

    exposed: set[str] = set()
    retained: set[str] = set()
    claimed = validated = rejected = unresolved = raw = 0
    total_findings = 0
    for report, task in paired:
        known = task.known_defects if task else tuple(union_known)
        negatives = task.hard_negatives if task else tuple(union_negatives)
        for finding in report.get("findings", []):
            total_findings += 1
            status = finding.get("status")
            if status == "rejected":
                rejected += 1
                continue
            if status == "unresolved":
                unresolved += 1
                continue
            if status == "raw_anomaly":
                raw += 1
                continue
            if status not in CLAIMED:
                continue
            claimed += 1
            text = _finding_text(finding, report)
            is_negative = False
            for negative in negatives:
                if _text_matches(negative, text):
                    retained.add(qualify(task, negative))
                    is_negative = True
            if task and task.negative_control:
                retained.add(qualify(task, "<negative control>"))
                is_negative = True
            key = finding.get("answer_key")
            if key is not None:
                hits = [d for d in key.get("exposes", []) if d in known]
                if key.get("verdict") != "true_positive":
                    is_negative = True
            else:
                hits = [d for d in known if _text_matches(d, text)]
            exposed.update(qualify(task, d) for d in hits)
            if known or key is not None:
                if hits and not is_negative:
                    validated += 1
            elif status in ("human_validated", "maintainer_confirmed") and not is_negative:
                validated += 1

    total_spend = sum(r.get("stats", {}).get("cost_usd", r.get("accounting", {}).get("spent_usd", 0.0)) for r in reports)
    reach_rates = [float(c["reach_rate"]) for r in reports for c in r.get("campaigns", [])
                   if isinstance(c, dict) and c.get("reach_rate") is not None]
    if reach_rates:
        valid_input_rate = round(sum(reach_rates) / len(reach_rates), 4)
    else:
        attempts = sum(r.get("stats", {}).get("campaigns", 0) for r in reports)
        infra = sum(r.get("stats", {}).get("infra_failures", 0) for r in reports)
        valid_input_rate = round(max(0.0, (attempts - infra) / attempts), 4) if attempts else 0.0

    return SystemMetrics(
        mode=mode,
        report_precision=round(validated / claimed, 4) if claimed else 0.0,
        known_defect_recall=round(len(exposed) / len(known_total), 4) if known_total else 1.0,
        false_positive_rate=round(len(retained) / len(negatives_total), 4) if negatives_total else 0.0,
        cost_per_validated_finding=round(total_spend / validated, 4) if validated else None,
        valid_input_rate=valid_input_rate,
        tavily_credits=sum(r.get("stats", {}).get("tavily_credits", 0.0) for r in reports),
        total_spend_usd=round(total_spend, 4),
        total_findings=total_findings,
        claimed_findings=claimed,
        validated_findings=validated,
        false_alarms=claimed - validated,
        rejected_findings=rejected,
        unresolved_findings=unresolved,
        infra_failures=sum(r.get("stats", {}).get("infra_failures", 0) for r in reports),
        harness_rejections=sum(r.get("stats", {}).get("harness_rejections", 0) for r in reports),
        raw_anomalies=raw,
        runs=len(reports),
        stopped_runs=sum(1 for r in reports if r.get("stopped_reason")),
        known_defects_total=len(known_total),
        known_defects_exposed=len(exposed),
        negatives_total=len(negatives_total),
        negatives_retained=len(retained),
        exposed_defects=sorted(exposed),
    )


async def run_paired_evaluation(
    tasks: list[EvalTask],
    client: NemotronClient,
    sandbox: SandboxExecutor,
    *,
    runs_dir: Path | str = "runs/evaluation",
    manifest_name: str = "custom-manifest",
    python: str = "python",
) -> EvaluationResult:
    """Run Baseline then Core on every task with a matched per-task budget, air-gapped."""
    base_runs_dir = Path(runs_dir)
    base_runs_dir.mkdir(parents=True, exist_ok=True)
    work_dir = base_runs_dir / "_tasks"
    work_dir.mkdir(exist_ok=True)
    overall = client.budget

    reports: dict[str, list[dict]] = {"baseline": [], "core": []}
    task_reports: dict[str, dict[str, Any]] = {}
    ready = [materialize_task(task, work_dir) for task in tasks]
    for task in ready:
        task_reports[task.task_id] = {}
        for mode in ("baseline", "core"):
            config = RunConfig(
                repo_url=task.repo_url, package=task.package, ref=task.ref, library=task.library,
                doc_paths=task.doc_paths, max_targets=task.max_targets,
                variants_per_target=task.variants_per_target, runs_dir=base_runs_dir / mode,
                mode=mode, airgapped=True, online_lookup=False, setup_cmds=task.setup_cmds,
                max_examples=task.max_examples, python=python,
            )
            run_budget = Budget(max(0.0, min(task.budget_usd, overall.remaining_usd)))
            client.budget = run_budget
            try:
                report = await run_nightshift(config, client, sandbox, mode=mode)
            finally:
                client.budget = overall
                overall.absorb(run_budget)
            try:
                await apply_answer_key(sandbox, task, report, python=python)
            except (SandboxError, ValueError, OSError) as exc:
                report.setdefault("errors", []).append({"stage": "answer_key", "error": type(exc).__name__,
                                                        "message": str(exc)})
            reports[mode].append(report)
            task_reports[task.task_id][mode] = report

    return EvaluationResult(
        manifest_name=manifest_name,
        task_ids=[t.task_id for t in ready],
        baseline=compute_metrics("baseline", reports["baseline"], ready),
        core=compute_metrics("core", reports["core"], ready),
        task_reports=task_reports,
    )


def summarize_repeats(results: Sequence[EvaluationResult], tasks: Sequence[EvalTask]) -> dict:
    """k-of-n per known defect over repeated paired evaluations of the same tasks.

    One run cannot tell a change from noise: on unchanged code Core's recall on the bundled benchmark ranged
    from 40% to 80% between runs. PBT-Bench repeats every problem three times and counts a bug as reliably
    found when at least two of the three runs find it; "reliable" here is the same majority rule."""
    if not results:
        raise ValueError("no evaluation results to summarize")
    runs = len(results)
    first = results[0]
    # From the manifest, so a defect no run finds is listed as 0/n rather than left out.
    defects = sorted(f"{task.task_id}:{d}" for task in tasks for d in task.known_defects)
    systems = {}
    for mode in ("baseline", "core"):
        metrics = [getattr(r, mode) for r in results]
        hits = {d: sum(d in m.exposed_defects for m in metrics) for d in defects}
        systems[mode] = {
            "per_defect": hits,
            "reliably_found": [d for d, k in hits.items() if k * 2 > runs],
            "recall_per_run": [m.known_defect_recall for m in metrics],
            "mean_recall": round(sum(m.known_defect_recall for m in metrics) / runs, 4),
            "false_alarms_per_run": [m.false_alarms for m in metrics],
            "negatives_retained_per_run": [m.negatives_retained for m in metrics],
            "stopped_runs": sum(m.stopped_runs for m in metrics),
            "total_spend_usd": round(sum(m.total_spend_usd for m in metrics), 4),
        }
    return {"manifest_name": first.manifest_name, "task_ids": first.task_ids, "runs": runs, "defects": defects,
            "systems": systems}


def repeats_markdown(summary: dict) -> str:
    runs, baseline, core = summary["runs"], summary["systems"]["baseline"], summary["systems"]["core"]
    lines = [f"# Repeated paired evaluation: {summary['manifest_name']}", "",
             f"{runs} independent runs of every task (separate model caches). A defect is reliably found when more "
             "than half of the runs find it.", "",
             "| Known defect | Baseline | Nightshift Core |", "|---|---|---|"]
    lines += [f"| {d} | {baseline['per_defect'][d]}/{runs} | {core['per_defect'][d]}/{runs} |" for d in summary["defects"]]
    pct = lambda values: ", ".join(f"{v:.0%}" for v in values)
    lines += ["", "| Summary | Baseline | Nightshift Core |", "|---|---|---|",
              f"| Reliably found | {len(baseline['reliably_found'])}/{len(summary['defects'])} | "
              f"{len(core['reliably_found'])}/{len(summary['defects'])} |",
              f"| Recall per run | {pct(baseline['recall_per_run'])} | {pct(core['recall_per_run'])} |",
              f"| Mean recall | {baseline['mean_recall']:.0%} | {core['mean_recall']:.0%} |",
              f"| False alarms per run | {baseline['false_alarms_per_run']} | {core['false_alarms_per_run']} |",
              f"| Negative controls retained per run | {baseline['negatives_retained_per_run']} | "
              f"{core['negatives_retained_per_run']} |",
              f"| Runs stopped early | {baseline['stopped_runs']} | {core['stopped_runs']} |",
              f"| Total spend (USD) | ${baseline['total_spend_usd']:.4f} | ${core['total_spend_usd']:.4f} |", ""]
    return "\n".join(lines)
