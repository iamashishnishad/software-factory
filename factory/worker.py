import logging
import os
import signal
import socket
import threading
import time
import uuid
from collections.abc import Sequence
from types import FrameType

from factory.agent import ClaudeCode
from factory.config import Settings
from factory.models import RUNNABLE, Job, Status
from factory.pipeline import Pipeline
from factory.sandbox import DockerSandbox
from factory.store import LeaseLost, NotFound, Store

log = logging.getLogger("factory.worker")


class Worker:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        pipeline: Pipeline,
        stages: Sequence[Status] = RUNNABLE,
    ) -> None:
        self.stages = stages
        self.settings, self.store, self.pipeline = settings, store, pipeline
        self.id = f"{socket.gethostname()[:30]}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.stopping = threading.Event()

    def tick(self) -> bool:
        """Run one stage of one job. False if there was nothing to do."""
        job = self.store.claim(self.id, self.settings.lease_s, self.stages)
        if job is None:
            return False
        log.info("job=%s stage=%s start", job.id, job.status)
        done = threading.Event()
        beat = threading.Thread(target=self._heartbeat, args=(job, done), daemon=True)
        beat.start()
        try:
            self.pipeline.run(job)
            log.info("job=%s now=%s cost=%.2f", job.id, job.status, job.cost_usd)
        except LeaseLost:
            log.warning("job=%s was stopped, or taken over by another worker", job.id)
        except Exception as e:
            log.exception("job=%s crashed", job.id)
            self._fail(job, e)
        finally:
            done.set()
            beat.join()
        return True

    def _fail(self, job: Job, error: Exception) -> None:
        try:
            self.store.log(job.id, "crashed", repr(error), ok=False)
            self.store.finish_stage(
                job, Status.FAILED, failed_stage=job.status, error=f"Internal error: {error!r}"
            )
        except Exception:  # database is down: the lease runs out and the stage starts again
            log.exception("job=%s could not be marked as failed", job.id)

    def _heartbeat(self, job: Job, done: threading.Event) -> None:
        owner = self.id
        last_ok = time.monotonic()
        while not done.wait(min(self.settings.lease_s / 4, 5)):
            try:
                keep_going = self.store.heartbeat(job.id, owner, self.settings.lease_s)
                last_ok = time.monotonic()
            except Exception:
                log.exception("heartbeat failed")
                keep_going = time.monotonic() - last_ok < self.settings.lease_s * 0.7
            if not keep_going and not done.is_set():
                self.pipeline.sandbox.kill(job.id)

    def clean(self) -> None:
        """Delete workspaces of finished jobs. The branch stays in your repo."""
        root = self.settings.work_root
        for path in root.iterdir() if root.is_dir() else ():
            try:
                job = self.store.get(path.name)
                if job.status in (Status.DONE, Status.CANCELLED):
                    self.pipeline.workspace(job).delete()
            except (NotFound, ValueError):
                continue

    def loop(self) -> None:
        log.info("worker %s ready", self.id)
        while not self.stopping.is_set():
            try:
                busy = self.tick()
                if not busy:
                    self.clean()
            except Exception:
                log.exception("worker error; trying again")
                busy = False
            if not busy:
                self.stopping.wait(2)


def main(settings: Settings, store: Store) -> None:
    if not settings.anthropic_api_key:
        raise SystemExit("Set ANTHROPIC_API_KEY in .env first")
    sandbox = DockerSandbox()
    pipeline = Pipeline(settings, store, sandbox, ClaudeCode(settings, sandbox))
    worker = Worker(settings, store, pipeline)

    def stop(_signal: int, _frame: FrameType | None) -> None:
        log.info("stopping after the current stage")
        worker.stopping.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    worker.loop()
