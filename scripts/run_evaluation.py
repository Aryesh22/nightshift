"""Run the paired Baseline vs. Nightshift Core evaluation.

Usage:
  # The bundled five-task benchmark (benchmarks/manifest.json), scored against its answer key:
  uv run python scripts/run_evaluation.py --fixtures --sandbox docker

  # Your own task manifest:
  uv run python scripts/run_evaluation.py --manifest tasks.json --sandbox docker

Both need the API key for the active model profile: OPENROUTER_API_KEY for the free and
paid profiles, NVIDIA_API_KEY for the nvidia profile. The free and nvidia profiles cost
$0, but their request limits can stop a run early; the report records why.
Every invocation writes to a fresh directory with its own LLM cache, so costs are real.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLED_MANIFEST = ROOT / "benchmarks" / "manifest.json"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="run_evaluation.py",
        description="Paired Baseline vs. Nightshift Core evaluation with matched budgets and no external retrieval.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixtures", action="store_true", help="run the bundled benchmark in benchmarks/")
    source.add_argument("--manifest", type=str, help="path to a task manifest JSON file")
    parser.add_argument("--sandbox", choices=("docker", "ssh", "local"), default="docker",
                        help="where generated code runs (default: docker; 'local' is not isolated)")
    parser.add_argument("--budget", type=float, default=None, help="overall USD cap across every run")
    parser.add_argument("--out-dir", type=str, default=None,
                        help="output directory (default: runs/evaluation/<UTC timestamp>)")
    parser.add_argument("--tasks", type=str, default="", help="comma-separated task IDs to run (default: all)")
    return parser.parse_args(argv)


def get_sandbox(name: str):
    if name == "local":
        from nightshift.sandbox.local import UnsafeLocalSandbox
        print("warning: --sandbox local runs model-written code on this machine without isolation.", file=sys.stderr)
        return UnsafeLocalSandbox()
    if name == "docker":
        from nightshift.sandbox.docker import DockerSandbox
        return DockerSandbox()
    if name == "ssh":
        from nightshift.sandbox.remote import RemoteDockerSandbox
        return RemoteDockerSandbox()
    raise ValueError(f"unsupported sandbox: {name}")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    from nightshift.config import API_KEY_ENV, PROFILE, PROVIDER_NAME, Settings
    from nightshift.eval import load_manifest, run_paired_evaluation
    from nightshift.llm import Budget, NemotronClient, ResponseCache

    manifest_path = BUNDLED_MANIFEST if args.fixtures else Path(args.manifest)
    if not manifest_path.exists():
        sys.exit(f"manifest not found: {manifest_path}")
    tasks = load_manifest(manifest_path)
    if args.tasks:
        wanted = {t.strip() for t in args.tasks.split(",") if t.strip()}
        unknown = wanted - {t.task_id for t in tasks}
        if unknown:
            sys.exit(f"unknown task IDs: {', '.join(sorted(unknown))}")
        tasks = [t for t in tasks if t.task_id in wanted]
    if not tasks:
        sys.exit(f"no tasks in manifest: {manifest_path}")

    settings = Settings.from_env()
    if not settings.api_key:
        sys.exit(f"{API_KEY_ENV} is not set. Copy .env.example to .env and add your {PROVIDER_NAME} key.")

    sandbox = get_sandbox(args.sandbox)
    from nightshift.cli import ensure_sandbox_ready
    ensure_sandbox_ready(sandbox)  # before any model call, so a stopped engine costs nothing

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M%S")
    out_dir = Path(args.out_dir) if args.out_dir else ROOT / "runs" / "evaluation" / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    budget = Budget(args.budget if args.budget is not None else settings.budget_usd)
    client = NemotronClient(settings, budget=budget, cache=ResponseCache(out_dir / "llm_cache.sqlite3"))
    name = json.loads(manifest_path.read_text()).get("name", manifest_path.stem) if manifest_path.suffix == ".json" else manifest_path.stem
    print(f"model profile: {PROFILE} ({PROVIDER_NAME}) | sandbox: {args.sandbox} | tasks: {', '.join(t.task_id for t in tasks)}",
          file=sys.stderr)

    async def go():
        try:
            return await run_paired_evaluation(tasks, client, sandbox, runs_dir=out_dir, manifest_name=name)
        finally:
            await client.aclose()

    result = asyncio.run(go())
    (out_dir / "evaluation.json").write_text(json.dumps(result.to_dict(), indent=2) + "\n")
    (out_dir / "evaluation.md").write_text(result.to_markdown())
    print(result.to_markdown())
    print(f"Results written to {out_dir}")
    return 1 if result.core.stopped_runs or result.baseline.stopped_runs else 0


if __name__ == "__main__":
    sys.exit(main())
