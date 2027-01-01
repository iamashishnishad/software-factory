"""All database writes. Status changes are compare-and-set, so a stale worker cannot win."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Engine, and_, case, create_engine, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from factory.models import GATES, RUNNABLE, Event, Job, Permission, Status, now

MAX_CLAIMS = 3
STOPPED = "Stopped by you"  # a failed job with this error was stopped; the page checks for it


QUESTION = "Question"  # a Permission row that wants words, not a yes or no


class Conflict(Exception):
    """The job is not in a state that allows this action."""


class NotFound(Exception):
    pass


class LeaseLost(Exception):
    pass


class Store:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.session: sessionmaker[Session] = sessionmaker(engine, expire_on_commit=False)

    @classmethod
    def connect(cls, url: str) -> "Store":
        return cls(create_engine(url, pool_pre_ping=True))

    # ---- reads
    def get(self, job_id: str) -> Job:
        with self.session() as s:
            job = s.get(Job, job_id)
            if job is None:
                raise NotFound(f"No job {job_id}")
            return job

    def recent(self, limit: int = 50) -> list[Job]:
        with self.session() as s:
            return [*s.scalars(select(Job).order_by(Job.created_at.desc()).limit(limit))]

    def events(self, job_id: str) -> list[Event]:
        with self.session() as s:
            return [*s.scalars(select(Event).where(Event.job_id == job_id).order_by(Event.id))]

    def latest(self, job_ids: list[str], limit: int = 12) -> dict[str, list[Event]]:
        """The newest notes, files and looks of the step each job is in, oldest first."""
        out = {}
        with self.session() as s:
            for job in s.scalars(select(Job).where(Job.id.in_(job_ids))):
                kinds = Event.kind.in_(("note", "file", "look"))
                new = Event.created_at >= (job.activity_at or job.created_at)
                query = select(Event).where(Event.job_id == job.id, kinds, new)
                out[job.id] = [*s.scalars(query.order_by(Event.id.desc()).limit(limit))][::-1]
        return out

    def held(self) -> list[str]:
        """Ids of jobs a live worker is on, oldest first."""
        with self.session() as s:
            live = (Job.status.in_(RUNNABLE), Job.lease_until > now(), ~Job.cancel_requested)
            return [*s.scalars(select(Job.id).where(*live).order_by(Job.created_at))]

    # ---- human actions
    def create(self, **fields: Any) -> Job:
        with self.session.begin() as s:
            job = Job(**fields)
            s.add(job)
            s.flush()
            s.add(Event(job_id=job.id, kind="submitted", detail=job.title))
        return job

    def approve(self, job_id: str, seen: datetime | None = None) -> Job:
        """`seen` is the updated_at of what the human read; anything newer is refused."""
        target = {Status.SPEC_REVIEW: Status.BUILD, Status.MERGE_REVIEW: Status.MERGE}
        return self._decide(job_id, GATES, target, "approved", seen=seen, feedback=None, attempt=0)

    def request_changes(self, job_id: str, feedback: str, seen: datetime | None = None) -> Job:
        target = {Status.SPEC_REVIEW: Status.SPEC, Status.MERGE_REVIEW: Status.BUILD}
        return self._decide(
            job_id,
            GATES,
            target,
            "changes_requested",
            feedback,
            seen=seen,
            feedback=feedback,
            attempt=0,
        )

    def retry(self, job_id: str, add_budget: float = 0) -> Job:
        job = self.get(job_id)
        stage = Status(job.failed_stage or Status.SPEC)
        return self._decide(
            job_id,
            (Status.FAILED,),
            {Status.FAILED: stage},
            "retried",
            attempt=0,
            budget_usd=job.budget_usd + add_budget,
        )

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job.status in (Status.DONE, Status.CANCELLED):
            raise Conflict(f"Job is already {job.status}")
        with self.session.begin() as s:
            idle = or_(Job.status.not_in(RUNNABLE), Job.lease_until.is_(None))
            stopped = s.execute(
                update(Job)
                .where(Job.id == job_id, idle, Job.status.not_in((Status.DONE, Status.CANCELLED)))
                .values(status=Status.CANCELLED)
                .returning(Job.id)
            ).first()
            if not stopped:  # a worker holds it; its heartbeat will see the flag
                s.execute(update(Job).where(Job.id == job_id).values(cancel_requested=True))
            s.add(Event(job_id=job_id, kind="cancel_requested"))
        return self.get(job_id)

    def stop(self, job_id: str) -> Job:
        """Stop the running step at once. `retry` starts that step again."""
        job = self.get(job_id)
        # A merge takes a moment and must not be cut in half.
        if job.status not in (Status.SPEC, Status.BUILD):
            raise Conflict(f"Job is in {job.status!r}; only writing a spec or code can be stopped")
        with self.session.begin() as s:
            stopped = s.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == job.status)
                .values(
                    status=Status.FAILED,
                    failed_stage=job.status,
                    error=STOPPED,
                    worker_id=None,  # the worker loses the job, so it can save nothing more
                    lease_until=None,
                    activity=None,
                )
                .returning(Job.id)
            ).first()
            if not stopped:
                raise Conflict("Job changed at the same moment; look at it again")
            s.execute(
                update(Permission)
                .where(Permission.job_id == job_id, Permission.status == "pending")
                .values(status="denied")
            )
            s.add(Event(job_id=job_id, kind="stopped", detail=f"at {job.status}"))
        return self.get(job_id)

    def _decide(
        self,
        job_id: str,
        allowed: tuple[Status, ...],
        target: dict[Status, Status],
        kind: str,
        detail: str = "",
        seen: datetime | None = None,
        **values: Any,
    ) -> Job:
        job = self.get(job_id)
        if job.status not in allowed:
            raise Conflict(f"Job is in {job.status!r}; this needs {' or '.join(allowed)}")
        if seen and seen != job.updated_at:
            raise Conflict("The job changed since you opened it; look at it again")
        with self.session.begin() as s:
            changed = s.execute(
                update(Job)
                .where(
                    Job.id == job_id,
                    Job.status == job.status,
                    Job.updated_at == job.updated_at,
                )
                .values(status=target[Status(job.status)], claims=0, error=None, **values)
                .returning(Job.id)
            ).first()
            if not changed:
                raise Conflict("Job changed at the same moment; look at it again")
            s.add(Event(job_id=job_id, kind=kind, detail=detail or f"at {job.status}"))
        return self.get(job_id)

    # ---- worker
    def claim(
        self, worker_id: str, lease_s: int, stages: Sequence[Status] = RUNNABLE
    ) -> Job | None:
        with self.session.begin() as s:
            t = now()
            free = or_(Job.lease_until.is_(None), Job.lease_until < t)
            job = s.scalar(
                select(Job)
                .where(Job.status.in_(stages), free)
                .order_by(Job.updated_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            # Row locks do this on Postgres; the repeated conditions make it safe on any database.
            won = s.execute(
                update(Job)
                .where(Job.id == job.id, Job.status == job.status, Job.claims == job.claims, free)
                .values(
                    worker_id=worker_id,
                    lease_until=t + timedelta(seconds=lease_s),
                    claims=Job.claims + 1,
                )
                .returning(Job.id)
                .execution_options(synchronize_session=False)
            ).first()
            if not won:
                return None
            s.refresh(job)
            if job.cancel_requested:
                job.status = Status.CANCELLED
            elif job.claims > MAX_CLAIMS:
                job.failed_stage, job.status = job.status, Status.FAILED
                job.error = f"The worker stopped {MAX_CLAIMS} times during this stage"
            if job.status not in RUNNABLE:
                job.worker_id = job.lease_until = None
                s.add(Event(job_id=job.id, kind=job.status, ok=False, detail=job.error or ""))
                return None
            return job

    def heartbeat(self, job_id: str, worker_id: str, lease_s: int) -> bool:
        """Extend the lease. False means stop: the job was cancelled or taken over."""
        with self.session.begin() as s:
            row = s.execute(
                update(Job)
                .where(Job.id == job_id, Job.worker_id == worker_id)
                .values(lease_until=now() + timedelta(seconds=lease_s))
                .returning(Job.cancel_requested)
            ).first()
            return row is not None and not row[0]

    def save(self, job: Job, **values: Any) -> None:
        """Write fields for a job this worker still owns, and mirror them on `job`."""
        with self.session.begin() as s:
            owned = s.execute(
                update(Job)
                .where(Job.id == job.id, Job.worker_id == job.worker_id)
                .values(**values)
                .returning(Job.id)
            ).first()
            if not owned:
                raise LeaseLost(job.id)
        for key, value in values.items():
            setattr(job, key, value)

    def doing(self, job: Job, activity: str) -> None:
        """Say what is running now, for whoever is watching."""
        self.save(job, activity=activity[:200], activity_at=now())

    def finish_stage(self, job: Job, status: Status, **values: Any) -> None:
        self.save(
            job, status=status, claims=0, worker_id=None, lease_until=None, activity=None, **values
        )

    def release(self, job_id: str, worker_id: str) -> None:
        """Give an unfinished stage back, as if this worker had never started it."""
        with self.session.begin() as s:
            s.execute(
                update(Job)
                .where(Job.id == job_id, Job.worker_id == worker_id)
                .values(
                    worker_id=None,
                    lease_until=None,
                    activity=None,
                    claims=0,
                    attempt=case((Job.attempt > 0, Job.attempt - 1), else_=0),
                )
            )

    def log(
        self, job_id: str, kind: str, detail: str = "", *, ok: bool = True,
        cost_usd: float = 0, duration_s: float = 0,
    ) -> None:  # fmt: skip
        with self.session.begin() as s:
            s.add(
                Event(
                    job_id=job_id,
                    kind=kind,
                    ok=ok,
                    detail=detail[-20_000:].replace("\x00", ""),
                    cost_usd=cost_usd,
                    duration_s=round(duration_s, 1),
                )
            )

    # ---- permission questions
    def ask_permission(self, job_id: str, tool: str, data: dict[str, Any], cwd: str) -> str:
        with self.session.begin() as s:
            p = Permission(job_id=job_id, tool=tool[:200], input=data, cwd=cwd)
            s.add(p)
            s.flush()
            return p.id

    def permission_status(self, permission_id: str) -> str:
        """Called by the waiting hook; also shows that it is still waiting."""
        with self.session.begin() as s:
            return s.execute(
                update(Permission)
                .where(Permission.id == permission_id)
                .values(seen_at=now())
                .returning(Permission.status)
            ).scalar_one()

    def open_permissions(self) -> list[Permission]:
        held = self.held()  # before the next session: two at once can block each other
        with self.session() as s:
            query = select(Permission).where(*self._waiting()).order_by(Permission.created_at)
            # A question belongs to the running step, so it goes when the step is stopped.
            return [p for p in s.scalars(query) if p.tool != QUESTION or p.job_id in held]

    def answer_question(self, question_id: str, text: str) -> None:
        with self.session.begin() as s:
            waiting = (Permission.id == question_id, Permission.tool == QUESTION, *self._waiting())
            p = s.scalar(select(Permission).where(*waiting).with_for_update())
            if p is None:
                raise Conflict("Claude is not waiting for this answer any more")
            p.status, p.input = "allowed", {**p.input, "answer": text}
            detail = f"{p.input['question']}\n\nYour answer: {text}"
            s.add(Event(job_id=p.job_id, kind="answered", detail=detail))

    def question_answer(self, question_id: str, job_id: str) -> str | None:
        """The user's answer, or None while there is none. Also shows that Claude still waits."""
        with self.session() as s:
            p = s.get(Permission, question_id)
            if p is None or p.tool != QUESTION or p.job_id != job_id:
                raise NotFound("No such question in this job")
        self.permission_status(question_id)
        return p.input.get("answer")

    def answer_permission(self, permission_id: str, allow: bool, all_edits: bool = False) -> None:
        with self.session.begin() as s:
            row = s.execute(
                update(Permission)
                .where(
                    Permission.id == permission_id,
                    Permission.tool != QUESTION,
                    *self._waiting(),
                )
                .values(
                    status="allowed" if allow else "denied",
                    all_edits=allow and all_edits,
                )
                .returning(Permission.job_id, Permission.tool, Permission.input)
            ).first()
            if row is None:
                raise Conflict("Claude is not waiting for this answer any more")
            what = "Allowed all file edits in this job, starting with" if all_edits else "Allowed"
            data = "\n".join(f"{k}: {v}" for k, v in row.input.items())
            detail = f"{what if allow else 'Denied'} {row.tool}\n{data}"[:4000]
            s.add(Event(job_id=row.job_id, kind="permission", ok=allow, detail=detail))

    def edits_allowed(self, job_id: str) -> bool:
        with self.session() as s:
            q = select(Permission.id).where(
                Permission.job_id == job_id,
                Permission.status == "allowed",
                Permission.all_edits,
            )
            return s.scalar(q.limit(1)) is not None

    @staticmethod
    def _waiting() -> tuple[Any, ...]:
        """Still open, and the hook behind it is alive."""
        hook, question = now() - timedelta(seconds=10), now() - timedelta(minutes=3)
        alive = or_(
            Permission.seen_at > hook,  # between two calls Claude is quiet for a moment
            and_(Permission.tool == QUESTION, Permission.seen_at > question),
        )
        return (Permission.status == "pending", alive)
