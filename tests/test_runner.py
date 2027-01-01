import shutil
import subprocess
import time
import urllib.request

import pytest
from conftest import sh

from factory import service
from factory.api import create_app
from factory.runner import AppRunner
from factory.store import Conflict

IMAGE = "factory-sandbox:latest"


def has_image():
    if not shutil.which("docker"):
        return False
    try:
        cmd = ["docker", "image", "inspect", IMAGE]
        return subprocess.run(cmd, capture_output=True, timeout=10).returncode == 0
    except subprocess.TimeoutExpired:
        return False


needs_docker = pytest.mark.skipif(not has_image(), reason="needs Docker and the sandbox image")


def ready(kit, run=""):
    """A job whose code waits for approval. `run` is the [run] part of factory.toml."""
    if run:
        with (kit.repo / "factory.toml").open("a") as f:
            f.write(f"[run]\n{run}\n")
        sh(kit.repo, "commit", "-qam", "run")
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    kit.worker.tick()
    kit.store.approve(job)
    kit.worker.tick()
    assert kit.store.get(job).status == "merge_review"
    return job


@pytest.fixture
def runner(kit):
    r = AppRunner(kit.settings, kit.store)
    yield r
    r.stop()


def wait_for(runner, job, state):
    end = time.monotonic() + 30
    while (now := runner.status(job))["state"] != state:
        assert time.monotonic() < end and now["state"] == "starting", now
        time.sleep(0.1)
    return now


def test_says_what_is_missing(kit, runner):
    early = service.submit(kit.settings, kit.store, "demo", "Early").id
    assert runner.status(early)["state"] == "unavailable"
    with pytest.raises(Conflict, match="no finished code"):
        runner.start(early)
    kit.store.cancel(early)
    job = ready(kit)
    assert "[run]" in runner.status(job)["why"]


def test_status_needs_the_token(kit, runner):
    from fastapi.testclient import TestClient

    c = TestClient(create_app(kit.settings, kit.store, runner))
    job = ready(kit, 'command = "true"')
    for call in (c.get, c.post):
        assert call(f"/jobs/{job}/app").status_code in (401, 403)
    c.headers["Authorization"] = f"Bearer {kit.settings.api_token}"
    assert c.get(f"/jobs/{job}/app").json()["state"] == "off"


@needs_docker
def test_run_the_approved_looking_version_offline(kit, runner):
    job = ready(kit, 'command = "python3 -m http.server 9000 --bind 127.0.0.1"\nport = 9000')
    runner.start(job)
    url = wait_for(runner, job, "running")["url"]
    assert url.startswith("http://127.0.0.1:")
    for _ in range(3):
        with urllib.request.urlopen(f"{url}/hello.txt", timeout=10) as r:
            assert r.read() == b"hi\n"
    assert "GET /hello.txt" in runner.status(job)["log"]
    inside = "import socket; socket.create_connection(('host.docker.internal', 5433), 3)"
    name = f"factory-run-{job}"
    tried = subprocess.run(["docker", "exec", name, "python3", "-c", inside], capture_output=True)
    assert tried.returncode != 0  # it cannot reach this computer
    runner.stop(job)
    assert runner.status(job)["state"] == "off"
    assert subprocess.run(["docker", "inspect", name], capture_output=True).returncode != 0
    with pytest.raises(OSError):
        urllib.request.urlopen(url, timeout=3)
    assert not [*kit.settings.work_root.glob("run-*")]
    runner.start(job)  # Docker on macOS refuses a folder that was deleted and made again
    wait_for(runner, job, "running")


@needs_docker
def test_an_app_that_crashes_shows_its_log(kit, runner):
    job = ready(kit, 'command = "echo no database; exit 3"')
    runner.start(job)
    assert "no database" in wait_for(runner, job, "failed")["log"]
