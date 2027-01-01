"""Runs a job's finished app so the user can try it before approving it.

The code may not be approved yet, so it gets the same locked container as the checks, with no
network at all. Browser connections are carried in and out through `docker exec`."""

import contextlib
import shutil
import socket
import subprocess
import tarfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from pydantic import ValidationError

from factory.config import RepoConfig, RunApp, Settings, resolve_repo
from factory.gitops import GitError, git, show
from factory.models import Job, Status
from factory.sandbox import DockerSandbox
from factory.store import Conflict, Store

START_TIMEOUT_S = 60
MAX_LOG = 50_000
MAX_CONNECTIONS = 32
TRIABLE = (Status.MERGE_REVIEW, Status.MERGE, Status.DONE)
# Runs in the container: joins its own stdin and stdout to the app's port.
RELAY = """
import os, socket, sys, threading
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])), 5)
s.settimeout(None)
def up():
    while data := os.read(0, 65536):
        s.sendall(data)
    s.shutdown(socket.SHUT_WR)
threading.Thread(target=up, daemon=True).start()
while data := s.recv(65536):
    while data:
        data = data[os.write(1, data):]
"""
PROBE = "import socket, sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 2)"


@dataclass
class _App:
    job_id: str
    name: str
    folder: Path
    port: int
    process: subprocess.Popen[bytes]
    state: str = "starting"  # running, failed
    url: str | None = None
    log: bytearray = field(default_factory=bytearray)
    door: socket.socket | None = None
    closed: threading.Event = field(default_factory=threading.Event)


class AppRunner:
    """One app at a time: starting another stops the first."""

    def __init__(self, settings: Settings, store: Store) -> None:
        self.settings, self.store = settings, store
        self.app: _App | None = None
        self.lock = threading.RLock()

    def status(self, job_id: str) -> dict[str, Any]:
        out: dict[str, Any] = {"state": "off", "url": None, "log": "", "why": ""}
        app = self.app
        if app and app.job_id == job_id:
            log = app.log.decode(errors="replace")
            return {**out, "state": app.state, "url": app.url, "log": log}
        try:
            self._plan(self.store.get(job_id))
        except (Conflict, GitError, ValueError) as e:
            out |= {"state": "unavailable", "why": str(e)}
        return out

    def start(self, job_id: str) -> None:
        job = self.store.get(job_id)
        repo, image, run = self._plan(job)
        with self.lock:
            self.stop()
            self._remove_leftovers()
            # A new name each time: Docker on macOS may refuse a folder that was made again.
            folder = self.settings.work_root.resolve() / f"run-{job.id}-{uuid.uuid4().hex[:6]}"
            (folder / "tree").mkdir(parents=True)
            archive = folder / "code.tar"
            git("archive", "--format=tar", "-o", str(archive), str(job.head_sha), cwd=repo)
            try:
                with tarfile.open(archive) as tar:
                    tar.extractall(folder / "tree", filter="data")  # noqa: S202
            except tarfile.TarError as e:
                raise Conflict(f"This code cannot be unpacked safely: {e}") from e
            cmd = DockerSandbox().command(
                f"run-{job.id}", image, ["sh", "-c", run.command], folder / "tree",
                writable=True, network=False, secret_names=[],
            )  # fmt: skip
            process = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )
            app = _App(job.id, f"factory-run-{job.id}", folder, run.port, process)
            self.app = app
        threading.Thread(target=self._read_log, args=(app,), daemon=True).start()
        threading.Thread(target=self._open_when_ready, args=(app,), daemon=True).start()

    def stop(self, job_id: str | None = None) -> None:
        with self.lock:
            app = self.app
            if app is None or (job_id and app.job_id != job_id):
                return
            self.app = None
            self._close(app)
            shutil.rmtree(app.folder, ignore_errors=True)

    # ---- inside
    def _plan(self, job: Job) -> tuple[Path, str, RunApp]:
        if job.status not in TRIABLE or not job.head_sha:
            raise Conflict("There is no finished code to run yet")
        repo = resolve_repo(self.settings.repos_root, job.repo)
        # From the base branch, like the checks: the AI cannot choose what is run.
        try:
            cfg = RepoConfig.parse(show(repo, job.base_branch, "factory.toml"))
        except ValidationError as e:
            raise Conflict(f"factory.toml is not valid: {e}") from e
        if cfg.run is None:
            raise Conflict(
                f"Say how to start {job.repo}: add a [run] part to its factory.toml on "
                f"{job.base_branch}. examples/demo-api/factory.toml shows how."
            )
        return repo, cfg.image, cfg.run

    @staticmethod
    def _docker(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, check=False, timeout=30
        )

    def _remove_leftovers(self) -> None:
        """Apps of an earlier page that was killed and could not clean up."""
        found = self._docker("ps", "-aq", "--filter", "name=^factory-run-").stdout.split()
        if found:
            self._docker("rm", "-f", *found)
        for folder in self.settings.work_root.resolve().glob("run-*"):
            shutil.rmtree(folder, ignore_errors=True)

    def _close(self, app: _App) -> None:
        app.closed.set()
        if app.door:
            app.door.close()
        # Again if needed: the container may have been created only after the first try.
        for _ in range(5):
            self._docker("rm", "-f", app.name)
            try:
                app.process.wait(2)
                return
            except subprocess.TimeoutExpired:
                continue
        app.process.kill()

    def _read_log(self, app: _App) -> None:
        assert app.process.stdout  # noqa: S101
        while data := app.process.stdout.read1(65536):  # type: ignore[attr-defined]
            app.log += data
            del app.log[:-MAX_LOG]
        app.process.wait()
        if not app.closed.is_set():
            app.state, app.url = "failed", None
            app.closed.set()
            if app.door:
                app.door.close()

    def _open_when_ready(self, app: _App) -> None:
        end = time.monotonic() + START_TIMEOUT_S
        probe = ("exec", app.name, "python3", "-c", PROBE, str(app.port))
        while self._docker(*probe).returncode:
            if app.closed.wait(0.3):
                return
            if time.monotonic() > end:
                app.log += f"\nNothing answered on port {app.port} in {START_TIMEOUT_S}s".encode()
                app.state = "failed"
                self._close(app)
                return
        door = socket.create_server(("127.0.0.1", 0))
        app.door = door
        if app.closed.is_set():
            door.close()
            return
        app.url, app.state = f"http://127.0.0.1:{door.getsockname()[1]}", "running"
        slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        while True:
            slots.acquire()
            try:
                client, _ = door.accept()
            except OSError:  # closed
                return
            threading.Thread(target=self._carry, args=(app, client, slots), daemon=True).start()

    @staticmethod
    def _carry(app: _App, client: socket.socket, slots: threading.BoundedSemaphore) -> None:
        cmd = ["docker", "exec", "-i", app.name, "python3", "-c", RELAY, str(app.port)]
        try:
            with client, subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            ) as relay:  # fmt: skip
                assert relay.stdin and relay.stdout  # noqa: S101
                up = threading.Thread(target=_send, args=(client, relay.stdin), daemon=True)
                up.start()
                with contextlib.suppress(OSError):
                    while data := relay.stdout.read1(65536):  # type: ignore[attr-defined]
                        client.sendall(data)
                with contextlib.suppress(OSError):
                    client.shutdown(socket.SHUT_RDWR)  # also ends _send
                up.join(5)
        finally:
            slots.release()


def _send(client: socket.socket, pipe: IO[bytes]) -> None:
    with contextlib.suppress(OSError):
        while data := client.recv(65536):
            pipe.write(data)
            pipe.flush()
    with contextlib.suppress(OSError):
        pipe.close()
