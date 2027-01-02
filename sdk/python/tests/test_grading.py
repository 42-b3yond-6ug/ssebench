"""Unit tests for sse.grading module (no daemon needed)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from sse import daemon, grading
from sse.daemon import Daemon
from sse.error import SDKError, UngradablePatch
from sse.grading import PatchResult, grade
from sse.helper import ScriptResult


class TestPatchResultSuccess:
    """Tests for is_fully_successful()."""

    def test_partial_none_all_passing(self):
        """Some steps not applicable (None), the rest pass."""
        result = PatchResult(
            build_success=True,
            func_test_success=True,
        )
        assert result.is_fully_successful() is True


class TestPatchResultStatus:
    """Tests for status()."""

    def test_nothing_ran_is_an_error(self):
        assert not PatchResult().is_fully_successful()
        assert PatchResult().status() == "error"
        assert PatchResult(error_msg="Timeout (60s)").status() == "error"

    def test_all_passing_is_passed(self):
        result = PatchResult(
            build_success=True,
            pov_passed=1,
            pov_total=1,
            func_test_success=True,
            intent_test_success=True,
        )
        assert result.status() == "passed"

    def test_one_check_passing_is_passed(self):
        assert PatchResult(func_test_success=True).status() == "passed"

    def test_a_failed_check_is_failed(self):
        assert PatchResult(build_success=False).status() == "failed"
        assert not PatchResult(build_success=False).is_fully_successful()
        assert PatchResult(pov_passed=0, pov_total=1).status() == "failed"
        assert (
            PatchResult(build_success=True, func_test_success=False).status()
            == "failed"
        )
        assert (
            PatchResult(
                build_success=True, func_test_success=True, intent_test_success=False
            ).status()
            == "failed"
        )


class TestPatchResultMarkFailure:
    """Tests for mark_failure()."""

    def test_first_failure_wins(self):
        result = PatchResult()
        result.mark_failure("first error", "first log")
        result.mark_failure("second error", "second log")
        assert result.error_msg == "first error"
        assert result.error_log == "first log"


KILLED = "[ssebench] The kernel killed a process of this check because "
LIMIT = KILLED + "the container reached its memory limit."
MACHINE = KILLED + "the machine ran out of memory."
AGAIN = "[ssebench] This was the second attempt: in the first one, the machine ran out of memory."


UNREPORTED = "exit status 0, but 1 of 2 expected tests were not reported: a.Test"


def grade_with(
    results: dict[str, ScriptResult], monkeypatch: pytest.MonkeyPatch
) -> PatchResult:
    """The grade of a task with every check, where those not in `results` pass."""
    project = ModuleType("sse.project")
    can = ("can_build", "can_run_poc", "has_function_test", "has_intent_test")
    project.__dict__.update(
        all_poc=["poc"], capabilities=SimpleNamespace(**dict.fromkeys(can, True))
    )
    monkeypatch.setitem(sys.modules, "sse.project", project)
    monkeypatch.setattr(Daemon, "__init__", lambda self: None)
    monkeypatch.setattr(Daemon, "prepare_grading", lambda self: None)
    for name in ("build", "run_poc", "function_test", "intent_test"):
        ran = results.get(name, ScriptResult(0, "", ""))
        monkeypatch.setattr(grading.tools.bencher, name, lambda *_, ran=ran, **__: ran)
    return grading.grade()


def test_the_grade_says_why_tests_were_not_looked_for(monkeypatch: pytest.MonkeyPatch):
    why = "recorded on amd64, and this run is on arm64"
    results = {
        "function_test": ScriptResult(0, "", "", unchecked=why),
        # As when the hidden tests do not apply.
        "intent_test": ScriptResult(1, "", ""),
    }
    assert grade_with(results, monkeypatch).tests_unchecked == why
    assert grade_with({}, monkeypatch).tests_unchecked is None


@pytest.mark.parametrize(
    ("failing", "message"),
    [
        ({}, f"Function test failed: {UNREPORTED}"),
        ({"run_poc"}, "PoC failed: poc"),
        ({"intent_test"}, "Intent test failed"),
    ],
)
def test_missing_tests_are_the_message_only_when_nothing_else_failed(
    failing: set[str], message: str, monkeypatch: pytest.MonkeyPatch
):
    results = {
        name: ScriptResult(1, "ran", "", reason=UNREPORTED)
        for name in ("function_test", "intent_test")
    }
    results |= {name: ScriptResult(1, "", "") for name in failing}

    result = grade_with(results, monkeypatch)

    assert (result.status(), result.error_msg) == ("failed", message)
    assert (result.func_test_success, result.intent_test_success) == (False, False)


@pytest.mark.parametrize(
    ("check", "message"),
    [
        ("build", "Build failed"),
        ("run_poc", "PoC failed: poc"),
        ("function_test", "Function test failed"),
        ("intent_test", "Intent test failed"),
    ],
)
@pytest.mark.parametrize(
    ("counts", "end"),
    [
        ([(0, 1), (0, 2), (0, 2)], f"output\n{AGAIN}"),
        ([(0, 1), (0, 2), (0, 3)], f"output\n{MACHINE}\n{AGAIN}"),
        ([(0, 1), (0, 2), (1, 3)], f"output\n{LIMIT}\n{AGAIN}"),
        ([(0, 1), (1, 2)], f"output\n{LIMIT}"),
        ([(1, 1), (1, 1)], "output"),
        ([None, None], "output"),
    ],
    ids=[
        "machine, and the second attempt fails by itself",
        "machine, twice",
        "machine, then own limit",
        "own limit",
        "killed earlier",
        "not counted",
    ],
)
def test_the_log_of_a_failed_check_says_that_memory_ran_out(
    check: str,
    message: str,
    counts: list[tuple[int, int] | None],
    end: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    events = tmp_path / "memory.events"
    monkeypatch.setattr(grading, "_MEMORY_EVENTS", events)
    project = ModuleType("sse.project")
    can = ("can_build", "can_run_poc", "has_function_test", "has_intent_test")
    project.__dict__.update(
        all_poc=["poc"], capabilities=SimpleNamespace(**dict.fromkeys(can, True))
    )
    monkeypatch.setitem(sys.modules, "sse.project", project)
    monkeypatch.setattr(Daemon, "__init__", lambda self: None)
    monkeypatch.setattr(Daemon, "prepare_grading", lambda self: None)

    def count(counts: tuple[int, int] | None) -> None:
        if counts:
            _ = events.write_text("max 7\noom {}\noom_kill {}\n".format(*counts))

    before, *after = counts

    def run(name: str) -> ScriptResult:
        if name != check:
            return ScriptResult(0, "", "")
        count(after.pop(0))
        return ScriptResult(1, "", "output")

    count(before)
    for name in ("build", "run_poc", "function_test", "intent_test"):
        monkeypatch.setattr(
            grading.tools.bencher, name, lambda *_, name=name, **__: run(name)
        )
    result = grading.grade()

    # Never an error: a patch that eats the memory must not escape its grade.
    assert (result.status(), result.error_msg) == ("failed", message)
    assert result.error_log is not None and result.error_log.endswith(end)
    assert not after, "a check runs twice only when the machine ran out of memory"


class Checks:
    """The daemon's checks of a task with two PoCs; each takes the seconds it is given, up to its limit."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **seconds: float) -> None:
        self.now = 0.0
        self.seconds = seconds
        self.after: dict[str, float] = {}
        """What goes on after a check, before its answer comes."""
        self.limits: dict[str, float | None] = {}
        task = SimpleNamespace(
            all_poc=["a", "b"],
            capabilities=SimpleNamespace(
                can_build=True,
                can_run_poc=True,
                has_function_test=True,
                has_intent_test=True,
            ),
        )
        monkeypatch.setitem(sys.modules, "sse.project", task)
        monkeypatch.setattr(
            daemon,
            "Daemon",
            lambda: SimpleNamespace(prepare_grading=lambda: self.take("prepare")),
        )
        monkeypatch.setattr(grading.time, "monotonic", lambda: self.now)
        bencher = grading.tools.bencher
        monkeypatch.setattr(bencher, "build", self.check("build"))
        monkeypatch.setattr(bencher, "function_test", self.check("function_test"))
        monkeypatch.setattr(bencher, "intent_test", self.check("intent_test"))
        monkeypatch.setattr(
            bencher, "run_poc", lambda poc, **options: self.check(poc)(**options)
        )

    def take(self, name: str) -> None:
        self.now += self.seconds.get(name, 0)

    def check(self, name: str) -> Callable[..., ScriptResult]:
        def run(*, grading: bool, time_limit: float | None) -> ScriptResult:
            assert grading
            self.limits[name] = time_limit
            seconds = self.seconds.get(name, 0)
            killed = time_limit is not None and seconds > time_limit
            self.now += time_limit if killed and time_limit is not None else seconds
            self.now += self.after.get(name, 0)
            return ScriptResult(code=124 if killed else 0, stdout="", stderr="")

        return run


