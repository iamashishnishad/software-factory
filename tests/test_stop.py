import threading
import time

import pytest
from conftest import SPEC
from fastapi.testclient import TestClient

from factory import handoff, service
from factory.api import create_app
from factory.doctor import ROOT
from factory.gitops import Workspace
from factory.handoff import HandoffAgent
from factory.pipeline import Pipeline
from factory.store import STOPPED, Conflict
from factory.worker import Worker


def building(kit):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    kit.worker.tick()
    kit.store.approve(job)
    return job


def test_stop_a_running_build_then_start_again(kit):
    kit.settings.lease_s = 1
    job = building(kit)
    c = TestClient(create_app(kit.settings, kit.store))
    c.headers["Authorization"] = f"Bearer {kit.settings.api_token}"

    def slow(tree):
        (tree / "hello.txt").write_text("half done\n")
        assert c.post(f"/jobs/{job}/stop", json={}).status_code == 200
        time.sleep(0.8)

    kit.agent.builds = [slow, lambda tree: (tree / "hello.txt").write_text("hi\n")]
    kit.worker.tick()
    found = kit.store.get(job)
    assert (found.status, found.failed_stage, found.error) == ("failed", "build", STOPPED)
    assert found.worker_id is None and job in kit.sandbox.killed
    assert [e.kind for e in kit.store.events(job)][-1] == "stopped"  # nothing was saved after it
    assert not kit.worker.tick()

    kit.store.retry(job)
    kit.worker.tick()
    assert kit.store.get(job).status == "merge_review"
    assert kit.store.get(job).spec == SPEC


def test_stop_ends_the_task_claude_code_has(kit):
    kit_stop = threading.Event()
    agent = HandoffAgent(kit.settings, kit.store, kit_stop, poll_s=0.02)
    worker = Worker(kit.settings, kit.store, Pipeline(kit.settings, kit.store, kit.sandbox, agent))
    job = building(kit)
    thread = threading.Thread(target=worker.tick)
    thread.start()
    end = time.monotonic() + 10
    while not (tasks := handoff.open_tasks(kit.settings, kit.store)) and time.monotonic() < end:
        time.sleep(0.02)
    asked = kit.store.ask_permission(job, "Bash", {"command": "ls"}, "/")
    kit.store.stop(job)
    thread.join(5)
    assert not thread.is_alive()
    assert kit.store.permission_status(asked) == "denied"
    with pytest.raises(Conflict, match="Stop working on it"):
        handoff.submit_result(kit.settings, kit.store, tasks[0]["task_id"], "late", None)
    assert kit.store.get(job).error == STOPPED


def test_stop_only_while_writing(kit):
    job = building(kit)
    kit.worker.tick()
    for status in ("merge_review", "merge"):
        assert kit.store.get(job).status == status
        with pytest.raises(Conflict):
            kit.store.stop(job)
        if status == "merge_review":
            kit.store.approve(job)


def test_page_knows_a_stopped_job():
    assert f'"{STOPPED}"' in (ROOT / "factory/ui.html").read_text()


def test_starting_a_spec_again_keeps_the_folder_but_nothing_in_it(kit):
    """Docker on macOS refuses to mount a folder that was deleted and made again."""
    ws = Workspace(kit.settings.work_root, "j", kit.repo, "main")
    ws.create()
    before = ws.tree.stat().st_ino
    (ws.tree / "sub").mkdir()
    (ws.tree / "sub" / "old").write_text("x")
    (ws.tree / "link").symlink_to(kit.repo)
    (ws.dir / "task.json").write_text("{}")
    ws.create()
    assert ws.tree.stat().st_ino == before
    assert sorted(p.name for p in ws.tree.iterdir()) == [".gitignore", "factory.toml"]
    assert sorted(p.name for p in ws.dir.iterdir()) == ["git", "tree"]
    assert (kit.repo / "factory.toml").exists()
