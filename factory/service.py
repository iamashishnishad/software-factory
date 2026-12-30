"""Used by both the CLI and the API, so they always behave the same."""

from pydantic import ValidationError

from factory.config import RepoConfig, Settings, resolve_repo
from factory.gitops import GitError, Workspace, branch_exists, current_branch, git, show
from factory.models import Job, Status
from factory.pipeline import MAX_DIFF
from factory.store import Conflict, Store


def submit(
    settings: Settings, store: Store, repo: str, title: str, body: str = "",
    base: str | None = None, budget_usd: float | None = None,
) -> Job:  # fmt: skip
    path = resolve_repo(settings.repos_root, repo)
    try:
        base = base or current_branch(path)
        if base.startswith("-") or not branch_exists(path, base):
            raise ValueError(f"Branch {base!r} does not exist in {repo}")
        RepoConfig.parse(show(path, base, "factory.toml"))
    except GitError as e:
        raise ValueError(f"{repo} needs a committed factory.toml ({e})") from e
    except ValidationError as e:
        raise ValueError(f"factory.toml is not valid: {e}") from e
    return store.create(
        repo=repo, base_branch=base, title=title, body=body,
        budget_usd=budget_usd or settings.job_budget_usd,
    )  # fmt: skip


def diff(settings: Settings, store: Store, job_id: str) -> str:
    job = store.get(job_id)
    if not job.base_sha or not job.head_sha:
        raise Conflict("There is no finished code for this job yet")
    path = resolve_repo(settings.repos_root, job.repo)
    return git("diff", "--no-ext-diff", job.base_sha, job.head_sha, cwd=path)


def _building(settings: Settings, store: Store, job_id: str) -> tuple[Workspace, str] | None:
    job = store.get(job_id)
    if job.status != Status.BUILD or not job.base_sha:
        return None
    repo = resolve_repo(settings.repos_root, job.repo)
    ws = Workspace(settings.work_root, job.id, repo, job.base_branch)
    return (ws, job.base_sha) if ws.exists() else None


def live_files(
    settings: Settings, store: Store, job_id: str
) -> list[dict[str, str | int | bool | None]]:
    """What the builder has changed so far. Empty unless a build is going on."""
    try:
        found = _building(settings, store, job_id)
        return found[0].live_changes(found[1])[:200] if found else []
    except (GitError, OSError):  # the factory is resetting the folder at this very moment
        return []


def live_diff(settings: Settings, store: Store, job_id: str) -> str:
    """The unfinished code of a running build."""
    try:
        found = _building(settings, store, job_id)
        return found[0].live_diff(found[1])[:MAX_DIFF] if found else ""
    except (GitError, OSError):
        return ""
