"""Claude Code's PreToolUse hook: notes what Claude reads and searches in a job's folder, so the
page can show it exploring. It only writes a note. It never answers, blocks or changes a tool."""

from pathlib import Path
from typing import Any

from factory.config import Settings
from factory.store import Store


def _short(text: object, limit: int = 80) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def describe(root: Path, request: dict[str, Any]) -> tuple[str, str] | None:
    """(job id, sentence) for a look inside ROOT/JOB/tree, or None for anything else."""
    tool, data = request.get("tool_name"), request.get("tool_input")
    if not isinstance(tool, str) or not isinstance(data, dict):
        return None
    cwd = Path(str(request.get("cwd") or "/"))
    target = cwd / str(data.get("file_path" if tool == "Read" else "path") or "")
    if tool == "Bash" and not target.resolve().is_relative_to(root):
        words = str(data.get("command") or "").replace("'", " ").replace('"', " ").split()
        target = next((Path(w) for w in words if Path(w).is_relative_to(root)), target)
    target = target.resolve()
    parts = target.relative_to(root).parts if target.is_relative_to(root) else ()
    if len(parts) < 2 or parts[1] != "tree":
        return None
    name = "/".join(parts[2:])
    where = f" in {name}" if name else ""
    if tool == "Read" and name:
        return parts[0], f"Reading {name}"
    if tool == "Grep":
        return parts[0], f"Searching for “{_short(data.get('pattern'), 60)}”{where}"
    if tool == "Glob":
        return parts[0], f"Looking for {_short(data.get('pattern'), 60)} files{where}"
    if tool == "Bash" and data.get("description"):  # never the command: it could hold a secret
        return parts[0], _short(data["description"], 120)
    return None


def note(settings: Settings, store: Store, request: dict[str, Any]) -> None:
    found = describe(settings.work_root.resolve(), request)
    if found is None or found[0] not in store.held():
        return
    job_id, text = found
    last = store.latest([job_id], 1).get(job_id)
    if not last or last[-1].detail != text:  # a long file is read in several parts
        store.log(job_id, "look", text)
