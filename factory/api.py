import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from factory import docs, service
from factory.config import Settings
from factory.gitops import GitError
from factory.models import Event, Job
from factory.permission import is_job_edit, page_seen
from factory.runner import AppRunner
from factory.store import Conflict, NotFound, Store

HERE = Path(__file__).parent


class DocIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=1, max_length=docs.MAX_TEXT)


class TicketIn(BaseModel):
    repo: str
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(default="", max_length=50_000)
    docs: list[DocIn] = Field(default=[], max_length=10)
    base: str | None = None
    budget_usd: float | None = Field(default=None, gt=0, le=100)


class WordsIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000, pattern=r"\S")


class ApproveIn(BaseModel):
    seen: datetime | None = None


class FeedbackIn(ApproveIn):
    feedback: str = Field(min_length=1, max_length=20_000)


class RetryIn(BaseModel):
    add_budget_usd: float = Field(default=0, ge=0, le=100)


class AnswerIn(BaseModel):
    allow: bool
    all_edits: bool = False


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    repo: str
    base_branch: str
    title: str
    body: str
    status: str
    failed_stage: str | None
    attempt: int
    cost_usd: float
    budget_usd: float
    error: str | None
    spec: dict[str, Any] | None
    base_sha: str | None
    head_sha: str | None
    created_at: datetime
    updated_at: datetime
    activity: str | None
    activity_at: datetime | None


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    kind: str
    ok: bool
    detail: str
    cost_usd: float
    duration_s: float
    created_at: datetime


