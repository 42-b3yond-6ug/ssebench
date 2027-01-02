"""Unit tests for sse.grading module (no daemon needed)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from sse import grading
from sse.daemon import Daemon
from sse.grading import PatchResult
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


MACHINE = "because the machine ran out of memory."
LIMIT = "because the container reached its memory limit."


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
    ("before", "after", "end"),
    [
        ((0, 1), (0, 2), MACHINE),
        ((0, 1), (1, 2), LIMIT),
        ((1, 1), (1, 1), "output"),
        (None, None, "output"),
    ],
    ids=["machine", "own-limit", "killed-earlier", "not-counted"],
)
def test_the_log_of_a_failed_check_says_that_memory_ran_out(
    check: str,
    message: str,
    before: tuple[int, int] | None,
    after: tuple[int, int] | None,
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

    def run(name: str) -> ScriptResult:
        if name != check:
            return ScriptResult(0, "", "")
        count(after)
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
