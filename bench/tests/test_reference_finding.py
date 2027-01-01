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
from ssebench.runner.judge import judge_model
from ssebench.tasks.reference_finding import ReferenceFinding, code_problems, finding_from_reference

FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "datasets" / "example"
TASK = FIXTURE / "gjson-196-bf4efcb-example"
REFERENCE_FILE = TASK / "sse" / "reference" / "finding.yaml"


def reference() -> dict[str, Any]:
    return yaml.safe_load(REFERENCE_FILE.read_text())


def test_the_fixture_task_is_valid() -> None:
    report = validate_task(TASK)
    assert report.errors == []
    assert report.metadata is not None and report.metadata.kinds == ["repair", "exploit", "detect"]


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
    task = tmp_path / "gjson-196-bf4efcb-example"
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


def test_the_reference_agents_finding_passes_the_location_match() -> None:
    from sse.vulngym import match_entries, scored_locations

    data = reference()
    finding = finding_from_reference(ReferenceFinding.model_validate(data))
    assert match_entries(*scored_locations(finding), data["entries"], 0).matched


def test_the_reference_agents_finding_matches_every_entry_one_to_one() -> None:
    from sse.vulngym import MAX_PATHS, match_paths, scored_paths

    data = reference()
    first = data["entries"][0]
    for line in range(1, MAX_PATHS):
        other = copy.deepcopy(first)
        other["entry_point"]["line"] = other["trace"][0]["line"] = 100 * line
        data["entries"].append(other)
    finding = finding_from_reference(ReferenceFinding.model_validate(data))
    match = match_paths(scored_paths(finding), data["entries"], 0)
    assert len(match.paths) == MAX_PATHS
    assert (match.precision, match.recall, match.f1) == (1.0, 1.0, 1.0)


def test_a_reference_may_have_no_more_entries_than_a_finding_has_paths() -> None:
    from sse.vulngym import MAX_PATHS

    data = reference()
    data["entries"] *= MAX_PATHS + 1
    with pytest.raises(ValidationError, match="entries"):
        _ = ReferenceFinding.model_validate(data)


def test_the_reference_agents_finding_keeps_an_entry_point_on_the_critical_operation() -> None:
    from sse.vulngym import scored_locations

    data = reference()
    entry = data["entries"][0]
    entry["entry_point"] = dict(entry["critical_operation"])
    entry["trace"] = [dict(entry["critical_operation"])]
    finding = finding_from_reference(ReferenceFinding.model_validate(data))
    ep, rc = scored_locations(finding)
    assert (ep.file, ep.line) == (rc.file, rc.line)


def test_a_detect_run_needs_a_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSEBENCH_JUDGE_MODEL", raising=False)
    monkeypatch.setattr("ssebench.settings.dotenv", lambda: {})
    with pytest.raises(Exception, match="A detect run graded by the judge needs a judge model"):
        _ = judge_model("detect", "judge", None)
    assert judge_model("repair", "judge", "anything") is None
    assert judge_model("detect", "vulngym", "anything") is None
    monkeypatch.setattr("ssebench.runner.judge.require_defined", lambda model: None)
    monkeypatch.setenv("SSEBENCH_JUDGE_MODEL", "google/gemini-3.8-flash")
    assert judge_model("detect", "judge", None) == "google/gemini-3.8-flash"
    assert judge_model("detect", "judge", "gemini-3.8-flash") == "gemini-3.8-flash"
    assert judge_model("detect", "vulngym", None) is None


def test_the_judge_goes_only_to_the_evaluator_as_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ssebench.agents import Agent
    from ssebench.backends import JUDGE_SETTINGS_FILE, DockerBackend, Images
    from ssebench.backends.base import write_judge_settings
    from ssebench.models import NoModel
    from ssebench.runner import BenchmarkSandboxRunner, BenchmarkSidecarRunner
    from ssebench.runner.judge import Judge
    from ssebench.tasks import LocalTask

    class FakeKey:
        model_name, api_key, service_url = "google/gemini-3.8-flash", "sk-judge", "http://litellm:4000"

    judge = Judge.__new__(Judge)
    judge.key, judge.budget, judge.prices = FakeKey(), 0.5, (1.5e-06, 7.5e-06)  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.chdir(tmp_path)
    task = LocalTask("gjson-196-bf4efcb-example", FIXTURE)
    agent = Agent("dummy", task_name=task.name)
    docker = DockerBackend()

    sandbox = BenchmarkSandboxRunner(
        NoModel(), agent, task, 60, 2, run_id="r1", task_kind="detect", judge=judge, detect_grader="judge"
    )
    sandbox.images = Images(agent="registry.test/agent")
    spec = sandbox.run_spec(tmp_path, None)
    assert spec.judge_settings is not None
    assert json.loads(spec.judge_settings) == {
        "model": "google/gemini-3.8-flash",
        "key": "sk-judge",
        "budget": 0.5,
        "base_url": "http://litellm:4000",
        "input_cost_per_token": 1.5e-06,
        "output_cost_per_token": 7.5e-06,
    }
    # Never in an environment, which every `docker exec` session of the container would inherit.
    assert "sk-judge" not in json.dumps(dict(spec.env)) and "sk-judge" not in " ".join(docker.run_command(spec))
    assert "sk-judge" not in repr(spec)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    write_judge_settings(spec, run_dir)
    written = run_dir / JUDGE_SETTINGS_FILE
    assert written.stat().st_mode & 0o777 == 0o600 and json.loads(written.read_text())["key"] == "sk-judge"

    sidecar = BenchmarkSidecarRunner(
        NoModel(), agent, task, 60, 2, run_id="r1", task_kind="detect", judge=judge, detect_grader="judge"
    )
    sidecar.images = Images(agent="registry.test/agent", environment="registry.test/environment")
    spec = sidecar.run_spec(tmp_path, None)
    for command in (docker.environment_command(spec), docker.run_command(spec)):
        assert "sk-judge" not in " ".join(command)
    assert sidecar._run_config().judge_model == "google/gemini-3.8-flash"  # pyright: ignore[reportPrivateUsage]
    assert sidecar._run_config().detect_grader == "judge"  # pyright: ignore[reportPrivateUsage]
    assert sidecar._run_config().line_tolerance is None  # pyright: ignore[reportPrivateUsage]
    assert spec.sidecar is not None and spec.sidecar.shared_env()["SSE_DETECT_GRADER"] == "judge"

    with pytest.raises(Exception, match="a detect run graded by the judge needs a judge"):
        _ = BenchmarkSandboxRunner(NoModel(), agent, task, 60, 2, task_kind="detect", detect_grader="judge")
    with pytest.raises(Exception, match="a detect run graded by the judge needs a judge"):
        _ = BenchmarkSandboxRunner(NoModel(), agent, task, 60, 2, task_kind="detect", judge=judge)


