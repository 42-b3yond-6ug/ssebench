"""Unit tests for sse.grading module (PatchResult only, no daemon needed)."""

from __future__ import annotations

from sse.grading import PatchResult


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