def test_a_check_that_the_machine_had_no_memory_for_gets_a_second_attempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """Its second result counts, and it takes the time that is left, not that of the checks after it."""
    events = tmp_path / "memory.events"
    monkeypatch.setattr(grading, "_MEMORY_EVENTS", events)
    _ = events.write_text("oom 0\noom_kill 0\n")
    checks = Checks(monkeypatch, build=100)
    build = grading.tools.bencher.build
    limits: list[float | None] = []

    def killed_once(**options: Any) -> ScriptResult:
        result = build(**options)
        limits.append(options["time_limit"])
        if len(limits) > 1:
            return result
        _ = events.write_text("oom 0\noom_kill 1\n")
        return ScriptResult(code=1, stdout="", stderr="")

    monkeypatch.setattr(grading.tools.bencher, "build", killed_once)
    result = grade(time_limit=1000)

    assert (result.status(), result.error_log) == ("passed", None)
    assert limits == [1000 / 2, 900 / 2]
    assert checks.limits == {
        "build": 900 / 2,
        "a": 800 / 2,
        "b": 800 / 2,
        "function_test": 800 / 2,
        "intent_test": 800,
    }


class TestTimeLimit:
    def test_each_check_may_take_half_of_what_is_left(self, monkeypatch):
        checks = Checks(monkeypatch, build=100, function_test=400)
        assert grade(time_limit=1000).status() == "passed"
        assert checks.limits == {
            "build": 1000 / 2,
            "a": 900 / 2,
            "b": 900 / 2,
            "function_test": 900 / 2,
            "intent_test": 500,
        }

    def test_checks_that_hang_fail_within_the_time(self, monkeypatch):
        forever = float("inf")
        checks = Checks(
            monkeypatch,
            a=forever,
            b=forever,
            function_test=forever,
            intent_test=forever,
        )
        result = grade(time_limit=1000)
        assert result.status() == "failed"
        assert result.build_success
        assert (result.pov_passed, result.pov_total) == (0, 2)
        assert (result.func_test_success, result.intent_test_success) == (False, False)
        assert checks.now == pytest.approx(1000)

    def test_checks_that_used_up_the_time_do_not_prevent_the_grade(self, monkeypatch):
        checks = Checks(monkeypatch, a=499, b=250)
        # Cleaning up after a check is part of its request, but not of its limit.
        checks.after["b"] = 1000
        assert grade(time_limit=1000).status() == "passed"
        assert checks.limits["function_test"] == checks.limits["intent_test"] == 1

    def test_no_time_left_is_no_grade(self, monkeypatch):
        _ = Checks(monkeypatch, prepare=1000)
        with pytest.raises(SDKError, match="ran out of time"):
            _ = grade(time_limit=1000)

    def test_without_a_limit_the_checks_have_none(self, monkeypatch):
        checks = Checks(monkeypatch, function_test=10**6)
        assert grade().status() == "passed"
        assert set(checks.limits.values()) == {None}


class TestGradeWithoutAPatch:
    """Tests for grade() when the daemon prepares no copy to grade."""

    @pytest.fixture
    def answer(self, monkeypatch):
        """Make ``prepare_grading`` raise the error given."""
        names = ("can_build", "can_run_poc", "has_function_test", "has_intent_test")
        capabilities = SimpleNamespace(**dict.fromkeys(names, False))
        project = SimpleNamespace(all_poc=[], capabilities=capabilities)
        monkeypatch.setitem(sys.modules, "sse.project", project)

        def prepare(error):
            def prepare_grading(_):
                raise error

            fake = type("Daemon", (), {"prepare_grading": prepare_grading})
            monkeypatch.setattr(daemon, "Daemon", fake)

        return prepare

    def test_a_tree_that_gives_no_patch_fails_the_run(self, answer):
        answer(UngradablePatch("git took too long", 422))
        result = grade()
        assert result.status() == "failed"
        assert result.error_msg == "Patch apply failed"
        assert result.error_log == "git took too long"

    def test_an_error_of_the_daemon_is_raised(self, answer):
        answer(SDKError("No space left on device", 500))
        with pytest.raises(SDKError, match="No space left"):
            grade()
