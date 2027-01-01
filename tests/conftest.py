import os
import subprocess
from pathlib import Path

import pytest

from factory.agent import AgentRun
from factory.config import Settings
from factory.models import Base
from factory.pipeline import Pipeline
from factory.sandbox import Result
from factory.store import Store
from factory.worker import Worker

SPEC = {
    "summary": "s", "requirements": ["r"], "acceptance_criteria": ["hello.txt says hi"],
    "files_likely_touched": [], "out_of_scope": [], "open_questions": [], "work_parts": [],
}  # fmt: skip
GOOD = {
    "criteria": [{"criterion": "c", "met": True, "evidence": "hello.txt:1"}],
    "issues": [], "summary": "ok",
}  # fmt: skip


def sh(cwd: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@t"]
    return subprocess.run(
        ["git", *who, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


class LocalSandbox:
    """Test only: runs checks on this machine, with no isolation."""

    def __init__(self) -> None:
        self.killed: list[str] = []

    def run(self, job_id, image, argv, workspace, *, timeout_s, stdin="", **_) -> Result:
        r = subprocess.run(
            argv, cwd=workspace, input=stdin, capture_output=True, text=True, timeout=timeout_s
        )
        return Result(r.returncode, r.stdout, r.stderr)

    def kill(self, job_id) -> None:
        self.killed.append(job_id)


class FakeAgent:
    """Each build step takes the next action; each review step takes the next verdict."""

    def __init__(self) -> None:
        self.builds = [lambda tree: (tree / "hello.txt").write_text("hi\n")]
        self.reviews = [GOOD]
        self.calls: list[tuple[str, str]] = []
        self.cost = 0.10

    def run(self, job_id, image, workspace, prompt, *, budget_usd, writable, schema=None):
        kind = schema.__name__.lower() if schema else "build"
        self.calls.append((kind, prompt))
        data = None
        if kind == "spec":
            data = SPEC
        elif kind == "review":
            data = self.reviews.pop(0) if len(self.reviews) > 1 else self.reviews[0]
        else:
            action = self.builds.pop(0) if len(self.builds) > 1 else self.builds[0]
            action(workspace)
        return AgentRun(True, "done", data, self.cost, 0.1)


class Kit:
    def __init__(self, tmp: Path, store: Store) -> None:
        self.settings = Settings(
            _env_file=None, repos_root=tmp / "repos", work_root=tmp / "work", api_token="t" * 32
        )
        self.repo = tmp / "repos" / "demo"
        self.repo.mkdir(parents=True)
        sh(self.repo, "init", "-q", "-b", "main")
        (self.repo / "factory.toml").write_text(
            '[[checks]]\nname = "hi"\ncommand = "test ! -e hello.txt || grep -q hi hello.txt"\n'
        )
        (self.repo / ".gitignore").write_text("ignored.txt\n")
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-qm", "init")
        self.store, self.agent, self.sandbox = store, FakeAgent(), LocalSandbox()
        self.worker = self.new_worker()

    def new_worker(self) -> Worker:
        pipe = Pipeline(self.settings, self.store, self.sandbox, self.agent)
        return Worker(self.settings, self.store, pipe)


@pytest.fixture
def store(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    s = Store.connect(url)
    Base.metadata.drop_all(s.engine)
    Base.metadata.create_all(s.engine)
    yield s
    s.engine.dispose()


@pytest.fixture
def kit(tmp_path, store):
    return Kit(tmp_path, store)
