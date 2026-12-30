import json
import os
import threading
import time
from datetime import timedelta

import pytest
from conftest import GOOD, SPEC, sh
from fastapi.testclient import TestClient

from factory import service
from factory.agent import ClaudeCode, Review, Spec
from factory.api import create_app
from factory.config import Settings
from factory.models import now
from factory.sandbox import DockerSandbox, Result
from factory.store import Conflict


def submit(kit, **kw):
    return service.submit(kit.settings, kit.store, "demo", "Say hi", **kw).id


def to_merge_review(kit):
    job = submit(kit)
    kit.worker.tick()
    kit.store.approve(job)
    kit.worker.tick()
    return job


def write(name, text):
    return lambda tree: (tree / name).write_text(text)


def test_full_line_from_ticket_to_merge(kit):
    job = submit(kit)
    assert kit.worker.tick()
    assert kit.store.get(job).status == "spec_review"
    assert not kit.worker.tick()  # waits for a human

    kit.store.approve(job)
    kit.worker.tick()
    assert kit.store.get(job).status == "merge_review"
    assert not (kit.repo / "hello.txt").exists()  # nothing lands before approval
    assert "+hi" in service.diff(kit.settings, kit.store, job)

    kit.store.approve(job)
    kit.worker.tick()
    done = kit.store.get(job)
    assert done.status == "done"
    assert (kit.repo / "hello.txt").read_text() == "hi\n"
    assert sh(kit.repo, "rev-parse", "main") == done.head_sha
    assert done.cost_usd == pytest.approx(0.30)
    kit.worker.clean()
    assert not (kit.settings.work_root / job).exists()


def test_failed_check_goes_back_to_the_builder(kit):
    kit.agent.builds = [write("hello.txt", "no"), write("hello.txt", "hi")]
    job = kit.store.get(to_merge_review(kit))
    assert (job.status, job.attempt) == ("merge_review", 2)
    assert "Check 'hi' failed" in kit.agent.calls[2][1]


def test_review_problem_goes_back_to_the_builder(kit):
    issue = {"severity": "blocking", "location": "hello.txt:1", "problem": "typo"}
    kit.agent.reviews = [{**GOOD, "issues": [issue]}, GOOD]
    kit.agent.builds = [write("hello.txt", "hi 1"), write("hello.txt", "hi 2")]
    assert kit.store.get(to_merge_review(kit)).attempt == 2
    assert "hello.txt:1: typo" in kit.agent.calls[3][1]


def test_stops_after_max_attempts_then_retry_works(kit):
    kit.agent.builds = [write("hello.txt", "no")]
    job = to_merge_review(kit)
    got = kit.store.get(job)
    assert (got.status, got.failed_stage, got.attempt) == ("failed", "build", 3)
    kit.agent.builds = [write("hello.txt", "hi")]
    kit.store.retry(job)
    kit.worker.tick()
    assert kit.store.get(job).status == "merge_review"


def test_budget_is_enforced(kit):
    kit.agent.cost = 0.5
    job = submit(kit, budget_usd=0.5)
    kit.worker.tick()
    kit.store.approve(job)
    kit.worker.tick()
    assert "Budget used up" in kit.store.get(job).error


def test_agent_cannot_change_the_checks(kit):
    def cheat(tree):
        (tree / "hello.txt").write_text("hi")
        (tree / "factory.toml").write_text('[[checks]]\nname="x"\ncommand="true"\n')

    kit.agent.builds = [cheat]
    assert "protected" in kit.store.get(to_merge_review(kit)).error


def test_ignored_files_cannot_make_checks_pass(kit):
    toml = '[[checks]]\nname = "x"\ncommand = "test ! -e ignored.txt"\n'
    (kit.repo / "factory.toml").write_text(toml)
    sh(kit.repo, "commit", "-qam", "toml")

    def build(tree):
        (tree / "hello.txt").write_text("hi")
        (tree / "ignored.txt").write_text("x")

    kit.agent.builds = [build]
    assert kit.store.get(to_merge_review(kit)).status == "merge_review"


