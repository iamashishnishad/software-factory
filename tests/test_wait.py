import shlex
import threading
import time

from typer.testing import CliRunner

from factory import cli, service
from factory.mcp_server import _job
from factory.models import Status


def waiting(kit, monkeypatch, job, *args):
    """Run `factory wait` in the background, as Claude Code does."""
    monkeypatch.setattr(cli, "store", lambda: kit.store)
    out = []
    thread = threading.Thread(
        target=lambda: out.append(CliRunner().invoke(cli.app, ["wait", job, *args]))
    )
    thread.start()
    return thread, out


def test_wait_ends_when_the_user_decides(kit, monkeypatch):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    kit.worker.tick()
    thread, out = waiting(kit, monkeypatch, job)
    time.sleep(1.3)
    assert thread.is_alive() and kit.store.get(job).status == "spec_review"
    kit.store.approve(job)
    thread.join(5)
    assert out[0].exit_code == 0 and "is now 'build'" in out[0].output


def test_wait_ends_when_a_blocked_merge_returns_to_the_same_gate(kit, monkeypatch):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    kit.worker.tick()
    thread, out = waiting(kit, monkeypatch, job)
    time.sleep(0.3)
    kit.store.request_changes(job, "more")
    kit.worker.tick()
    assert kit.store.get(job).status == "spec_review"
    thread.join(5)
    assert not thread.is_alive() and "The user decided" in out[0].output


def test_wait_gives_up_and_never_decides(kit, monkeypatch):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    kit.worker.tick()
    thread, out = waiting(kit, monkeypatch, job, "--hours", "0")
    thread.join(5)
    assert "No decision" in out[0].output and kit.store.get(job).status == "spec_review"


def test_claude_gets_the_wait_command_only_at_a_gate(kit):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    assert "wait_command" not in _job(kit.store.get(job))
    kit.worker.tick()
    found = kit.store.get(job)
    assert found.status == Status.SPEC_REVIEW
    assert shlex.split(_job(found)["wait_command"])[-3:] == ["factory", "wait", job]


def test_wait_without_a_job_ends_when_a_new_ticket_needs_claude(kit, monkeypatch):
    found = []
    monkeypatch.setattr("factory.handoff.open_tasks", lambda *_: found)
    monkeypatch.setattr(cli, "store", lambda: kit.store)
    out = []
    thread = threading.Thread(target=lambda: out.append(CliRunner().invoke(cli.app, ["wait"])))
    thread.start()
    time.sleep(0.5)
    assert thread.is_alive()
    found.append({"job_id": "abc", "task_id": "abc-1"})
    thread.join(5)
    assert "Work is ready on abc" in out[0].output
