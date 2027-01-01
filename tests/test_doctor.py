import http.server
import re
import socket
import subprocess
import threading
from contextlib import contextmanager

from conftest import sh
from sqlalchemy import create_engine
from typer.testing import CliRunner

from factory import doctor
from factory.cli import app
from factory.doctor import ROOT, Finding


def test_docker_problems_are_told_apart(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    assert doctor.docker().detail == "not installed"
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/bin/{name}")
    for code, out, level, word in (
        (0, "29.0", "ok", ""),
        (1, "permission denied while trying to connect", "fail", "usermod"),
        (1, "cannot connect to the Docker daemon", "fail", "Start Docker"),
    ):
        monkeypatch.setattr(doctor, "_run", lambda *a, r=(code, out): r)
        found = doctor.docker()
        assert found.level == level and word in found.fix


def test_database_without_tables_then_up_to_date(tmp_path):
    url = f"sqlite:///{tmp_path}/db"
    assert doctor.database(url).fix == "Run: make migrate"
    newest = sorted((ROOT / "migrations/versions").glob("0*.py"))[-1].read_text()
    revision = re.search(r"^revision.*?=\s*[\"'](.+?)[\"']", newest, re.M)[1]
    with create_engine(url).begin() as c:
        c.exec_driver_sql("create table alembic_version (version_num text)")
        c.exec_driver_sql(f"insert into alembic_version values ('{revision}')")
    assert doctor.database(url).level == "ok"


def test_database_down_or_port_taken():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"postgresql+psycopg://u:secret@127.0.0.1:{port}/d"
    assert "nothing answers" in doctor.database(url).detail
    with page("<title>Other</title>") as taken:
        found = doctor.database(f"postgresql+psycopg://u:secret@127.0.0.1:{taken}/d")
    assert f"port {taken} answers" in found.detail and "secret" not in str(found)


@contextmanager
def page(html):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(html.encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()


def test_web_port_knows_our_own_page():
    with page((ROOT / "factory/ui.html").read_text()) as port:
        assert doctor.web_port(port).level == "ok"
    with page("<title>Other</title>") as port:
        found = doctor.web_port(port)
        assert found.level == "warn" and f"--port {port + 1}" in found.fix


def test_repos(tmp_path):
    assert [f.fix for f in doctor.repos(tmp_path / "none")][0].startswith("Run: make demo")
    repo = tmp_path / "app"
    repo.mkdir()
    sh(repo, "init", "-q")
    assert "no factory.toml" in next(doctor.repos(tmp_path)).detail
    for text, level in (("nonsense", "warn"), ('[[checks]]\nname="t"\ncommand="true"\n', "ok")):
        (repo / "factory.toml").write_text(text)
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", "x")
        assert next(doctor.repos(tmp_path)).level == level


def test_work_folder_that_cannot_be_made(tmp_path):
    (tmp_path / "file").write_text("")
    assert [f.level for f in doctor.work_folder(tmp_path / "file/work", False)] == ["fail"]


def test_command_fails_only_when_something_must_be_fixed(monkeypatch):
    for level, code in (("warn", 0), ("fail", 1)):
        found = [Finding(level, "Thing", "broken", "Do this")]
        monkeypatch.setattr(doctor, "diagnose", lambda *a, f=found: f)
        result = CliRunner().invoke(app, ["doctor"])
        assert result.exit_code == code and "Do this" in result.output


def test_install_script_is_valid_and_names_missing_programs(tmp_path):
    script = ROOT / "install.sh"
    subprocess.run(["bash", "-n", script], check=True)
    r = subprocess.run(
        ["/bin/bash", script], env={"PATH": str(tmp_path)}, capture_output=True, text=True
    )
    assert r.returncode == 1
    for name in ("git", "make", "uv", "docker"):
        assert f"missing: {name}" in r.stderr