@pytest.mark.parametrize("where", [".git", "sub/.git"])
def test_planted_git_folder_stops_the_job(kit, where):
    kit.agent.builds = [lambda tree: (tree / where).mkdir(parents=True)]
    assert "for safety" in kit.store.get(to_merge_review(kit)).error


def test_changes_requested_at_both_gates(kit):
    job = submit(kit)
    kit.worker.tick()
    kit.store.request_changes(job, "shorter please")
    kit.worker.tick()
    assert "shorter please" in kit.agent.calls[-1][1]
    kit.store.approve(job)
    kit.agent.builds = [write("hello.txt", "hi"), write("hello.txt", "hi there")]
    kit.worker.tick()
    kit.store.request_changes(job, "add there")
    kit.worker.tick()
    assert "add there" in [p for k, p in kit.agent.calls if k == "build"][-1]
    assert "+hi there" in service.diff(kit.settings, kit.store, job)


def test_merge_with_newer_base(kit):
    job = to_merge_review(kit)
    (kit.repo / "other.txt").write_text("x")
    sh(kit.repo, "add", "-A")
    sh(kit.repo, "commit", "-qm", "someone else")
    kit.store.approve(job)
    kit.worker.tick()
    assert kit.store.get(job).status == "done"
    assert (kit.repo / "other.txt").exists() and (kit.repo / "hello.txt").exists()


def test_merge_conflict_returns_to_the_human(kit):
    job = to_merge_review(kit)
    (kit.repo / "hello.txt").write_text("hi, mine")
    sh(kit.repo, "add", "-A")
    sh(kit.repo, "commit", "-qm", "conflict")
    before = sh(kit.repo, "rev-parse", "main")
    kit.store.approve(job)
    kit.worker.tick()
    got = kit.store.get(job)
    assert got.status == "merge_review" and "Conflicts" in got.error
    assert sh(kit.repo, "rev-parse", "main") == before


def test_merge_never_overwrites_uncommitted_work(kit):
    job = to_merge_review(kit)
    (kit.repo / "hello.txt").write_text("my unsaved work")
    kit.store.approve(job)
    kit.worker.tick()
    assert kit.store.get(job).status == "merge_review"
    assert (kit.repo / "hello.txt").read_text() == "my unsaved work"


def test_merge_when_another_branch_is_checked_out(kit):
    job = to_merge_review(kit)
    sh(kit.repo, "switch", "-qc", "mine")
    kit.store.approve(job)
    kit.worker.tick()
    assert kit.store.get(job).status == "done"
    assert sh(kit.repo, "show", "main:hello.txt") == "hi"


