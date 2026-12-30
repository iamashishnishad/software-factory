"""Claude Code's PermissionRequest hook: shows the question on the web page and waits.

It only ever passes on a click made on the page. In every other case (page closed, not a factory
session, any error) it stays silent, and Claude Code asks in its own window as usual."""

import json
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory.config import Settings
from factory.models import Job, Status
from factory.store import Store

PAGE_SEEN = ".page-seen"
PAGE_TIMEOUT_S = 90  # browsers slow hidden tabs down to one update a minute
MAX_INPUT = 200_000
EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"}
OWN_DIALOG = {"AskUserQuestion", "ExitPlanMode"}  # these need Claude Code's own window
Processes = dict[int, tuple[int, str]]  # pid -> parent, program name


def processes() -> Processes:
    out = subprocess.run(
        ["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True, check=True
    ).stdout
    found: Processes = {}
    for line in out.splitlines():
        pid, parent, name = line.split(None, 2)
        found[int(pid)] = (int(parent), Path(name).name)
    return found


def ancestors(pid: int, procs: Processes) -> list[int]:
    out: list[int] = []
    while pid in procs and procs[pid][0] > 1 and procs[pid][0] not in out:
        pid = procs[pid][0]
        out.append(pid)
    return out


def job_of_session(store: Store, pid: int, procs: Processes) -> Job | None:
    """The job held by the MCP server of the same Claude session that started this hook."""
    mine = ancestors(pid, procs)
    for job_id in store.held():
        job = store.get(job_id)
        if job.status not in (Status.SPEC, Status.BUILD) or not job.worker_id:
            continue
        server = int(job.worker_id.rsplit("-", 2)[1])
        session = next((p for p in ancestors(server, procs) if procs[p][1] != "uv"), None)
        if session is not None and session in mine:
            return job
    return None


def page_open(settings: Settings) -> bool:
    try:
        seen = (settings.work_root / PAGE_SEEN).stat().st_mtime
    except OSError:
        return False
    return time.time() - seen < PAGE_TIMEOUT_S


def page_seen(settings: Settings) -> None:
    settings.work_root.mkdir(parents=True, exist_ok=True)
    (settings.work_root / PAGE_SEEN).touch()


def is_job_edit(settings: Settings, job_id: str, tool: str, data: dict[str, Any], cwd: str) -> bool:
    """True for a change to a file inside the job's own copy of the code."""
    path = data.get(EDIT_TOOLS.get(tool, ""))
    if not isinstance(path, str):
        return False
    tree = (settings.work_root / job_id / "tree").resolve()
    real = (Path(cwd) / path).resolve()
    inside = real.is_relative_to(tree) and real != tree
    return inside and ".git" not in [p.lower() for p in real.relative_to(tree).parts]


def ask(
    settings: Settings, store: Store, request: dict[str, Any], *,
    procs: Callable[[], Processes] = processes, wait_s: float = 3500, poll_s: float = 0.5,
) -> dict[str, Any] | None:  # fmt: skip
    """The hook's answer, or None to let Claude Code ask by itself."""
    tool, data = request.get("tool_name"), request.get("tool_input")
    cwd = str(request.get("cwd") or "")
    if not isinstance(tool, str) or not isinstance(data, dict) or tool in OWN_DIALOG:
        return None
    text = json.dumps(data)
    if len(text) > MAX_INPUT or "factory approve" in " ".join(text.split()):
        return None
    job = job_of_session(store, os.getpid(), procs())
    if job is None:
        return None
    if is_job_edit(settings, job.id, tool, data, cwd) and store.edits_allowed(job.id):
        return _answer(True)
    if not page_open(settings):
        return None
    asked = store.ask_permission(job.id, tool, data, cwd)
    end = time.monotonic() + wait_s
    while time.monotonic() < end and page_open(settings):
        status = store.permission_status(asked)
        if status != "pending":
            return _answer(status == "allowed")
        time.sleep(poll_s)
    return None


def _answer(allow: bool) -> dict[str, Any]:
    decision: dict[str, Any] = {"behavior": "allow" if allow else "deny"}
    if not allow:
        decision["message"] = "The user said no on the Software Factory page."
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}
