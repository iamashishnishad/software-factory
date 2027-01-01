"""`factory doctor`: finds what is missing in the setup and says how to fix it."""

import http.client
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, make_url
from sqlalchemy.exc import SQLAlchemyError

from factory.config import RepoConfig, Settings
from factory.sandbox import DockerSandbox

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "factory-sandbox:latest"


@dataclass
class Finding:
    level: Literal["ok", "warn", "fail"]
    name: str
    detail: str = ""
    fix: str = ""


def _run(*argv: str) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    except FileNotFoundError:
        return 127, f"{argv[0]} is not installed"
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]} did not answer in 30 seconds"
    return r.returncode, (r.stdout + r.stderr).strip()


def _listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def tools() -> Iterator[Finding]:
    for name, url in (
        ("git", "https://git-scm.com/downloads"),
        ("uv", "https://docs.astral.sh/uv/"),
    ):
        if shutil.which(name):
            yield Finding("ok", name)
        else:
            yield Finding("fail", name, "not installed", f"Install it: {url}")
    if shutil.which("claude"):
        yield Finding("ok", "Claude Code")
    else:
        yield Finding(
            "warn", "Claude Code", "the `claude` command was not found",
            "Install it: https://code.claude.com/docs (not needed if you use the VS Code "
            "extension or an API key)",
        )  # fmt: skip


def docker() -> Finding:
    if not shutil.which("docker"):
        fix = "Install it: https://docs.docker.com/get-docker/"
        return Finding("fail", "Docker", "not installed", fix)
    code, out = _run("docker", "info", "--format", "{{.ServerVersion}}")
    if code == 0:
        return Finding("ok", "Docker")
    if "permission denied" in out.lower():
        fix = "Run: sudo usermod -aG docker $USER   then log out and in again"
        return Finding("fail", "Docker", "your user may not use Docker", fix)
    fix = "Start Docker Desktop (on Linux: sudo systemctl start docker), then try again"
    return Finding("fail", "Docker", "installed, but not running", fix)


def database(url: str) -> Finding:
    name = "Database"
    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    latest = ScriptDirectory.from_config(config).get_current_head()
    parsed = make_url(url)
    # Without a limit, a program that is not Postgres could keep us waiting forever.
    limit = {"connect_timeout": 5} if parsed.get_backend_name() == "postgresql" else {}
    engine = create_engine(url, connect_args=limit)
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
    except SQLAlchemyError:
        host, port = parsed.host or "127.0.0.1", parsed.port or 5432
        if _listening(host, port):
            return Finding(
                "fail", name, f"port {port} answers, but the factory cannot log in there",
                f"Another program may use it. See which: lsof -nP -iTCP:{port} -sTCP:LISTEN   "
                "Stop it, then run: make setup",
            )  # fmt: skip
        return Finding(
            "fail", name, f"nothing answers on {host}:{port}", "Run: docker compose up -d --wait"
        )
    finally:
        engine.dispose()
    if current != latest:
        return Finding("fail", name, "the tables are missing or out of date", "Run: make migrate")
    return Finding("ok", name)


def work_folder(root: Path, docker_ok: bool) -> Iterator[Finding]:
    name = "Work folder"
    try:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="doctor-", dir=root) as tmp:
            probe = Path(tmp)
            (probe / "in").write_text("ok")
            yield Finding("ok", name, str(root))
            if not docker_ok:
                return
            if _run("docker", "image", "inspect", IMAGE)[0]:
                yield Finding("fail", "Sandbox image", "not built", "Run: make sandbox")
                return
            yield Finding("ok", "Sandbox image")
            # The same call and limits that real checks use.
            result = DockerSandbox().run(
                probe.name, IMAGE, ["sh", "-c", "cat in && cp in out"], probe, timeout_s=60
            )
            if result.code == 0 and (probe / "out").exists():
                yield Finding("ok", "Docker can use the work folder")
                return
            lines = result.stderr.strip().splitlines()
            fix = "Set FACTORY_WORK_ROOT in .env to a folder Docker can read and write"
            if sys.platform == "darwin":
                fix = f"Put this in .env: FACTORY_WORK_ROOT={Path.home()}/.software-factory/work"
            yield Finding(
                "fail", "Docker can use the work folder",
                lines[0] if lines else "the test container failed", fix,
            )  # fmt: skip
    except OSError as e:
        fix = "Fix the folder's permissions, or set FACTORY_WORK_ROOT in .env"
        yield Finding("fail", name, str(e), fix)


def repos(root: Path) -> Iterator[Finding]:
    found = sorted(p for p in root.iterdir() if (p / ".git").exists()) if root.is_dir() else []
    if not found:
        yield Finding("warn", "Repos", f"none in {root}", "Run: make demo   or add your own clone")
    for path in found:
        code, text = _run("git", "-C", str(path), "show", "HEAD:factory.toml")
        name = f"Repo {path.name}"
        if code:
            fix = "Copy examples/demo-api/factory.toml into it, edit it and commit it"
            yield Finding("warn", name, "no factory.toml on the current branch", fix)
            continue
        try:
            RepoConfig.parse(text)
        except ValueError as e:
            yield Finding("warn", name, f"factory.toml is not valid: {e}", "Correct and commit it")
        else:
            yield Finding("ok", name)


def web_port(port: int) -> Finding:
    name = f"Web page port {port}"
    if not _listening("127.0.0.1", port):
        return Finding("ok", name, "free")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/")
        if b"<title>Software Factory" in connection.getresponse().read(100_000):
            return Finding("ok", name, "the web page is already running")
    except (OSError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    fix = f"Use another port: uv run factory ui --port {port + 1}"
    return Finding("warn", name, "used by another program", fix)


def diagnose(settings: Settings, port: int = 8000) -> Iterator[Finding]:
    yield from tools()
    engine = docker()
    yield engine
    yield database(settings.database_url)
    yield from work_folder(settings.work_root, engine.level == "ok")
    yield from repos(settings.repos_root)
    yield web_port(port)
