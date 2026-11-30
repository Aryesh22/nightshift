"""Docker on a remote engine reached over SSH; no local fallback.

Point NIGHTSHIFT_DOCKER_HOST at any VM you control (ssh://user@host). The same
offline, resource-limited containers as DockerSandbox run on that engine, so
untrusted library code and model-written harnesses never execute on your machine.
"""

from __future__ import annotations

import os

from nightshift.sandbox.base import SandboxError
from nightshift.sandbox.docker import DockerSandbox


class RemoteDockerSandbox(DockerSandbox):
    def __init__(self, *, host: str | None = None, **kwargs):
        super().__init__(host=host or os.getenv("NIGHTSHIFT_DOCKER_HOST"), **kwargs)

    async def check(self) -> None:
        if not self.host or not self.host.startswith("ssh://"):
            raise SandboxError("set NIGHTSHIFT_DOCKER_HOST=ssh://user@your-vm; local fallback is disabled")
        await super().check()

    async def prepare(self, repo_url, ref, setup_cmds):
        if not self.host or not self.host.startswith("ssh://"):
            raise SandboxError("set NIGHTSHIFT_DOCKER_HOST=ssh://user@your-vm; local fallback is disabled")
        return await super().prepare(repo_url, ref, setup_cmds)
