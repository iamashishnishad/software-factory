import pytest
from conftest import SPEC

from factory import service
from factory.agent import Spec, build_prompt, spec_prompt


def part(name, *files):
    return {"name": name, "task": f"Write {name}", "files": list(files)}


API, PAGE = part("API", "app/api.py", "tests/test_api.py"), part("Page", "app/page.html")


def split(*parts):
    return [
        p["name"] for p in Spec(**{**SPEC, "work_parts": list(parts)}).model_dump()["work_parts"]
    ]


def test_separate_parts_are_kept():
    assert split(API, PAGE) == ["API", "Page"]
    assert split(part("A", "app/a"), part("B", "app/ab")) == ["A", "B"]


@pytest.mark.parametrize(
    "parts",
    [
        [API],
        [API, part("Same file", "app/api.py")],
        [API, part("Same file, other spelling", "./app/API.py")],
        [API, part("Folder with the file in it", "app/")],
        [API, part("Outside", "../x.py")],
        [API, part("Outside", "/etc/x")],
        [API, part("Everything", ".")],
        [part(str(i), f"{i}.py") for i in range(5)],
    ],
)
def test_unsafe_split_is_built_by_one_agent(parts):
    assert split(*parts) == []


def test_old_specs_still_work():
    old = {k: v for k, v in SPEC.items() if k != "work_parts"}
    assert Spec(**old).work_parts == []
    assert "lead of" not in build_prompt(old, ["true"], None)


def test_only_the_first_build_is_split():
    spec = {**SPEC, "work_parts": [API, PAGE]}
    assert "lead of 2 agents" in build_prompt(spec, ["true"], None)
    assert "lead of" not in build_prompt(spec, ["true"], "Fix the typo")
    assert "lead of" not in build_prompt(SPEC, ["true"], None)
    assert "2 to 4 parts" in spec_prompt("t", "b", None, None)


def test_split_goes_from_spec_to_build_and_combined_code_is_checked(kit, monkeypatch):
    monkeypatch.setitem(SPEC, "work_parts", [API, PAGE])
    job = service.submit(kit.settings, kit.store, "demo", "Say hi").id
    kit.worker.tick()
    assert [p["name"] for p in kit.store.get(job).spec["work_parts"]] == ["API", "Page"]
    kit.agent.builds = [
        lambda tree: (tree / "hello.txt").write_text("parts do not fit\n"),
        lambda tree: (tree / "hello.txt").write_text("hi\n"),
    ]
    kit.store.approve(job)
    kit.worker.tick()
    builds = [prompt for kind, prompt in kit.agent.calls if kind == "build"]
    assert ["lead of 2 agents" in b for b in builds] == [True, False]
    assert kit.store.get(job).status == "merge_review"