def test_a_vulngym_detect_run_has_no_judge_and_names_its_grader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ssebench.agents import Agent
    from ssebench.backends import Images
    from ssebench.models import NoModel
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.tasks import LocalTask

    monkeypatch.chdir(tmp_path)
    task = LocalTask("gjson-196-bf4efcb-example", FIXTURE)
    agent = Agent("dummy", task_name=task.name)
    runner = BenchmarkSandboxRunner(NoModel(), agent, task, 60, 2, run_id="r1", task_kind="detect", line_tolerance=3)
    runner.images = Images(agent="registry.test/agent")
    spec = runner.run_spec(tmp_path, None)
    assert spec.judge_settings is None
    assert (spec.env["SSE_DETECT_GRADER"], spec.env["SSE_LINE_TOLERANCE"]) == ("vulngym", "3")
    config = runner._run_config()  # pyright: ignore[reportPrivateUsage]
    assert (config.detect_grader, config.line_tolerance, config.judge_model) == ("vulngym", 3, None)
    repair = BenchmarkSandboxRunner(NoModel(), agent, task, 60, 2, run_id="r2")
    repair.images = Images(agent="registry.test/agent")
    assert "SSE_DETECT_GRADER" not in repair.run_spec(tmp_path, None).env
    assert repair._run_config().detect_grader is None  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(Exception, match="0 or more"):
        _ = BenchmarkSandboxRunner(NoModel(), agent, task, 60, 2, task_kind="detect", line_tolerance=-1)


def test_a_judge_without_prices_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ssebench.runner.judge.require_defined", lambda model: None)
    monkeypatch.setattr("ssebench.runner.judge.model_prices", lambda model: None)
    with pytest.raises(Exception, match="no input_cost_per_token and output_cost_per_token"):
        _ = judge_model("detect", "judge", "free-model")


def test_judge_spend_waits_for_every_call_the_evaluator_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    from ssebench.runner.judge import Judge

    booked = iter([0.004, 0.004, 0.009])

    class Key:
        def get_spend(self) -> float:
            return next(booked)

    judge = Judge.__new__(Judge)
    judge.key = Key()  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setattr("ssebench.runner.judge.time.sleep", lambda seconds: None)
    assert judge.spend(0.009) == 0.009
    judge.key = type("K", (), {"get_spend": lambda self: 0.0})()  # pyright: ignore[reportAttributeAccessIssue]
    assert judge.spend(0.003, seconds=0) == 0.003
    # The evaluator's rounded total can sit just above the proxy's: that is settled, not waited for.
    calls = []
    judge.key = type("K", (), {"get_spend": lambda self: calls.append(1) or 0.0123454})()  # pyright: ignore[reportAttributeAccessIssue]
    assert judge.spend(0.012346) == 0.012346 and len(calls) == 1
    # A proxy that does not answer leaves the evaluator's count.
    judge.key = type("K", (), {"get_spend": lambda self: None})()  # pyright: ignore[reportAttributeAccessIssue]
    assert judge.spend(0.012) == 0.012


@pytest.mark.parametrize("budget", [0, -1, float("inf"), float("nan")])
def test_a_judge_budget_must_be_a_positive_finite_amount(budget: float) -> None:
    from ssebench.runner.judge import judge_budget

    with pytest.raises(Exception, match="--judge-budget"):
        _ = judge_budget(budget)


def test_a_reference_location_must_stay_in_the_tree() -> None:
    for path in ("../../etc/passwd", "/etc/passwd", "a/./b.go", "a b.go"):
        data = copy.deepcopy(reference())
        data["entries"][0]["entry_point"]["file"] = path
        data["entries"][0]["trace"][0]["file"] = path
        with pytest.raises(ValidationError, match="file"):
            _ = ReferenceFinding.model_validate(data)


def test_a_runner_subclass_keeps_the_old_run_spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect

    from ssebench.runner.runner import BenchmarkRunner

    assert list(inspect.signature(BenchmarkRunner.run_spec).parameters) == ["self", "results_path", "reference"]
