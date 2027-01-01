"""The MCP path, driven through a real MCP client."""

import json
import threading
from pathlib import Path

import anyio
import pytest
from conftest import GOOD, SPEC
from mcp import Client
from test_ui import client as ui_client

from factory import service
from factory.handoff import HandoffAgent
from factory.mcp_server import create_server
from factory.pipeline import Pipeline
from factory.worker import Worker


@pytest.fixture
def start(kit):
    """Start background workers that hand AI steps to the MCP client."""
    running = []

    def _start():
        stop = threading.Event()
        agent = HandoffAgent(kit.settings, kit.store, stop, poll_s=0.02)
        worker = Worker(
            kit.settings, kit.store, Pipeline(kit.settings, kit.store, kit.sandbox, agent)
        )
        worker.stopping = stop
        thread = threading.Thread(target=worker.loop, daemon=True)
        thread.start()
        running.append((stop, thread))
        return stop, thread

    yield _start
    for stop, thread in running:
        stop.set()
        thread.join(10)
        assert not thread.is_alive()


def drive(kit, scenario):
    async def go():
        async with Client(create_server(kit.settings, kit.store)) as client:

            async def call(name, **args):
                res = await client.call_tool(name, args)
                text = "".join(c.text for c in res.content)
                if res.is_error:
                    raise RuntimeError(text)
                if res.structured_content is not None:
                    out = res.structured_content
                    return out["result"] if set(out) == {"result"} else out
                return json.loads(text)

            with anyio.fail_after(30):
                await scenario(client, call)

    anyio.run(go)


def test_ticket_to_merge_over_mcp(kit, start):
    start()

    async def scenario(client, call):
        job = (await call("submit_ticket", repo="demo", title="Say hi"))["job_id"]
        task = (await call("next_task"))["task"]
        assert task["kind"] == "spec"
        text = Path(task["instructions_file"]).read_text()
        assert task["workspace"] in text and "acceptance_criteria" in text

        with pytest.raises(RuntimeError, match="acceptance_criteria"):  # bad answer: try again
            await call("submit_result", task_id=task["task_id"], summary="x", data={"summary": "x"})
        await call("submit_result", task_id=task["task_id"], summary="spec", data=SPEC)

        waiting = await call("next_task")
        assert waiting["task"] is None
        assert "on the web page" in waiting["jobs"][0]["waiting_for_human"]

        kit.store.approve(job)
        task = (await call("next_task"))["task"]
        assert task["kind"] == "build"
        (Path(task["workspace"]) / "hello.txt").write_text("no\n")  # fails the check
        await call("submit_result", task_id=task["task_id"], summary="built")
        with pytest.raises(RuntimeError, match="not open"):
            await call("submit_result", task_id=task["task_id"], summary="again")

        task = (await call("next_task"))["task"]
        assert task["kind"] == "build"
        assert "failed" in Path(task["instructions_file"]).read_text()
        await call("report_progress", task_id=task["task_id"], message="Fixing the greeting")
        assert kit.store.events(job)[-1].detail == "Fixing the greeting"
        (Path(task["workspace"]) / "hello.txt").write_text("hi\n")
        await call("submit_result", task_id=task["task_id"], summary="fixed")

        task = (await call("next_task"))["task"]
        assert task["kind"] == "review"
        await call("submit_result", task_id=task["task_id"], summary="ok", data=GOOD)
        assert (await call("next_task"))["jobs"][0]["status"] == "merge_review"
        assert "+hi" in await call("show_diff", job_id=job)
        assert not (kit.repo / "hello.txt").exists()

        kit.store.approve(job)
        assert (await call("next_task"))["jobs"][0]["status"] == "done"
        assert (kit.repo / "hello.txt").read_text() == "hi\n"

    drive(kit, scenario)


def test_no_tool_can_approve(kit):
    async def scenario(client, call):
        names = {t.name for t in (await client.list_tools()).tools}
        assert "next_task" in names
        assert not [n for n in names if "approve" in n or "merge" in n]

    drive(kit, scenario)


def test_closing_the_session_gives_the_job_back(kit, start):
    async def scenario(client, call):
        job = (await call("submit_ticket", repo="demo", title="Say hi"))["job_id"]
        for _ in range(5):  # more often than MAX_CLAIMS
            stop, thread = start()
            task = (await call("next_task"))["task"]
            stop.set()
            await anyio.to_thread.run_sync(thread.join)
            with pytest.raises(RuntimeError, match="not open"):
                await call("submit_result", task_id=task["task_id"], summary="s", data=SPEC)
        found = kit.store.get(job)
        assert (found.status, found.claims, found.worker_id) == ("spec", 0, None)

    drive(kit, scenario)


def test_cancel_while_claude_has_the_task(kit, start):
    start()

    async def scenario(client, call):
        job = (await call("submit_ticket", repo="demo", title="Say hi"))["job_id"]
        assert (await call("next_task"))["task"]
        await call("cancel_job", job_id=job)
        assert (await call("next_task"))["task"] is None
        while kit.store.get(job).status != "cancelled":
            await anyio.sleep(0.05)

    drive(kit, scenario)


def test_a_question_is_asked_and_answered_on_the_page(kit, start):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    start()

    async def scenario(client, call):
        task = (await call("next_task"))["task"]
        asked = await call(
            "ask_user", task_id=task["task_id"], question="Which color?", options=["Red"], wait_s=0
        )
        assert asked["answer"] is None
        page = ui_client(kit)
        shown = page.get("/permissions").json()
        assert shown[0]["input"] == {"question": "Which color?", "options": ["Red"]}
        # A yes or no is not an answer, and an empty one is refused.
        assert page.post(f"/permissions/{shown[0]['id']}", json={"allow": True}).status_code == 409
        assert page.post(f"/questions/{shown[0]['id']}", json={"text": "  "}).status_code == 422
        assert page.post(f"/questions/{shown[0]['id']}", json={"text": "Blue"}).status_code == 200
        again = {"task_id": task["task_id"], "question": "Which color?"}
        got = await call("ask_user", **again, question_id=asked["question_id"])
        assert got["answer"] == "Blue" and page.get("/permissions").json() == []
        # Stopping the step takes its open question away.
        await call("ask_user", **again, wait_s=0)
        kit.store.stop(job)
        assert page.get("/permissions").json() == []
        with pytest.raises(RuntimeError, match="not open any more"):
            await call("ask_user", **again)

    drive(kit, scenario)
    assert [e.detail for e in kit.store.events(job) if e.kind == "answered"] == [
        "Which color?\n\nYour answer: Blue"
    ]


def test_claude_is_told_how_to_wait_for_new_tickets(kit):
    async def scenario(client, call):
        assert (await call("next_task", wait_s=0))["watch_command"].endswith("factory wait")

    drive(kit, scenario)
