"""An `Agent` that hands each AI step to a connected Claude Code session instead of calling
the API. Tasks and answers are files beside the job's workspace, so any session can see them."""

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from factory.agent import AgentRun, Review, Spec
from factory.config import Settings
from factory.store import QUESTION, Conflict, LeaseLost, Store

CLOSED = (
    "That task is not open any more; the user may have stopped it. Stop working on it, "
    "tell any subagents to stop, and call next_task"
)
SCHEMAS: dict[str, type[BaseModel]] = {"spec": Spec, "review": Review}

PREAMBLE = """You are doing one step of a software factory job on the user's own computer.
- Wherever the task says /work, it means: {tree}
- You are NOT in a container, whatever the task says. Touch nothing outside that folder.
- {access}
- The factory runs the checks itself, in a sandbox, after you submit. If the tools for them are
  not installed here, skip running them; do not install anything.
- Someone is watching live. Before each part of the work, call report_progress with this task_id
  and one short, plain sentence on what you are about to do and why. When reading the code tells
  you something that shapes your work, report that too. Do not include secrets.
  With several agents, only you, the lead, report and submit.
- Never ask the user anything in the chat or with AskUserQuestion: they look only at the web page.
  {questions}
- When done, call submit_result with task_id "{task_id}".{answer}

"""


ASK = "If you truly cannot go on without an answer, call ask_user. Otherwise decide yourself."
QUESTIONS = {
    "spec": "Put questions in open_questions, each with what you assumed. They can answer there.",
    "build": ASK,
    "review": ASK,
}


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(text)
    tmp.replace(path)  # readers never see half a file


def _read(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


class HandoffAgent:
    def __init__(
        self, settings: Settings, store: Store, stopping: threading.Event, poll_s: float = 0.5
    ) -> None:
        self.settings, self.store, self.stopping, self.poll_s = settings, store, stopping, poll_s

    def run(
        self, job_id: str, image: str, workspace: Path, prompt: str, *,
        budget_usd: float, writable: bool, schema: type[BaseModel] | None = None,
    ) -> AgentRun:  # fmt: skip
        start = time.monotonic()
        owner = self.store.get(job_id).worker_id or ""
        folder = workspace.parent  # outside the tree, so it is never part of the change
        task_id = f"{job_id}-{uuid.uuid4().hex[:8]}"
        kind = schema.__name__.lower() if schema else "build"
        answer = ""
        if schema:
            answer = "\n- `data` must match this JSON schema:\n" + json.dumps(
                schema.model_json_schema()
            )
        intro = PREAMBLE.format(
            tree=workspace,
            task_id=task_id,
            answer=answer,
            questions=QUESTIONS[kind],
            access="Edit files only there."
            if writable
            else "This step is read-only: edit nothing.",
        )
        task, instructions = folder / "task.json", folder / "task.md"
        result = folder / f"result-{task_id}.json"
        _write(instructions, intro + prompt)
        _write(
            task,
            json.dumps(
                {
                    "task_id": task_id,
                    "job_id": job_id,
                    "kind": kind,
                    "workspace": str(workspace),
                    "instructions_file": str(instructions),
                }
            ),
        )
        try:
            while True:
                reply = _read(result)
                if reply is not None:
                    took = time.monotonic() - start
                    return AgentRun(True, str(reply["summary"]), reply["data"], 0, took)
                if self.stopping.is_set():
                    self.store.release(job_id, owner)
                    raise LeaseLost(job_id)
                if (_read(task) or {}).get("task_id") != task_id:
                    raise LeaseLost(job_id)  # another worker took the job over
                job = self.store.get(job_id)
                if (job.worker_id or "") != owner:
                    raise LeaseLost(job_id)  # the user stopped it
                if job.cancel_requested:
                    return AgentRun(False, "Cancelled", None, 0, time.monotonic() - start)
                self.stopping.wait(self.poll_s)
        finally:
            # The answer file stays until the job folder goes: it marks this task as finished.
            if (_read(task) or {}).get("task_id") == task_id:
                task.unlink(missing_ok=True)


def open_tasks(settings: Settings, store: Store) -> list[dict[str, Any]]:
    """Tasks a live worker is waiting on. Files left by a crashed worker are skipped."""
    held = store.held()
    found = []
    for job_id in held:
        folder = settings.work_root.resolve() / job_id
        task = _read(folder / "task.json")
        if task and not (folder / f"result-{task['task_id']}.json").exists():
            found.append(task)
    return found


def report_progress(settings: Settings, store: Store, task_id: str, message: str) -> None:
    task = next((t for t in open_tasks(settings, store) if t["task_id"] == task_id), None)
    if task is None:
        raise Conflict(CLOSED)
    store.log(str(task["job_id"]), "note", message[:500])


def ask_user(
    settings: Settings, store: Store, task_id: str, question: str, options: list[str]
) -> str:
    task = next((t for t in open_tasks(settings, store) if t["task_id"] == task_id), None)
    if task is None:
        raise Conflict(CLOSED)
    data = {"question": question.strip()[:2000], "options": [o[:200] for o in options[:4]]}
    return store.ask_permission(str(task["job_id"]), QUESTION, data, str(task["workspace"]))


def answer_to(settings: Settings, store: Store, task_id: str, question_id: str) -> str | None:
    task = next((t for t in open_tasks(settings, store) if t["task_id"] == task_id), None)
    if task is None:
        raise Conflict(CLOSED)
    return store.question_answer(question_id, str(task["job_id"]))


def submit_result(
    settings: Settings, store: Store, task_id: str, summary: str, data: dict[str, Any] | None
) -> None:
    task = next((t for t in open_tasks(settings, store) if t["task_id"] == task_id), None)
    if task is None:
        raise Conflict(CLOSED)
    schema = SCHEMAS.get(task["kind"])
    if schema:  # checked here so a bad answer can be fixed instead of failing the job
        data = schema.model_validate(data).model_dump()
    folder = settings.work_root.resolve() / str(task["job_id"])
    _write(folder / f"result-{task_id}.json", json.dumps({"summary": summary, "data": data}))
