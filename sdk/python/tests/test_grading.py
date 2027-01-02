"""Unit tests for sse.grading module (no daemon needed)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from sse import daemon, grading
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


class Checks:
    """The daemon's checks of a task with two PoCs; each takes the seconds it is given, up to its limit."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **seconds: float) -> None:
        self.now = 0.0
        self.seconds = seconds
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
            return ScriptResult(code=124 if killed else 0, stdout="", stderr="")

        return run


class TestTimeLimit:
    def test_a_quick_check_leaves_its_time_to_the_later_ones(self, monkeypatch):
        checks = Checks(monkeypatch, build=100, function_test=400)
        assert grade(time_limit=1000).status() == "passed"
        assert checks.limits == {
            "build": 1000 / 5,
            "a": 900 / 4,
            "b": 900 / 3,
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
        project = SimpleNamespace(all_poc=[], capabilities=None)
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
