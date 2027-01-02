"""Recording which tests a task's grading expects, and that the committed records fit the pilot dataset."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import evidence

TASK = "a-task"


@pytest.fixture
def task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Go task in a dataset of its own, and an empty folder for the records."""
    folder = tmp_path / "dataset" / TASK / "sse"
    (folder / "diffs").mkdir(parents=True)
    config = {
        "language": "go",
        "scripts": {"build": "scripts/build.sh", "test": "scripts/test.sh", "run": "scripts/run.sh"},
        "files": {"future_test": "diffs/test.diff"},
    }
    _ = (folder / "config.yaml").write_text(yaml.safe_dump(config))
    for name in ("build.sh", "test.sh", "run.sh", "diffs/test.diff"):
        _ = (folder / name).write_text(name)
    (tmp_path / "recorded").mkdir()
    monkeypatch.setattr(evidence, "DATASET", tmp_path / "dataset")
    monkeypatch.setattr(evidence, "RECORDED", tmp_path / "recorded")
    return folder


def write_run(
    tmp_path: Path, name: str, function: list[str], intent: list[str], status: str = "passed", arch: str = "amd64"
) -> str:
    run = tmp_path / name
    run.mkdir()
    _ = (run / "summary.json").write_text(json.dumps({"patch_result": {"status": status}}))
    for check, tests in (("function_test", function), ("intent_test", intent)):
        _ = (run / f"tests-{check}.json").write_text(json.dumps({"arch": arch, "reported": tests, "missing": []}))
    return str(run)


def recorded(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "recorded" / f"{TASK}.json").read_text())


def test_the_tests_that_every_run_reported_are_recorded(
    task: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert evidence.main(["start", TASK]) == 0
    runs = [
        write_run(tmp_path, "r1", ["p.A", "p.B", "p.Old"], ["p.A", "p.B", "p.New", "p.Flaky"]),
        write_run(tmp_path, "r2", ["p.B", "p.A", "p.Old"], ["p.A", "p.B", "p.New"]),
    ]

    assert evidence.main(["record", TASK, *runs]) == 0

    written = recorded(tmp_path)
    assert set(written["files"]) == {"scripts/build.sh", "scripts/test.sh", "diffs/test.diff"}
    assert (written["tests"], written["env"]) == ("go", {"GOFLAGS": "-v"})
    assert written["arch"] == "amd64"
    assert written["both"] == ["p.A", "p.B"]
    assert written["function_test"] == ["p.Old"]
    assert written["intent_test"] == ["p.New"]
    assert "not in every run: p.Flaky" in capsys.readouterr().out
    assert evidence.main(["check"]) == 0


@pytest.mark.parametrize("name", ["build.sh", "test.sh", "diffs/test.diff"])
def test_a_task_that_changed_has_to_be_recorded_again(task: Path, tmp_path: Path, name: str) -> None:
    assert evidence.main(["start", TASK]) == 0
    runs = [write_run(tmp_path, run, ["p.A"], ["p.A"]) for run in ("r1", "r2")]
    assert evidence.main(["record", TASK, *runs]) == 0

    _ = (task / name).write_text("changed")

    assert "changed since its tests were recorded" in evidence.problems()[0]


def test_one_run_or_a_failed_one_is_not_enough(task: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert evidence.main(["start", TASK]) == 0
    good = write_run(tmp_path, "r1", ["p.A"], ["p.A"])

    assert evidence.main(["record", TASK, good, good]) == 1
    assert "at least two runs" in capsys.readouterr().err
    assert evidence.main(["record", TASK, good, write_run(tmp_path, "r2", ["p.A"], ["p.A"], "failed")]) == 1
    assert "did not pass" in capsys.readouterr().err
    assert evidence.main(["record", TASK, good, write_run(tmp_path, "r3", ["p.A"], [])]) == 1
    assert "no test was reported in intent_test" in capsys.readouterr().err
    other = write_run(tmp_path, "r4", ["p.A"], ["p.A"], arch="arm64")
    assert evidence.main(["record", TASK, good, other]) == 1
    assert "several architectures: amd64, arm64" in capsys.readouterr().err
    assert "no names are recorded" in evidence.problems()[0]


def test_another_language_needs_a_pattern(task: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = yaml.safe_load((task / "config.yaml").read_text())
    _ = (task / "config.yaml").write_text(yaml.safe_dump(config | {"language": "c"}))

    assert evidence.main(["start", TASK]) == 1
    assert "--tests" in capsys.readouterr().err
    assert evidence.main(["start", TASK, "--tests", r"^PASSED (\S+)", "--env", "PYTEST_ADDOPTS=-rA"]) == 0
    assert recorded(tmp_path)["env"] == {"PYTEST_ADDOPTS": "-rA"}


def test_the_recorded_tests_fit_the_pilot_dataset() -> None:
    assert evidence.problems() == []
