"""Sandbox regressions that need no Docker engine."""

import io
import subprocess
import sys
import tarfile
import time

import httpx
import pytest
import respx

from nightshift.sandbox import SandboxError
from nightshift.sandbox.docker import _local_source, _tar_directory
from nightshift.sandbox.local import UnsafeLocalSandbox, clean_env
from nightshift.tavily import CreditLedger, TavilyClient


async def test_local_timeout_kills_the_whole_process_group_without_hanging(tmp_path):
    sandbox = UnsafeLocalSandbox()
    env = await sandbox.prepare(str(tmp_path), "main", [])
    marker = tmp_path / "survivor"
    try:
        started = time.monotonic()
        # The background child keeps the pipes open; killing only the shell used to hang here.
        result = await sandbox.run(env, f"(sleep 3; touch {marker}) & sleep 30", timeout_s=0.5)
        assert result.timed_out and time.monotonic() - started < 10
        time.sleep(3.5)
        assert not marker.exists(), "a descendant survived the timeout"
    finally:
        await sandbox.close(env)


def test_local_sandbox_prefers_the_running_interpreter_and_drops_secrets(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    env = clean_env()
    assert "OPENROUTER_API_KEY" not in env
    assert env["PATH"].split(":")[0] == str(__import__("pathlib").Path(sys.executable).parent)


def test_docker_streams_local_git_checkouts_only(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pkg.py").write_text("x = 1\n")
    assert _local_source("https://github.com/example/x") is None
    with pytest.raises(SandboxError, match="git checkout"):
        _local_source(f"file://{repo}")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    assert _local_source(f"file://{repo}") == repo
    assert _local_source(str(repo)) == repo
    names = tarfile.open(fileobj=io.BytesIO(_tar_directory(repo))).getnames()
    assert "./pkg.py" in names and any(n.startswith("./.git") for n in names)


@respx.mock
async def test_one_unusable_search_result_url_does_not_discard_the_rest():
    respx.post("https://api.tavily.com/search").mock(return_value=httpx.Response(200, json={
        "results": [{"url": "http://insecure.example.org/a", "content": "x"},
                    {"url": "https://github.com/example/lib/issues/1", "content": "known behaviour"}],
        "usage": {"credits": 1}}))
    client = TavilyClient("key", ledger=CreditLedger(10))
    try:
        result = await client.search("example query")
    finally:
        await client.aclose()
    assert [r.url for r in result.receipts] == ["https://github.com/example/lib/issues/1"]
    assert "unusable result URL" in result.failures[0]["error"]


async def test_docker_check_explains_a_stopped_engine(monkeypatch):
    from nightshift.sandbox.base import RunResult
    from nightshift.sandbox.docker import DockerSandbox

    async def down(*args, **kwargs):
        return RunResult(1, "", "Cannot connect to the Docker daemon. Is the docker daemon running?", 0.1)

    sandbox = DockerSandbox()
    monkeypatch.setattr(sandbox, "_command", down)
    with pytest.raises(SandboxError, match="Start Docker Desktop"):
        await sandbox.check()


def test_cli_run_refuses_to_start_when_the_sandbox_is_down(monkeypatch, tmp_path):
    from nightshift import cli
    from nightshift.config import Settings

    class DownSandbox:
        async def check(self):
            raise SandboxError("Docker is not reachable")

    monkeypatch.setattr(cli.Settings, "from_env", lambda: Settings("key", 1, tmp_path / "c", tmp_path))
    monkeypatch.setattr(cli, "load_sandbox", lambda name: DownSandbox())
    monkeypatch.setattr(cli, "NemotronClient", lambda *a, **k: pytest.fail("model client created before preflight"))
    with pytest.raises(SystemExit, match="sandbox not ready"):
        cli.main(["run", "https://github.com/example/x", "--package", "x"])
