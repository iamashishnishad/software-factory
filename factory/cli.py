import json
import logging
import time
from collections.abc import Callable
from typing import Annotated

import typer

from factory import service
from factory.config import get_settings
from factory.gitops import GitError
from factory.models import GATES, Job
from factory.store import Conflict, NotFound, Store

app = typer.Typer(no_args_is_help=True, help="Ticket -> spec -> code -> checks -> review -> merge")
JobId = Annotated[str, typer.Argument(help="Job id from `factory list`")]

NEXT = {
    "spec_review": "read the spec, then: factory approve {id}   (or: factory changes {id} '...')",
    "merge_review": "factory diff {id}, then: factory approve {id}   (or: factory changes {id})",
    "failed": "fix the cause, then: factory retry {id}",
}


def store() -> Store:
    return Store.connect(get_settings().database_url)


def attempt[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except (NotFound, Conflict, ValueError, GitError) as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(1) from e


def line(job: Job) -> None:
    typer.echo(f"{job.id}  {job.status:<13} ${job.cost_usd:<6.2f} {job.repo}: {job.title}")


@app.command()
def submit(
    repo: str,
    title: str,
    body: Annotated[str, typer.Option("--body", "-b", help="Details of the ticket")] = "",
    base: Annotated[str | None, typer.Option(help="Branch to start from")] = None,
    budget: Annotated[float | None, typer.Option(min=0.05, help="Most to spend, in USD")] = None,
) -> None:
    """Send in a ticket."""
    line(attempt(lambda: service.submit(get_settings(), store(), repo, title, body, base, budget)))


@app.command("list")
def list_jobs() -> None:
    """Show recent jobs."""
    for job in store().recent():
        line(job)


@app.command()
def show(job_id: JobId, full: Annotated[bool, typer.Option(help="Show full logs")] = False) -> None:
    """Show a job's spec, history and next step."""
    db = store()
    job = attempt(lambda: db.get(job_id))
    line(job)
    if job.spec:
        typer.echo(json.dumps(job.spec, indent=2, ensure_ascii=False))
    for e in db.events(job_id):
        if e.kind == "file" and not full:
            continue
        typer.secho(
            f"{e.created_at:%d %b %H:%M}  {'ok  ' if e.ok else 'FAIL'} {e.kind:<18}"
            f" {e.duration_s:>6.1f}s ${e.cost_usd:.2f}",
            fg=None if e.ok else "red",
        )
        if e.detail and full:
            typer.echo(e.detail)
    if job.error:
        typer.secho(job.error, fg="red")
    if job.status in NEXT:
        typer.secho("Next: " + NEXT[job.status].format(id=job.id), fg="green")


@app.command()
def diff(job_id: JobId) -> None:
    """Show the finished code change."""
    typer.echo(attempt(lambda: service.diff(get_settings(), store(), job_id)))


@app.command()
def approve(job_id: JobId) -> None:
    """Approve the spec (starts the build) or the code (merges it)."""
    line(attempt(lambda: store().approve(job_id)))


@app.command()
def wait(
    job_id: Annotated[str | None, typer.Argument(help="Leave out to wait for any work")] = None,
    hours: Annotated[float, typer.Option(min=0, help="Give up after this")] = 12,
) -> None:
    """Wait until the user has decided on a job, or until there is any work for Claude.
    It never decides anything itself."""
    db = store()
    if job_id is None:
        from factory.handoff import open_tasks

        end = time.monotonic() + hours * 3600
        while not (tasks := attempt(lambda: open_tasks(get_settings(), db))):
            if time.monotonic() >= end:
                typer.echo("No new work. Stopped waiting.")
                return
            time.sleep(1)
        typer.echo(f"Work is ready on {tasks[0]['job_id']}. Call next_task to do it.")
        return
    first = attempt(lambda: db.get(job_id))
    job, end = first, time.monotonic() + hours * 3600
    # The time is compared too: a blocked merge comes straight back to the same gate.
    while job.status in GATES and job.updated_at == first.updated_at:
        if time.monotonic() >= end:
            typer.echo(f"No decision on {job_id} yet. Stopped waiting.")
            return
        time.sleep(1)
        job = attempt(lambda: db.get(job_id))
    typer.echo(f"The user decided: {job_id} is now {job.status!r}. Call next_task to continue.")


@app.command()
def changes(job_id: JobId, feedback: str) -> None:
    """Send the spec or the code back with feedback."""
    line(attempt(lambda: store().request_changes(job_id, feedback)))


@app.command()
def stop(job_id: JobId) -> None:
    """Stop the running step. `factory retry` starts it again."""
    line(attempt(lambda: store().stop(job_id)))


@app.command()
def cancel(job_id: JobId) -> None:
    """End a job for good."""
    line(attempt(lambda: store().cancel(job_id)))


@app.command()
def retry(
    job_id: JobId, add_budget: Annotated[float, typer.Option(min=0, help="Extra USD")] = 0
) -> None:
    """Run the failed stage again."""
    line(attempt(lambda: store().retry(job_id, add_budget)))


@app.command()
def worker() -> None:
    """Run the worker. Start more than one to work on jobs in parallel."""
    from factory.worker import main

    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
    main(get_settings(), store())


@app.command()
def api(port: int = 8000) -> None:
    """Run the HTTP API on this computer only."""
    import uvicorn

    from factory.api import create_app

    uvicorn.run(create_app(get_settings(), store()), host="127.0.0.1", port=port)


@app.command()
def mcp() -> None:
    """Run the MCP server for Claude Code. It does the AI steps, so no API key is needed."""
    from factory.mcp_server import main

    main(get_settings(), store())


@app.command()
def ui(port: int = 8000, browser: bool = True) -> None:
    """Open the web page: follow jobs, read specs and code, approve. Merges run here too."""
    import secrets
    import threading
    import webbrowser

    import uvicorn

    from factory.api import create_app
    from factory.handoff import HandoffAgent
    from factory.models import Status
    from factory.pipeline import Pipeline
    from factory.sandbox import DockerSandbox
    from factory.watch import Watcher
    from factory.worker import Worker

    # A new token every time: only the page opened from this link can approve anything.
    settings = get_settings().model_copy(update={"api_token": secrets.token_urlsafe(32)})
    db = store()
    stopping = threading.Event()
    pipeline = Pipeline(settings, db, DockerSandbox(), HandoffAgent(settings, db, stopping))
    merger = Worker(settings, db, pipeline, stages=(Status.MERGE,))  # merging needs no AI
    merger.stopping = stopping
    watcher = Watcher(settings, db)
    watcher.stopping = stopping
    threading.Thread(target=watcher.loop, daemon=True).start()
    thread = threading.Thread(target=merger.loop, daemon=True)
    url = f"http://127.0.0.1:{port}/#token={settings.api_token}"
    typer.echo(f"Open {url}\nPress Ctrl+C to stop.")
    if browser:
        threading.Timer(1.5, webbrowser.open, [url]).start()
    thread.start()
    try:
        uvicorn.run(create_app(settings, db), host="127.0.0.1", port=port, log_level="warning")
    finally:
        stopping.set()
        thread.join(30)


@app.command()
def doctor(port: Annotated[int, typer.Option(help="Port for the web page")] = 8000) -> None:
    """Check the setup and say how to fix what is wrong."""
    from factory.doctor import diagnose

    marks = {"ok": ("ok  ", "green"), "warn": ("note", "yellow"), "fail": ("FAIL", "red")}
    failed = 0
    for f in diagnose(get_settings(), port):
        mark, color = marks[f.level]
        typer.secho(mark, fg=color, nl=False)
        typer.echo(f"  {f.name}" + (f": {f.detail}" if f.detail else ""))
        if f.fix:
            typer.echo(f"      {f.fix}")
        failed += f.level == "fail"
    if failed:
        typer.secho(f"\n{failed} to fix. Then run: make doctor", fg="red")
        raise typer.Exit(1)
    typer.secho("\nReady. Open the web page with: make ui", fg="green")


@app.command(hidden=True)
def permission_hook() -> None:
    """Called by Claude Code (see .claude/settings.json) when it needs a permission."""
    import sys

    from factory.permission import ask

    try:
        answer = ask(get_settings(), store(), json.load(sys.stdin))
    except Exception as e:  # stay out of the way: Claude Code then asks in its own window
        typer.echo(f"software-factory permission hook: {e!r}", err=True)
        return
    if answer:
        typer.echo(json.dumps(answer))


@app.command(hidden=True)
def look_hook() -> None:
    """Called by Claude Code (see .claude/settings.json) when it reads or searches."""
    import sys

    from factory.looking import note

    try:
        note(get_settings(), store(), json.load(sys.stdin))
    except Exception as e:  # a missing note must never get in Claude's way
        typer.echo(f"software-factory look hook: {e!r}", err=True)
