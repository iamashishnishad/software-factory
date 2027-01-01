"""Notes every file the builder touches in the job's history, while it works. The page's server
runs this, so it covers any builder and never slows one down."""

import logging
import threading

from factory.config import Settings, resolve_repo
from factory.gitops import GitError, Workspace
from factory.models import Job
from factory.pipeline import DOING
from factory.store import Store

log = logging.getLogger("factory.watch")
Snapshot = dict[str, tuple[object, ...]]


class Watcher:
    def __init__(self, settings: Settings, store: Store) -> None:
        self.settings, self.store = settings, store
        self.stopping = threading.Event()
        self.seen: dict[str, tuple[int, str, Snapshot]] = {}  # job -> attempt, commit, files

    def tick(self) -> None:
        held = self.store.held()
        self.seen = {k: v for k, v in self.seen.items() if k in held}
        for job_id in held:
            job = self.store.get(job_id)
            if job.activity == DOING["build"]:
                try:
                    self._look(job)
                except (GitError, OSError, ValueError):  # the folder is being reset right now
                    continue

    def _look(self, job: Job) -> None:
        repo = resolve_repo(self.settings.repos_root, job.repo)
        ws = Workspace(self.settings.work_root, job.id, repo, job.base_branch)
        head = ws.head()
        rows = {str(r["path"]): r for r in ws.live_changes("HEAD")}
        files: Snapshot = {}
        for path, r in rows.items():
            p = ws.tree / path
            stat = p.lstat() if p.exists() or p.is_symlink() else None
            files[path] = (r["added"], r["removed"], stat and stat.st_mtime_ns)
        now = self.store.get(job.id)
        if ws.head() != head or (now.activity, now.attempt) != (job.activity, job.attempt):
            return  # the step ended while we looked
        attempt, commit, before = self.seen.get(job.id, (-1, "", {}))
        if attempt != job.attempt:
            if self._already_noted(job.id):  # the page was restarted during this step
                self.seen[job.id] = (job.attempt, head, files)
                return
            before = {}
        elif commit != head:
            return  # already committed: the builder is done
        self.seen[job.id] = (job.attempt, head, files)
        for path, state in files.items():
            if before.get(path) == state:
                continue
            r = rows[path]
            verb = "Edited" if path in before or not r["new"] else "Created"
            if state[2] is None:
                verb = "Deleted"
            count = f"  +{r['added']} -{r['removed']}" if r["added"] is not None else ""
            self.store.log(job.id, "file", f"{verb} {path}{count}")
        for path in before.keys() - files.keys():
            self.store.log(job.id, "file", f"Undid changes to {path}")

    def _already_noted(self, job_id: str) -> bool:
        for e in reversed(self.store.events(job_id)):
            if e.kind not in ("note", "look"):
                return e.kind == "file"
        return False

    def loop(self) -> None:
        while not self.stopping.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("could not look at the running builds")
            self.stopping.wait(1)