def test_only_one_worker_gets_a_job(kit):
    submit(kit)
    got, start = [], threading.Barrier(5)

    def go(i):
        start.wait()
        got.append(kit.store.claim(f"w{i}", 60))

    threads = [threading.Thread(target=go, args=(i,)) for i in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(j is not None for j in got) == 1


def test_crashed_worker_is_replaced_and_locked_out(kit):
    job = submit(kit)
    old = kit.store.claim("dead", 60)
    kit.store.save(old, lease_until=now() - timedelta(seconds=1))
    assert kit.worker.tick()
    assert kit.store.get(job).status == "spec_review"
    with pytest.raises(Exception, match=job):
        kit.store.finish_stage(old, "done")


def test_job_that_keeps_killing_workers_is_stopped(kit):
    job = submit(kit)
    for _ in range(3):
        kit.store.save(kit.store.claim("w", 60), lease_until=now() - timedelta(seconds=1))
    assert kit.store.claim("w", 60) is None
    assert kit.store.get(job).status == "failed"


def test_cancel_while_waiting_and_while_running(kit):
    job = submit(kit)
    assert kit.store.cancel(job).status == "cancelled"
    assert not kit.worker.tick()

    kit.settings.lease_s = 1
    second = submit(kit)
    kit.worker.tick()
    kit.store.approve(second)

    def slow(tree):
        kit.store.cancel(second)
        time.sleep(0.8)

    kit.agent.builds = [slow]
    kit.worker.tick()
    assert kit.store.get(second).status == "cancelled"
    assert second in kit.sandbox.killed


def test_cannot_skip_a_gate(kit):
    with pytest.raises(Conflict):
        kit.store.approve(submit(kit))


@pytest.mark.parametrize("name", ["../x", "/etc", "missing", "--upload-pack=x", ""])
def test_bad_repo_names(kit, name):
    with pytest.raises(ValueError):
        service.submit(kit.settings, kit.store, name, "title")


def test_api(kit):
    client = TestClient(create_app(kit.settings, kit.store))
    ticket = {"repo": "demo", "title": "Say hi"}
    assert client.post("/jobs", json=ticket).status_code in (401, 403)
    assert client.get("/jobs", headers={"Authorization": "Bearer no"}).status_code == 401
    client.headers["Authorization"] = "Bearer " + "t" * 32
    job = client.post("/jobs", json=ticket).json()
    url = f"/jobs/{job['id']}"
    assert client.post(url + "/approve").status_code == 409
    assert client.post("/jobs", json={**ticket, "repo": "nope"}).status_code == 422
    assert client.get("/jobs/nope").status_code == 404
    kit.worker.tick()
    assert client.post(url + "/approve").json()["status"] == "build"
    kit.worker.tick()
    assert "+hi" in client.get(url + "/diff").text
    assert [e["kind"] for e in client.get(url + "/events").json()][:3] == [
        "submitted",
        "check:hi",
        "spec",
    ]


def test_api_refuses_a_weak_token(kit):
    with pytest.raises(SystemExit):
        create_app(Settings(_env_file=None, api_token="short"), kit.store)


# ---- agent and sandbox contracts
class Canned:
    def __init__(self, result):
        self.result = result

    def run(self, *a, **kw):
        self.args, self.kw = a, kw
        return self.result


def ask(result, tmp_path):
    settings = Settings(_env_file=None)
    settings.anthropic_api_key = "sk-test"
    box = Canned(result)
    run = ClaudeCode(settings, box).run(
        "j", "img", tmp_path, "prompt", budget_usd=1, writable=False, schema=Spec
    )
    return run, box


def test_agent_reads_a_good_reply(tmp_path):
    out = {"is_error": False, "result": "x", "structured_output": SPEC, "total_cost_usd": 0.2}
    run, box = ask(Result(0, json.dumps(out), ""), tmp_path)
    assert run.ok and run.data == SPEC and run.cost_usd == 0.2
    assert "sk-test" not in " ".join(box.args[2])


@pytest.mark.parametrize(
    ("result", "cost"),
    [
        (Result(1, '{"is_error": true, "result": "bad key"}', ""), 0),
        (Result(0, '{"is_error": false, "result": "no data"}', ""), 0),
        (Result(1, "not json", "boom"), 0),
        (Result(124, "", "", timed_out=True), 1),
    ],
)
def test_agent_failures_are_not_treated_as_answers(tmp_path, result, cost):
    run, _ = ask(result, tmp_path)
    assert not run.ok and run.cost_usd == cost


def test_reviewer_cannot_skip_a_criterion():
    assert not Review(**GOOD).problems(1)
    assert Review(**GOOD).problems(2)


def test_sandbox_is_locked_down(tmp_path):
    kw = {"writable": False, "network": False, "secret_names": []}
    cmd = " ".join(DockerSandbox().command("j", "img", ["true"], tmp_path, **kw))
    for flag in ("--network none", "--cap-drop ALL", "--read-only", "no-new-privileges"):
        assert flag in cmd
    assert "target=/work,readonly" in cmd
    assert f"--user {os.getuid()}" in cmd


def test_broken_base_stops_before_any_ai_cost(kit):
    (kit.repo / "hello.txt").write_text("broken")
    sh(kit.repo, "add", "-A")
    sh(kit.repo, "commit", "-qm", "break it")
    job = submit(kit)
    kit.worker.tick()
    assert "Fix main first" in kit.store.get(job).error
    assert not kit.agent.calls
