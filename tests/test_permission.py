import os
import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import event, update
from test_ui import client

from factory import permission, service
from factory.models import Permission, now
from factory.store import Conflict

ME, CLAUDE, UV, SERVER = os.getpid(), 900001, 900002, 900003


def same_session():
    return {ME: (CLAUDE, "sh"), CLAUDE: (500, "claude"), UV: (CLAUDE, "uv"), SERVER: (UV, "python")}


def other_session():
    procs = {ME: (900009, "sh"), 900009: (500, "claude"), 500: (1, "Code")}
    return same_session() | procs


@pytest.fixture
def job(kit):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    assert kit.store.claim(f"my-mac.local-{SERVER}-abc123", 60)
    permission.page_seen(kit.settings)
    return job


def request(tool="Bash", cwd="/", **data):
    return {"tool_name": tool, "tool_input": data, "cwd": cwd}


def ask(kit, req, procs=same_session, wait_s=5):
    return permission.ask(kit.settings, kit.store, req, procs=procs, wait_s=wait_s, poll_s=0.02)


def ask_and_click(kit, req, **answer):
    out = {}
    t = threading.Thread(target=lambda: out.update(got=ask(kit, req)))
    t.start()
    c, end = client(kit), time.monotonic() + 5
    while not (found := c.get("/permissions").json()) and time.monotonic() < end:
        time.sleep(0.02)
    assert c.post(f"/permissions/{found[0]['id']}", json=answer).status_code == 200
    t.join(5)
    assert c.get("/permissions").json() == []
    return found[0], out["got"]["hookSpecificOutput"]["decision"]


def test_allow_and_deny_from_the_page(kit, job):
    shown, decision = ask_and_click(kit, request(command="pytest -q"), allow=True)
    assert shown["input"] == {"command": "pytest -q"} and shown["job_id"] == job
    assert decision == {"behavior": "allow"}
    _, decision = ask_and_click(kit, request(command="rm -rf x"), allow=False)
    assert decision["behavior"] == "deny"
    assert [(e.kind, e.ok) for e in kit.store.events(job)][-2:] == [
        ("permission", True),
        ("permission", False),
    ]


def test_allow_all_edits_covers_only_files_of_this_job(kit, job, tmp_path):
    tree = kit.settings.work_root / job / "tree"
    tree.mkdir(parents=True)
    (tree / "out").symlink_to(tmp_path)
    first = request("Write", file_path=str(tree / "a.py"), content="x")
    shown, _ = ask_and_click(kit, first, allow=True, all_edits=True)
    assert shown["job_edit"]
    again = ask(kit, request("Edit", file_path=str(tree / "b.py")))
    assert again["hookSpecificOutput"]["decision"]["behavior"] == "allow"
    for path in ("../../x", "out/x", ".git/hooks/pre-commit", "/etc/hosts"):
        assert ask(kit, request("Write", cwd=str(tree), file_path=path), wait_s=0.05) is None
    assert ask(kit, request(command="ls"), wait_s=0.05) is None


def test_stays_silent_when_it_should(kit, job):
    run = request(command="ls")
    assert ask(kit, run, procs=other_session, wait_s=0.05) is None
    assert kit.store.open_permissions() == []
    assert ask(kit, request(command="uv run factory  approve x")) is None
    assert ask(kit, request("AskUserQuestion")) is None
    os.utime(kit.settings.work_root / permission.PAGE_SEEN, (1, 1))
    assert ask(kit, run) is None  # the page is closed
    assert kit.store.open_permissions() == []


def test_cannot_answer_when_claude_stopped_waiting(kit, job):
    asked = kit.store.ask_permission(job, "Bash", {"command": "ls"}, "/")
    with kit.store.session.begin() as s:
        s.execute(update(Permission).values(seen_at=now() - timedelta(seconds=30)))
    assert kit.store.open_permissions() == []
    with pytest.raises(Conflict):
        kit.store.answer_permission(asked, True)


def test_listing_questions_uses_one_connection_at_a_time(kit, job):
    """Two at once can block each other for good while Claude writes."""
    kit.store.ask_permission(job, "Bash", {"command": "ls"}, "/")
    out, most = 0, 0

    def taken(*_):
        nonlocal out, most
        out += 1
        most = max(most, out)

    def given_back(*_):
        nonlocal out
        out -= 1

    event.listen(kit.store.engine, "checkout", taken)
    event.listen(kit.store.engine, "checkin", given_back)
    assert len(kit.store.open_permissions()) == 1 and most == 1
