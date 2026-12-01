"""`nightshift` command-line entry point: `run` a campaign, `serve` the report viewer."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
from pathlib import Path

from nightshift.config import API_KEY_ENV, PROFILE, PROVIDER_NAME, Settings
from nightshift.llm import Budget, NemotronClient
from nightshift.pipeline.run import RunConfig, run_nightshift
from nightshift.sandbox import SandboxError

SANDBOXES = {
    "docker": "nightshift.sandbox.docker:DockerSandbox",
    "ssh": "nightshift.sandbox.remote:RemoteDockerSandbox",
    "local": "nightshift.sandbox.local:UnsafeLocalSandbox",
}


def load_sandbox(name: str):
    module_name, _, cls_name = SANDBOXES[name].partition(":")
    module = importlib.import_module(module_name)
    if name == "local":
        print("warning: --sandbox local runs generated code on this machine without isolation; "
              "use it only for trusted targets such as the bundled benchmark tasks.", file=sys.stderr)
    return getattr(module, cls_name)()


def ensure_sandbox_ready(sandbox) -> None:
    """Fail before spending model calls when the sandbox backend is down."""
    check = getattr(sandbox, "check", None)
    if check is None:
        return
    try:
        asyncio.run(check())
    except SandboxError as exc:
        sys.exit(f"sandbox not ready: {exc}")


def _run(args: argparse.Namespace) -> None:
    settings = Settings.from_env()
    if not settings.api_key:
        sys.exit(f"{API_KEY_ENV} is not set. Copy .env.example to .env and add your {PROVIDER_NAME} key.")
    sandbox = load_sandbox(args.sandbox)
    ensure_sandbox_ready(sandbox)
    budget = Budget(args.budget if args.budget is not None else settings.budget_usd)
    config = RunConfig(
        repo_url=args.repo_url,
        package=args.package,
        ref=args.ref,
        library=args.library,
        max_targets=args.max_targets,
        variants_per_target=args.variants,
        runs_dir=Path(settings.runs_dir),
        mode=args.mode,
        airgapped=args.airgapped,
        online_lookup=args.online_lookup,
        tavily_credits=args.tavily_credits,
        doc_paths=tuple(args.doc_path or ["README.md"]),
        max_examples=args.max_examples,
        ultra_review=args.ultra_review,
        ultra_budget_usd=args.ultra_budget,
    )

    async def go() -> dict:
        client = NemotronClient(settings, budget=budget)
        try:
            return await run_nightshift(config, client, sandbox)
        finally:
            await client.aclose()

    print(f"model profile: {PROFILE} ({PROVIDER_NAME})", file=sys.stderr)
    report = asyncio.run(go())
    print(json.dumps(report["stats"], indent=2))
    if report.get("stopped_reason"):
        print(f"stopped early: {report['stopped_reason']}", file=sys.stderr)
    if report.get("run_id"):
        print(f"report: {Path(settings.runs_dir) / report['run_id'] / 'report.json'}", file=sys.stderr)
        print("view it with: nightshift serve", file=sys.stderr)


def _serve(args: argparse.Namespace) -> None:
    from nightshift.web.server import serve

    runs_dir = Path(args.runs_dir) if args.runs_dir else Settings.from_env().runs_dir
    serve(runs_dir, host=args.host, port=args.port, include_samples=not args.no_samples,
          open_browser=not args.no_browser)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="nightshift")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="hunt for documented-behaviour violations in one library")
    run.add_argument("repo_url")
    run.add_argument("--package", required=True, help="import name, e.g. 'dateutil'")
    run.add_argument("--ref", default="main")
    run.add_argument("--library", default="", help="display name (defaults to the package)")
    run.add_argument("--max-targets", type=int, default=12)
    run.add_argument("--variants", type=int, default=2)
    run.add_argument("--budget", type=float, help="hard USD cap for this run")
    run.add_argument("--sandbox", choices=sorted(SANDBOXES), default="docker")
    run.add_argument("--mode", choices=("core", "baseline"), default="core")
    run.add_argument("--airgapped", action="store_true", help="disable external evidence and issue retrieval, including caches")
    run.add_argument("--online-lookup", action="store_true", help="enable bounded Tavily documentation/known-issue retrieval")
    run.add_argument("--tavily-credits", type=float, default=1000)
    run.add_argument("--doc-path", action="append", help="approved documentation path inside the pinned checkout (repeatable)")
    run.add_argument("--max-examples", type=int, default=200)
    run.add_argument("--ultra-review", action="store_true", help="optional capped survivor review; never needed for a finding")
    run.add_argument("--ultra-budget", type=float, default=0.02)
    run.set_defaults(handler=_run)

    serve = sub.add_parser("serve", help="open the local report viewer")
    serve.add_argument("--runs-dir", help="directory of campaign runs (default: NIGHTSHIFT_RUNS_DIR or ./runs)")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--no-samples", action="store_true", help="hide the bundled synthetic sample reports")
    serve.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    serve.set_defaults(handler=_serve)

    args = parser.parse_args(argv)
    args.handler(args)


if __name__ == "__main__":
    main()
