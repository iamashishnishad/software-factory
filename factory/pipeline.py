"""The production line. Each stage starts from saved state, so it is safe to run again."""

import time

from pydantic import BaseModel, ValidationError

from factory.agent import Agent, AgentRun, Review, Spec, build_prompt, review_prompt, spec_prompt
from factory.config import RepoConfig, Settings, resolve_repo
from factory.gitops import GitError, Workspace, show
from factory.models import Job, Status
from factory.sandbox import Sandbox
from factory.store import LeaseLost, Store

MAX_DIFF = 400_000
DOING = {
    "spec": "Claude: writing the spec",
    "build": "Claude: writing the code",
    "review": "Claude: reviewing the code",
}


class StageFailed(Exception):
    pass


class Cancelled(Exception):
    pass


class Pipeline:
    def __init__(self, settings: Settings, store: Store, sandbox: Sandbox, agent: Agent) -> None:
        self.settings, self.store, self.sandbox, self.agent = settings, store, sandbox, agent

    def workspace(self, job: Job) -> Workspace:
        repo = resolve_repo(self.settings.repos_root, job.repo)
        return Workspace(self.settings.work_root, job.id, repo, job.base_branch)

    def run(self, job: Job) -> None:
        stage = Status(job.status)
        try:
            {Status.SPEC: self.spec, Status.BUILD: self.build, Status.MERGE: self.merge}[stage](job)
        except Cancelled:
            self.store.log(job.id, "cancelled")
            self.store.finish_stage(job, Status.CANCELLED)
        except (StageFailed, GitError, ValueError) as e:
            self.store.log(job.id, "failed", str(e), ok=False)
            self.store.finish_stage(job, Status.FAILED, failed_stage=stage, error=str(e)[-4000:])

    # ---- stages
    def spec(self, job: Job) -> None:
        ws = self.workspace(job)
        base_sha = ws.create()
        cfg = self._config(ws, base_sha)
        if not job.spec:  # do not pay for AI work on a repo that is already broken
            failure = self._checks(job, cfg, ws)
            if failure:
                raise StageFailed(
                    f"Fix {job.base_branch} first; it fails its own checks:\n{failure}"
                )
        prompt = spec_prompt(job.title, job.body, job.spec, job.feedback)
        run = self._agent(job, "spec", cfg, ws, prompt, writable=False, schema=Spec)
        spec = self._parse(Spec, run)
        self.store.finish_stage(
            job, Status.SPEC_REVIEW, spec=spec.model_dump(), base_sha=base_sha,
            head_sha=None, feedback=None,
        )  # fmt: skip

    def build(self, job: Job) -> None:
        ws = self.workspace(job)
        if not ws.exists() or not job.base_sha or not job.spec:
            raise StageFailed("The job's workspace is gone; submit the ticket again")
        cfg = self._config(ws, job.base_sha)
        commands = [c.command for c in cfg.checks]
        while job.attempt < self.settings.max_attempts:
            ws.reset()
            self.store.save(job, attempt=job.attempt + 1)
            prompt = build_prompt(job.spec, commands, job.feedback)
            self._agent(job, "build", cfg, ws, prompt, writable=True)
            problems = self._verify(job, cfg, ws)
            if not problems:
                ws.publish()
                self.store.log(job.id, "ready", f"Branch {ws.branch}")
                self.store.finish_stage(job, Status.MERGE_REVIEW, head_sha=ws.head(), feedback=None)
                return
            self.store.save(job, feedback=problems[-12_000:])
        raise StageFailed(f"Still failing after {job.attempt} attempts:\n{job.feedback}")

    def merge(self, job: Job) -> None:
        ws = self.workspace(job)
        if not ws.exists() or not job.head_sha or not job.base_sha:
            raise StageFailed("The job's workspace is gone; submit the ticket again")
        ws.reset(job.head_sha)  # merge exactly what was approved
        try:
            if ws.update_from_base():
                failure = self._checks(job, self._config(ws, job.base_sha), ws)
                if failure:
                    raise GitError(
                        f"Checks fail with the new {job.base_branch} commits:\n{failure}"
                    )
            ws.fast_forward_base()
        except GitError as e:
            ws.reset(job.head_sha)
            self.store.log(job.id, "merge_blocked", str(e), ok=False)
            self.store.finish_stage(job, Status.MERGE_REVIEW, error=str(e)[-4000:])
            return
        self.store.log(job.id, "merged", f"{job.base_branch} is now {ws.head()[:12]}")
        self.store.finish_stage(job, Status.DONE, head_sha=ws.head())

    # ---- steps
    def _verify(self, job: Job, cfg: RepoConfig, ws: Workspace) -> str:
        """Return what is wrong with the current code, or an empty string."""
        assert job.base_sha and job.spec  # noqa: S101
        if ws.has_planted_git():
            raise StageFailed("The agent created a .git entry in the workspace; stopped for safety")
        ws.commit(f"{job.title}\n\nFactory job {job.id}, attempt {job.attempt}")
        diff = ws.diff(job.base_sha)
        if not diff:
            return "You made no changes. Implement the spec."
        if len(diff) > MAX_DIFF:
            raise StageFailed("The change is too big to review; split the ticket into smaller ones")
        touched = ws.protected_changes(job.base_sha, ["factory.toml", *cfg.protected])
        if touched:
            return f"These files are protected. Restore them exactly: {', '.join(touched)}"
        failure = self._checks(job, cfg, ws)
        if failure:
            return failure
        run = self._agent(
            job, "review", cfg, ws, review_prompt(job.spec, diff), writable=False, schema=Review
        )
        review = self._parse(Review, run)
        problems = review.problems(len(job.spec["acceptance_criteria"]))
        verdict = [
            f"{'✓' if c.met else '✗'} {c.criterion}\n   {c.evidence}" for c in review.criteria
        ]
        verdict += [f"! {i.severity}: {i.location}: {i.problem}" for i in review.issues]
        self.store.log(job.id, "verdict", "\n".join(verdict), ok=not problems)
        return "Code review found:\n- " + "\n- ".join(problems) if problems else ""

    def _checks(self, job: Job, cfg: RepoConfig, ws: Workspace) -> str:
        failures = []
        for check in cfg.checks:
            self.store.doing(job, f"Check: {check.name}")
            start = time.monotonic()
            res = self.sandbox.run(
                job.id, cfg.image, ["sh", "-c", check.command], ws.tree,
                timeout_s=self.settings.check_timeout_s,
            )  # fmt: skip
            self._stop_if_cancelled(job)
            ws.reset()
            output = (res.stdout + res.stderr)[-6000:]
            self.store.log(
                job.id, f"check:{check.name}"[:40], output, ok=res.code == 0,
                duration_s=time.monotonic() - start,
            )  # fmt: skip
            if res.code in (125, 126, 127):
                raise StageFailed(f"Could not run check {check.name!r}:\n{output}")
            if res.code:
                why = "timed out" if res.timed_out else f"exit code {res.code}"
                failures.append(f"Check {check.name!r} failed ({why}): {check.command}\n{output}")
        return "\n\n".join(failures)

    def _agent(
        self, job: Job, kind: str, cfg: RepoConfig, ws: Workspace, prompt: str, *,
        writable: bool, schema: type[BaseModel] | None = None,
    ) -> AgentRun:  # fmt: skip
        self._stop_if_cancelled(job)
        left = job.budget_usd - job.cost_usd
        if left < 0.05:
            raise StageFailed(f"Budget used up (${job.cost_usd:.2f} of ${job.budget_usd:.2f})")
        self.store.doing(job, DOING[kind])
        run = self.agent.run(
            job.id, cfg.image, ws.tree, prompt, writable=writable, schema=schema,
            budget_usd=min(left, self.settings.step_budget_usd),
        )  # fmt: skip
        if self.store.get(job.id).worker_id != job.worker_id:
            raise LeaseLost(job.id)
        self.store.log(
            job.id, kind, run.text, ok=run.ok, cost_usd=run.cost_usd, duration_s=run.duration_s
        )
        self.store.save(job, cost_usd=job.cost_usd + run.cost_usd)
        self._stop_if_cancelled(job)
        if not run.ok:
            raise StageFailed(f"The {kind} agent did not finish:\n{run.text}")
        return run

    @staticmethod
    def _parse[T: BaseModel](schema: type[T], run: AgentRun) -> T:
        try:
            return schema.model_validate(run.data)
        except ValidationError as e:
            raise StageFailed(f"The agent returned an invalid {schema.__name__}: {e}") from e

    def _stop_if_cancelled(self, job: Job) -> None:
        current = self.store.get(job.id)
        if current.worker_id != job.worker_id:
            raise LeaseLost(job.id)  # the user stopped this step: record nothing more
        if current.cancel_requested:
            raise Cancelled

    @staticmethod
    def _config(ws: Workspace, sha: str) -> RepoConfig:
        return RepoConfig.parse(show(ws.gitdir, sha, "factory.toml"))
