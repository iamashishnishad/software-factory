import json
import re

from conftest import SPEC
from fastapi.testclient import TestClient

from factory import service
from factory.api import create_app
from factory.models import Status
from factory.watch import Watcher
from factory.worker import Worker


def client(kit):
    c = TestClient(create_app(kit.settings, kit.store))
    c.headers["Authorization"] = f"Bearer {kit.settings.api_token}"
    return c


def test_page_is_public_but_holds_no_data(kit):
    service.submit(kit.settings, kit.store, "demo", "Secret plan")
    page = TestClient(create_app(kit.settings, kit.store)).get("/")
    assert page.status_code == 200
    assert "Secret plan" not in page.text and kit.settings.api_token not in page.text
    assert "__NONCE__" not in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    # The tab icon is part of the page, and the page's own rule lets the browser show it.
    assert '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,' in page.text
    assert "img-src 'self' data:;" in page.headers["content-security-policy"]
    assert TestClient(create_app(kit.settings, kit.store)).get("/repos").status_code in (401, 403)
    assert client(kit).get("/repos").json() == ["demo"]


def test_every_agent_has_a_portrait(kit):
    web = TestClient(create_app(kit.settings, kit.store))
    names = re.search(r"const TEAM = (\[.*?\])", web.get("/").text)
    assert names
    for name in json.loads(names[1]):
        picture = web.get(f"/agents/{name.lower()}.webp")
        assert picture.headers["content-type"] == "image/webp"
        assert picture.content[8:12] == b"WEBP" and len(picture.content) < 120_000
    assert web.get("/agents/../api.py").status_code == 404


def test_cannot_approve_something_newer_than_what_was_read(kit):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    kit.worker.tick()
    c = client(kit)
    seen = c.get(f"/jobs/{job}").json()["updated_at"]
    c.post(f"/jobs/{job}/changes", json={"feedback": "more", "seen": seen})
    kit.worker.tick()  # a new spec, same status
    assert c.get(f"/jobs/{job}").json()["spec"] == SPEC
    assert c.post(f"/jobs/{job}/approve", json={"seen": seen}).status_code == 409
    seen = c.get(f"/jobs/{job}").json()["updated_at"]
    assert c.post(f"/jobs/{job}/approve", json={"seen": seen}).json()["status"] == "build"


def test_merge_only_worker_leaves_ai_steps_alone(kit):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    merger = Worker(kit.settings, kit.store, kit.worker.pipeline, stages=(Status.MERGE,))
    assert not merger.tick()
    kit.worker.tick()
    kit.store.approve(job)
    assert not merger.tick()
    kit.worker.tick()
    kit.store.approve(job)
    assert merger.tick()
    assert kit.store.get(job).status == "done"


def test_live_view_shows_the_running_step_and_files(kit):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    c = client(kit)
    seen = {}

    def look(tree):
        (tree / "hello.txt").write_text("hi\n")
        (tree / "factory.toml").open("a").write("# x\n")
        seen["job"] = c.get(f"/jobs/{job}").json()["activity"]
        seen["live"] = c.get("/live").json()
        seen["files"] = c.get(f"/jobs/{job}/files").json()
        (tree / "factory.toml").write_text(original)

    original = (kit.repo / "factory.toml").read_text()
    kit.agent.builds = [look]
    assert c.get("/live").json() == []
    kit.worker.tick()
    assert c.get(f"/jobs/{job}/files").json() == []
    kit.store.approve(job)
    kit.worker.tick()
    assert seen["job"] == "Claude: writing the code"
    assert seen["live"] == [job]
    assert seen["files"] == [
        {"path": "factory.toml", "added": 1, "removed": 0, "new": False},
        {"path": "hello.txt", "added": 1, "removed": 0, "new": True},
    ]
    after = c.get(f"/jobs/{job}").json()
    assert (after["status"], after["activity"]) == ("merge_review", None)
    verdict = [e for e in c.get(f"/jobs/{job}/events").json() if e["kind"] == "verdict"]
    assert verdict[0]["ok"] and "hello.txt:1" in verdict[0]["detail"]


def test_watcher_notes_each_file_once(kit, tmp_path):
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    c = client(kit)
    secret = tmp_path / "secret.txt"
    secret.write_text("do not show")
    seen = {}

    def notes():
        return [e.detail for e in kit.store.events(job) if e.kind == "file"]

    def work(tree):
        watcher = Watcher(kit.settings, kit.store)
        watcher.tick()
        assert notes() == []
        (tree / "hello.txt").write_text("hi\n")
        (tree / "link").symlink_to(secret)
        watcher.tick()
        watcher.tick()
        Watcher(kit.settings, kit.store).tick()  # the page was restarted
        seen["first"] = notes()
        seen["diff"] = c.get(f"/jobs/{job}/live-diff").text
        (tree / "link").unlink()
        (tree / "hello.txt").write_text("hi\nthere\n")
        watcher.tick()
        seen["later"] = notes()[2:]

    kit.agent.builds = [work]
    kit.worker.tick()
    kit.store.approve(job)
    kit.worker.tick()
    assert kit.store.get(job).status == "merge_review"
    assert seen["first"] == ["Created hello.txt  +1 -0", "Created link"]
    assert "+hi" in seen["diff"] and "do not show" not in seen["diff"]
    assert seen["later"] == ["Edited hello.txt  +2 -0", "Undid changes to link"]
    assert c.get(f"/jobs/{job}/live-diff").text == ""
