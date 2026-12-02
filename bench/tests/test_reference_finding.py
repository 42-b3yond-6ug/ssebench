"""Tests for the reference finding of detect tasks: its format, its code check, the finding the reference
agent submits, and where the judge's key goes."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from sse.finding import parse_finding

from ssebench.dataset.validate import validate_task
from ssebench.runner.judge import JUDGE_ENV, judge_model
from ssebench.tasks.reference_finding import ReferenceFinding, code_problems, finding_from_reference

FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "datasets" / "detect-example"
TASK = FIXTURE / "gjson-196-bf4efcb"
REFERENCE_FILE = TASK / "sse" / "reference" / "finding.yaml"


def reference() -> dict[str, Any]:
    return yaml.safe_load(REFERENCE_FILE.read_text())


def test_the_fixture_task_is_valid() -> None:
    report = validate_task(TASK)
    assert report.errors == []
    assert report.metadata is not None and report.metadata.kinds == ["repair", "detect"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda r: r.pop("cwe"), "cwe"),
        (lambda r: r.update(confidence="certain"), "confidence"),
        (lambda r: r["entries"][0].update(category="Memory Corruption"), "category"),
        (lambda r: r["entries"][0]["critical_operation"].update(line="20-10"), "line"),
        (lambda r: r["entries"][0]["trace"].pop(), "the last node must cover the critical operation"),
        (lambda r: r["entries"][0]["trace"].pop(0), "the first node must cover the entry point"),
        (lambda r: r.update(entries=[]), "entries"),
        (lambda r: r.update(answer="the fix"), "answer"),
    ],
)
def test_the_format_is_checked(change: Any, problem: str) -> None:
    data = copy.deepcopy(reference())
    change(data)
    with pytest.raises(ValidationError, match=problem):
        _ = ReferenceFinding.model_validate(data)


def test_entries_share_one_critical_operation() -> None:
    data = copy.deepcopy(reference())
    other = copy.deepcopy(data["entries"][0])
    other["critical_operation"]["line"] = 10
    other["trace"][-1]["line"] = 10
    data["entries"].append(other)
    with pytest.raises(ValidationError, match="all share one"):
        _ = ReferenceFinding.model_validate(data)


def test_an_invalid_reference_makes_the_task_invalid(tmp_path: Path) -> None:
    task = tmp_path / "gjson-196-bf4efcb"
    _ = shutil.copytree(TASK, task)
    data = reference()
    del data["root_cause"]
    _ = (task / "sse" / "reference" / "finding.yaml").write_text(yaml.safe_dump(data))
    errors = validate_task(task).errors
    assert any(e.startswith("sse/reference/finding.yaml: root_cause") for e in errors), errors


def test_code_is_checked_against_the_tree() -> None:
    ref = ReferenceFinding.read(REFERENCE_FILE)
    lines = [""] * 3000
    for _, loc in ref.locations():
        start, _end = loc.span
        for i, text in enumerate(loc.code.split("\n")):
            lines[start - 1 + i] = text
    tree = "\n".join(lines)
    assert code_problems(ref, lambda f: tree if f == "gjson.go" else None) == []
    edited = tree.replace("func Get(json, path string) Result {", "func Get(json string) Result {")
    problems = code_problems(ref, lambda f: edited)
    assert problems and all("code differs from gjson.go:1873" in p for p in problems)
    assert code_problems(ref, lambda f: None)[0].endswith("gjson.go is not in the vulnerable tree")


def test_the_reference_agents_finding_is_valid_and_points_at_the_defect() -> None:
    finding = finding_from_reference(ReferenceFinding.read(REFERENCE_FILE))
    assert parse_finding(json.dumps(finding).encode()) == finding
    assert finding["locations"][0] == {"file": "gjson.go", "line": "2595-2596", "role": "root_cause"}
    assert {loc["role"] for loc in finding["locations"]} == {"root_cause", "entry_point", "trace"}


def test_a_detect_run_needs_a_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSEBENCH_JUDGE_MODEL", raising=False)
    monkeypatch.setattr("ssebench.settings.dotenv", lambda: {})
    with pytest.raises(Exception, match="A detect run needs a judge model"):
        _ = judge_model("detect", None)
    assert judge_model("repair", "anything") is None
    monkeypatch.setattr("ssebench.runner.judge.require_defined", lambda model: None)
    monkeypatch.setenv("SSEBENCH_JUDGE_MODEL", "google/gemini-3.8-flash")
    assert judge_model("detect", None) == "google/gemini-3.8-flash"
    assert judge_model("detect", "gemini-3.8-flash") == "gemini-3.8-flash"


def test_the_judge_goes_only_to_the_evaluators_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend, Images
    from ssebench.models import NoModel
    from ssebench.runner import BenchmarkSandboxRunner, BenchmarkSidecarRunner
    from ssebench.runner.judge import Judge
    from ssebench.tasks import LocalTask

    class FakeKey:
        model_name, api_key, service_url = "google/gemini-3.8-flash", "sk-judge", "http://litellm:4000"

    judge = Judge.__new__(Judge)
    judge.key, judge.budget = FakeKey(), 0.5  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.chdir(tmp_path)
    task = LocalTask("gjson-196-bf4efcb", FIXTURE)
    agent = Agent("dummy", task_name=task.name)

    sandbox = BenchmarkSandboxRunner(NoModel(), agent, task, 60, 2, run_id="r1", task_kind="detect", judge=judge)
    sandbox.images = Images(agent="registry.test/agent")
    env = sandbox.run_spec(tmp_path, None).env
    assert json.loads(env[JUDGE_ENV]) == {
        "model": "google/gemini-3.8-flash",
        "key": "sk-judge",
        "budget": 0.5,
        "base_url": "http://litellm:4000",
    }
    assert "sk-judge" not in repr(sandbox.run_spec(tmp_path, None))

    sidecar = BenchmarkSidecarRunner(NoModel(), agent, task, 60, 2, run_id="r1", task_kind="detect", judge=judge)
    sidecar.images = Images(agent="registry.test/agent", environment="registry.test/environment")
    spec = sidecar.run_spec(tmp_path, None)
    docker = DockerBackend()
    environment = " ".join(docker.environment_command(spec))
    assert "sk-judge" not in environment and JUDGE_ENV not in environment
    assert any(JUDGE_ENV in arg for arg in docker.run_command(spec))
    assert sidecar._run_config().judge_model == "google/gemini-3.8-flash"  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(Exception, match="a detect run needs a judge"):
        _ = BenchmarkSandboxRunner(NoModel(), agent, task, 60, 2, task_kind="detect")
