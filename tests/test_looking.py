"""What Claude reads during a step shows up on the page, and nothing else does."""

import io
import json
from pathlib import Path

import pytest
from test_ui import client

from factory import cli, service
from factory.looking import note


@pytest.fixture
def job(kit):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    claimed = kit.store.claim("w-1-a", 60)
    kit.store.doing(claimed, "Claude: writing the spec")
    (kit.settings.work_root / job / "tree" / "app").mkdir(parents=True)
    return job


def look(kit, tool, cwd="/", **data):
    note(kit.settings, kit.store, {"tool_name": tool, "tool_input": data, "cwd": str(cwd)})


def seen(kit, job):
    return [e.detail for e in kit.store.events(job) if e.kind == "look"]


def test_exploring_is_shown_in_plain_words(kit, job):
    tree = kit.settings.work_root.resolve() / job / "tree"
    look(kit, "Read", file_path=f"{tree}/app/main.py")
    look(kit, "Read", file_path=f"{tree}/app/main.py", offset=200)  # the next part of it
    look(kit, "Grep", pattern="class  Customer", path=f"{tree}/app")
    look(kit, "Glob", cwd=tree, pattern="**/*.py")
    look(kit, "Bash", command=f"cat '{tree}/a.py'", description="Read the routes")
    want = ["Reading app/main.py", "Searching for “class Customer” in app"]
    want += ["Looking for **/*.py files", "Read the routes"]
    assert seen(kit, job) == want
    doing = client(kit).get("/doing").json()
    assert [e["detail"] for e in doing[job]] == want


def test_anything_outside_the_job_is_left_out(kit, job):
    root = kit.settings.work_root.resolve()
    look(kit, "Read", file_path="/etc/hosts")
    look(kit, "Read", file_path=f"{root}/{job}/task.md")
    look(kit, "Read", file_path=f"{root}/{job}/tree/../../../secret.txt")
    look(kit, "Read", file_path=f"{root}/other/tree/a.py")
    look(kit, "Bash", command=f"TOKEN=abc ls {root}/{job}/tree")  # no words of its own
    look(kit, "Write", file_path=f"{root}/{job}/tree/a.py")
    assert seen(kit, job) == []


def test_a_finished_step_gets_no_more_notes(kit, job):
    kit.store.stop(job)
    look(kit, "Read", file_path=f"{kit.settings.work_root.resolve()}/{job}/tree/a.py")
    assert seen(kit, job) == [] and client(kit).get("/doing").json() == {}


def test_the_hook_stays_silent_when_something_breaks(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    monkeypatch.setattr(cli, "store", lambda: None)
    cli.look_hook()
    assert capsys.readouterr().out == ""
    settings = Path(__file__).parents[1] / ".claude" / "settings.json"
    hooks = json.loads(settings.read_text())["hooks"]
    assert hooks["PreToolUse"][0]["hooks"][0]["async"] is True
