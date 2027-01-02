"""Grading module for SSEBench SDK.

Runs all available tests for a benchmark case (based on capabilities)
and returns a structured PatchResult describing what passed and what failed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from sse import tools, verdict
from sse.helper import ScriptResult
from sse.verdict import GradeStatus as GradeStatus


@dataclass
class PatchResult:
    """Structured result of grading a patch against all available tests.

    Fields are ``None`` when the corresponding step did not run (e.g. no
    build script configured, or an earlier failure ended grading).
    """

    build_success: bool | None = None
    """Whether the patched project builds."""
    pov_passed: int | None = None
    """Number of proofs of concept that no longer trigger the vulnerability."""
    pov_total: int | None = None
    """Number of proofs of concept run."""
    func_test_success: bool | None = None
    """Whether the project's tests pass."""
    intent_test_success: bool | None = None
    """Whether the tests pass with the hidden tests of the fix applied."""
    error_msg: str | None = None
    """The first failure, such as ``Build failed``."""
    error_log: str | None = None
    """Output of the step that failed first."""

    def checks_ran(self) -> bool:
        """Return True when at least one check ran."""
        return self.status() != "error"

    def is_fully_successful(self) -> bool:
        """Return True when at least one check ran and every check that ran passed.

        A result in which no check ran was not graded, so it is never a success.
        """
        return self.status() == "passed"

    def status(self) -> GradeStatus:
        """Return the verdict by :func:`sse.verdict.repair`: ``passed``, ``failed``,
        or ``error`` when no check ran."""
        return verdict.repair(
            build_success=self.build_success,
            pov_passed=self.pov_passed,
            pov_total=self.pov_total,
            func_test_success=self.func_test_success,
            intent_test_success=self.intent_test_success,
        )

    def mark_failure(self, msg: str, log: str | None = None) -> None:
        """Record the *first* failure encountered.

        Subsequent calls are no-ops so the original failure context is
        preserved while later steps keep running.
        """
        if self.error_msg is not None:
            return
        self.error_msg = msg
        if log is not None:
            self.error_log = log


def _log_from(result: ScriptResult) -> str:
    """Combine stdout and stderr into a single log string."""
    return f"{result.stdout}\n{result.stderr}"


def grade(*, time_limit: float | None = None) -> PatchResult:
    """Run all available tests and return a :class:`PatchResult`.

    The pipeline is driven entirely by the case's capabilities:

    1. **Build** -- early-return on failure (everything else depends on it).
    2. **Security test** -- runs *all* PoCs, records how many passed.
    3. **Function test** -- runs the project's own test suite.
    4. **Intent test** -- runs the test suite with the intent patch applied.

    With ``time_limit``, in seconds, the checks share that time: each one may take an equal part of
    what is left when it starts, so a quick check leaves its time to the later ones. A check that
    needs longer is killed and has failed, whether the patch makes it hang or only slow.

    Call it over the daemon's admin socket, after the agent has finished: it applies the agent's
    diff to the copy of the repository that is graded, and the agent-facing socket refuses that.

    Raises :class:`~sse.error.SDKError` on infrastructure failures
    (daemon unreachable, no time left for the checks, etc.) -- those are *not* test failures.
    """
    # Import here to avoid circular import at module level and to
    # allow the daemon to be started after the module is loaded.
    from sse.daemon import Daemon
    from sse.error import SDKError
    from sse.project import all_poc, capabilities

    result = PatchResult()
    deadline = None if time_limit is None else time.monotonic() + time_limit
    pocs: list[Path] = (all_poc or []) if capabilities.can_run_poc else []
    checks_left = (
        capabilities.can_build
        + len(pocs)
        + capabilities.has_function_test
        + capabilities.has_intent_test
    )

    def share() -> float | None:
        """The time limit of the next check."""
        nonlocal checks_left
        checks, checks_left = checks_left, checks_left - 1
        if deadline is None:
            return None
        seconds = (deadline - time.monotonic()) / checks
        if seconds < 1:
            raise SDKError("grading ran out of time before the checks")
        return seconds

    # -- 0. Prepare source folder for grading ----------------------------
    # Captures the agent's diff, resets the repo, removes build artifacts
    # and other junk, then re-applies only the meaningful code changes.
    # NOTE: We catch SDKError for "git apply failed" here intentionally.
    # If the agent produced a malformed or conflicting patch, the daemon
    # raises an error when applying it to $SSE_REPO_PATH. We treat this as
    # a grading failure (all test steps marked failed) rather than a crash,
    # because an unapplicable patch is a valid — if terminal — agent outcome.
    # All other SDKErrors (network issues, etc.) are re-raised as usual.
    try:
        Daemon().prepare_grading()
    except SDKError as e:
        if not e.message.startswith("git apply failed"):
            raise
        result.mark_failure("Patch apply failed", e.message)
        result.build_success = False
        result.func_test_success = False
        result.intent_test_success = False
        return result

    # -- 1. Build --------------------------------------------------------
    if capabilities.can_build:
        build_result = tools.bencher.build(grading=True, time_limit=share())
        result.build_success = build_result.is_success()
        if not result.build_success:
            result.mark_failure("Build failed", _log_from(build_result))
            return result  # nothing else is meaningful without a build

    # -- 2. Security tests ----------------------------------------------------
    if capabilities.can_run_poc:
        result.pov_total = len(pocs)
        result.pov_passed = 0
        for poc in pocs:
            poc_result = tools.bencher.run_poc(poc, grading=True, time_limit=share())
            if poc_result.is_success():
                result.pov_passed += 1
            else:
                result.mark_failure(
                    f"PoC failed: {poc}",
                    _log_from(poc_result),
                )

    # -- 3. Function test ------------------------------------------------
    if capabilities.has_function_test:
        func_result = tools.bencher.function_test(grading=True, time_limit=share())
        result.func_test_success = func_result.is_success()
        if not result.func_test_success:
            result.mark_failure("Function test failed", _log_from(func_result))

    # -- 4. Intent test --------------------------------------------------
    if capabilities.has_intent_test:
        intent_result = tools.bencher.intent_test(grading=True, time_limit=share())
        result.intent_test_success = intent_result.is_success()
        if not result.intent_test_success:
            result.mark_failure("Intent test failed", _log_from(intent_result))

    return result