def create_app(settings: Settings, store: Store, runner: AppRunner | None = None) -> FastAPI:
    if len(settings.api_token) < 32:
        raise SystemExit("Set FACTORY_API_TOKEN to at least 32 characters (openssl rand -hex 32)")
    bearer = HTTPBearer()
    apps = runner or AppRunner(settings, store)

    def auth(creds: Annotated[HTTPAuthorizationCredentials, Depends(bearer)]) -> None:
        if not secrets.compare_digest(creds.credentials.encode(), settings.api_token.encode()):
            raise HTTPException(401, "Wrong token")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        apps.stop()  # never leave a container behind

    app = FastAPI(title="Software Factory", version="0.1.0", lifespan=lifespan)
    guard = [Depends(auth)]

    def error(status: int) -> Any:
        async def handler(_: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status)

        return handler

    app.add_exception_handler(NotFound, error(404))
    app.add_exception_handler(Conflict, error(409))
    app.add_exception_handler(ValueError, error(422))
    app.add_exception_handler(GitError, error(409))

    app.mount("/agents", StaticFiles(directory=HERE / "agents"))  # the portraits, nothing private

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def ui() -> HTMLResponse:
        nonce = secrets.token_urlsafe(16)
        page = (HERE / "ui.html").read_text().replace("__NONCE__", nonce)
        policy = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'"
        )
        headers = {"Content-Security-Policy": policy, "Cache-Control": "no-store"}
        return HTMLResponse(page, headers=headers)

    @app.get("/repos", dependencies=guard)
    def repos() -> list[str]:
        root = settings.repos_root
        return sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        store.recent(limit=1)
        return {"status": "ok"}

    @app.post("/jobs", status_code=201, response_model=JobOut, dependencies=guard)
    def submit(t: TicketIn) -> Job:
        body = docs.join(t.body, [(d.name, d.text) for d in t.docs])
        return service.submit(settings, store, t.repo, t.title, body, t.base, t.budget_usd)

    @app.post("/docs-text", dependencies=guard)
    async def read_doc(request: Request, name: str) -> dict[str, str]:
        """The text of one uploaded file. Nothing is stored; the page sends it with the ticket."""
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > docs.MAX_FILE:
                break  # docs.read refuses it
        text = await run_in_threadpool(docs.read, name, bytes(data))
        return {"name": docs.clean_name(name), "text": text}

    @app.get("/jobs", response_model=list[JobOut], dependencies=guard)
    def jobs() -> list[Job]:
        return store.recent()

    @app.get("/jobs/{job_id}", response_model=JobOut, dependencies=guard)
    def job(job_id: str) -> Job:
        return store.get(job_id)

    @app.get("/jobs/{job_id}/events", response_model=list[EventOut], dependencies=guard)
    def events(job_id: str) -> list[Event]:
        store.get(job_id)
        return store.events(job_id)

    @app.get("/permissions", dependencies=guard)
    def permissions() -> list[dict[str, Any]]:
        """What Claude is waiting to be allowed to do. Asking also shows the page is open."""
        page_seen(settings)
        return [
            {
                "id": p.id,
                "job_id": p.job_id,
                "tool": p.tool,
                "input": p.input,
                "cwd": p.cwd,
                "job_edit": is_job_edit(settings, p.job_id, p.tool, p.input, p.cwd),
            }
            for p in store.open_permissions()
        ]

    @app.post("/permissions/{permission_id}", dependencies=guard)
    def answer(permission_id: str, body: AnswerIn) -> dict[str, bool]:
        store.answer_permission(permission_id, body.allow, body.all_edits)
        return {"allowed": body.allow}

    @app.post("/questions/{question_id}", dependencies=guard)
    def answer_question(question_id: str, body: WordsIn) -> dict[str, bool]:
        store.answer_question(question_id, body.text.strip())
        return {"sent": True}

    @app.get("/live", dependencies=guard)
    def live() -> list[str]:
        """Ids of jobs a worker is on right now."""
        return store.held()

    @app.get("/doing", response_model=dict[str, list[EventOut]], dependencies=guard)
    def doing() -> dict[str, list[Event]]:
        """What Claude did last in each running step."""
        return store.latest(store.held())

    @app.get("/jobs/{job_id}/files", dependencies=guard)
    def files(job_id: str) -> list[dict[str, str | int | bool | None]]:
        return service.live_files(settings, store, job_id)

    @app.get("/jobs/{job_id}/live-diff", response_class=PlainTextResponse, dependencies=guard)
    def live_diff(job_id: str) -> str:
        return service.live_diff(settings, store, job_id)

    @app.get("/jobs/{job_id}/diff", response_class=PlainTextResponse, dependencies=guard)
    def diff(job_id: str) -> str:
        return service.diff(settings, store, job_id)

    @app.post("/jobs/{job_id}/approve", response_model=JobOut, dependencies=guard)
    def approve(job_id: str, body: ApproveIn | None = None) -> Job:
        return store.approve(job_id, body.seen if body else None)

    @app.post("/jobs/{job_id}/changes", response_model=JobOut, dependencies=guard)
    def changes(job_id: str, body: FeedbackIn) -> Job:
        return store.request_changes(job_id, body.feedback, body.seen)

    @app.post("/jobs/{job_id}/cancel", response_model=JobOut, dependencies=guard)
    def cancel(job_id: str) -> Job:
        return store.cancel(job_id)

    @app.get("/jobs/{job_id}/app", dependencies=guard)
    def app_status(job_id: str) -> dict[str, Any]:
        """The running copy of this job's finished app."""
        return apps.status(job_id)

    @app.post("/jobs/{job_id}/app", dependencies=guard)
    def run_app(job_id: str) -> dict[str, Any]:
        apps.start(job_id)
        return apps.status(job_id)

    @app.post("/jobs/{job_id}/app/stop", dependencies=guard)
    def stop_app(job_id: str) -> dict[str, Any]:
        apps.stop(job_id)
        return apps.status(job_id)

    @app.post("/jobs/{job_id}/stop", response_model=JobOut, dependencies=guard)
    def stop(job_id: str) -> Job:
        return store.stop(job_id)

    @app.post("/jobs/{job_id}/retry", response_model=JobOut, dependencies=guard)
    def retry(job_id: str, body: RetryIn) -> Job:
        return store.retry(job_id, body.add_budget_usd)

    return app
