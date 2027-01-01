"""Everything an AI agent writes or runs stays inside a locked-down, throwaway container."""

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Protocol

MAX_OUTPUT = 5_000_000


@dataclass
class Result:
    code: int
    stdout: str
    stderr: str
    timed_out: bool = False


class Sandbox(Protocol):
    def run(
        self, job_id: str, image: str, argv: list[str], workspace: Path, *,
        timeout_s: int, stdin: str = "", writable: bool = True, network: bool = False,
        secrets: dict[str, str] | None = None,
    ) -> Result: ...  # fmt: skip

    def kill(self, job_id: str) -> None: ...




def _tail(f: IO[bytes]) -> str:
    size = f.seek(0, os.SEEK_END)
    f.seek(max(0, size - MAX_OUTPUT))
    return f.read().decode(errors="replace")


class DockerSandbox:
    def command(
        self, job_id: str, image: str, argv: list[str], workspace: Path, *,
        writable: bool, network: bool, secret_names: list[str],
    ) -> list[str]:  # fmt: skip
        mount = f"type=bind,source={workspace.resolve()},target=/work"
        cmd = ["docker", "run", "--rm", "-i", "--init", "--name", f"factory-{job_id}"]
        cmd += ["--pull", "never", "--read-only", "--cap-drop", "ALL"]
        cmd += ["--security-opt", "no-new-privileges"]
        cmd += ["--memory", "2g", "--cpus", "2", "--pids-limit", "512"]
        cmd += ["--tmpfs", "/tmp:rw,nosuid,nodev,exec,size=1g"]  # noqa: S108
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
        cmd += ["--mount", mount + ("" if writable else ",readonly"), "-w", "/work"]
        cmd += ["-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTHONPATH=/work"]
        cmd += ["-e", "RUFF_CACHE_DIR=/tmp/ruff"]
        if not network:
            cmd += ["--network", "none"]
        for name in secret_names:  # name only: the value never appears in `ps`
            cmd += ["-e", name]
        return [*cmd, image, *argv]

    def run(
        self, job_id: str, image: str, argv: list[str], workspace: Path, *,
        timeout_s: int, stdin: str = "", writable: bool = True, network: bool = False,
        secrets: dict[str, str] | None = None,
    ) -> Result:  # fmt: skip
        secrets = secrets or {}
        self.kill(job_id)  # a container left over from a crashed worker
        cmd = self.command(
            job_id, image, argv, workspace,
            writable=writable, network=network, secret_names=list(secrets),
        )  # fmt: skip
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            timed_out = False
            try:
                code = subprocess.run(
                    cmd,
                    input=stdin.encode(),
                    stdout=out,
                    stderr=err,
                    timeout=timeout_s,
                    env={**os.environ, **secrets},
                    check=False,
                ).returncode
            except subprocess.TimeoutExpired:
                self.kill(job_id)
                code, timed_out = 124, True
            return Result(code, _tail(out), _tail(err), timed_out)

    def kill(self, job_id: str) -> None:
        subprocess.run(
            ["docker", "rm", "-f", f"factory-{job_id}"], capture_output=True, check=False
        )
