"""Git work. The job's git data lives outside the folder the agent can see, so an agent
cannot plant hooks or config that this (unsandboxed) process would then run."""

import os
import shutil
import stat
import subprocess
from fnmatch import fnmatch
from pathlib import Path


class GitError(Exception):
    pass


def git(*args: str, cwd: Path | None = None, isolated: bool = False) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if isolated:
        env |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    res = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, check=False)
    if res.returncode:
        raise GitError(res.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return res.stdout.decode(errors="replace")


def show(repo: Path, ref: str, path: str) -> str:
    return git("show", f"{ref}:{path}", cwd=repo)


def current_branch(repo: Path) -> str:
    return git("symbolic-ref", "--short", "HEAD", cwd=repo).strip()


def branch_exists(repo: Path, branch: str) -> bool:
    try:
        git("show-ref", "--verify", f"refs/heads/{branch}", cwd=repo)
        return True
    except GitError:
        return False


class Workspace:
    def __init__(self, root: Path, job_id: str, repo: Path, base: str) -> None:
        self.dir = root.resolve() / job_id
        self.tree, self.gitdir = self.dir / "tree", self.dir / "git"
        self.repo, self.base, self.branch = repo, base, f"factory/{job_id}"

    def _git(self, *args: str) -> str:
        return git(
            f"--git-dir={self.gitdir}", f"--work-tree={self.tree}",
            "-c", "user.name=Software Factory", "-c", "user.email=factory@localhost",
            *args, cwd=self.tree, isolated=True,
        )  # fmt: skip

    def exists(self) -> bool:
        return self.gitdir.is_dir()

    def create(self) -> str:
        self._empty()
        git(
            "clone", "-q", "--single-branch", "--branch", self.base,
            f"--separate-git-dir={self.gitdir}", str(self.repo), str(self.tree), isolated=True,
        )  # fmt: skip
        (self.tree / ".git").unlink()
        self._git("switch", "-q", "-c", self.branch)
        return self.head()

    def _empty(self) -> None:
        """Remove everything but the tree folder itself: Docker on macOS refuses, for a while,
        to mount a folder that was deleted and made again under the same name."""
        if self.tree.is_symlink():
            self.tree.unlink()
        self.tree.mkdir(parents=True, exist_ok=True)
        old = [p for p in self.dir.iterdir() if p != self.tree]
        for path in [*old, *self.tree.iterdir()]:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()

    def delete(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").strip()

    def reset(self, sha: str = "HEAD") -> None:
        self._git("reset", "-q", "--hard", sha)
        self._git("clean", "-ffdxq")

    def has_planted_git(self) -> bool:
        return any(
            name.lower() == ".git"
            for _, dirs, files in os.walk(self.tree)
            for name in (*dirs, *files)
        )

    def commit(self, message: str) -> bool:
        """Commit everything, then drop ignored files so checks see only what will ship."""
        self._git("add", "-A")
        changed = bool(self._git("diff", "--cached", "--name-only", "HEAD"))
        if changed:
            self._git("commit", "-q", "--no-verify", "-m", message)
        self.reset()
        return changed

    def diff(self, base_sha: str) -> str:
        return self._git("diff", "--no-ext-diff", "--no-textconv", base_sha, "HEAD")

    def live_changes(self, since: str) -> list[dict[str, str | int | bool | None]]:
        """Files that differ from a commit right now. Safe to call while someone is editing."""
        out = self._git(*self._QUIET_DIFF, "--numstat", "-z", since)
        files: list[dict[str, str | int | bool | None]] = []
        for row in filter(None, out.split("\0")):
            add, rem, path = row.split("\t", 2)
            text = add.isdigit() and rem.isdigit()
            files.append(
                {
                    "path": path,
                    "added": int(add) if text else None,
                    "removed": int(rem) if text else None,
                    "new": False,
                }
            )
        for path in self._new_files():
            body = self._read_new(path)
            lines = None if body is None else len(body.splitlines())
            files.append({"path": path, "added": lines, "removed": 0, "new": True})
        return files

    def live_diff(self, since: str) -> str:
        """Like diff(), but for unfinished work, with new files included."""
        parts = [self._git(*self._QUIET_DIFF, since)]
        for path in self._new_files():
            body = self._read_new(path)
            lines = (body or "").splitlines()
            head = f"diff --git a/{path} b/{path}\nnew file\n"
            if body is None:
                parts.append(head + "Binary or large file, not shown\n")
            else:
                added = "".join(f"+{line}\n" for line in lines)
                parts.append(f"{head}@@ -0,0 +1,{len(lines)} @@\n{added}")
        return "".join(parts)

    _QUIET_DIFF = (
        "--no-optional-locks", "diff", "--no-renames", "--no-ext-diff", "--no-textconv",
    )  # fmt: skip

    def _new_files(self) -> list[str]:
        out = self._git("--no-optional-locks", "ls-files", "--others", "--exclude-standard", "-z")
        return [n for n in out.split("\0") if n][:200]

    def _read_new(self, path: str) -> str | None:
        """Text of a new file, or None. Never follows a link out of the workspace."""
        try:
            fd = os.open(self.tree / path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 200_000:
                return None
            data = f.read(200_000)
        return None if b"\0" in data else data.decode(errors="replace")

    def protected_changes(self, base_sha: str, patterns: list[str]) -> list[str]:
        names = self._git("diff", "--name-only", "--no-renames", "-z", base_sha, "HEAD")
        return [n for n in names.split("\0") if n and any(fnmatch(n, p) for p in patterns)]

    def update_from_base(self) -> bool:
        """Bring in new commits from the base branch. True if there were any."""
        self._git("fetch", "-q", str(self.repo), f"refs/heads/{self.base}")
        before = self.head()
        try:
            self._git("merge", "-q", "--no-edit", "--no-verify", "FETCH_HEAD")
        except GitError as e:
            self.reset(before)
            raise GitError(f"Conflicts with new commits on {self.base}") from e
        return self.head() != before

    def publish(self) -> None:
        """Put the work branch into the user's repo. Does not touch the base branch."""
        ref = f"refs/heads/{self.branch}"
        git("fetch", "-q", str(self.gitdir), f"+{ref}:{ref}", cwd=self.repo)

    def fast_forward_base(self) -> None:
        self.publish()
        try:
            checked_out = current_branch(self.repo) == self.base
        except GitError:
            checked_out = False
        if checked_out:  # git itself refuses if this would overwrite uncommitted edits
            git("merge", "-q", "--ff-only", self.branch, cwd=self.repo)
        else:
            refs = f"refs/heads/{self.branch}:refs/heads/{self.base}"
            git("fetch", "-q", ".", refs, cwd=self.repo)
