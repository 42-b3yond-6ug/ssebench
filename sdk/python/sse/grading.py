"""Grading module for SSEBench SDK.

Runs all available tests for a benchmark case (based on capabilities)
and returns a structured PatchResult describing what passed and what failed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sse import tools, verdict
from sse.helper import ScriptResult
from sse.verdict import GradeStatus as GradeStatus

logger = logging.getLogger(__name__)

_MEMORY_EVENTS = Path("/sys/fs/cgroup/memory.events")
"""The kernel's memory counters of this container, with cgroup v2."""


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
    tests_unchecked: str | None = None
    """Why the tests recorded for the task were not looked for, where there are some."""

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


def _memory_events() -> tuple[int, int]:
    """How often this container reached a memory limit of its own, and how many of its processes the
    kernel killed for want of memory; zeros where the kernel does not say."""
    try:
        counts = dict(line.split() for line in _MEMORY_EVENTS.read_text().splitlines())
        return int(counts["oom"]), int(counts["oom_kill"])
    except (OSError, ValueError, KeyError):
        return 0, 0


_MACHINE_OUT_OF_MEMORY = "the machine ran out of memory"


def _run(check: Callable[[], ScriptResult]) -> tuple[ScriptResult, str]:
    """Run a check; return its result, and its log, which ends by saying so if memory ran out.

    A check that failed when the machine ran out of memory runs once more, since the processes of others can
    have used it up. It counts as failed if it fails again: a patch that uses up the memory cannot be told
    from a machine that had too little of it.
    """
    result, log, why = _attempt(check)
    if result.is_success() or why != _MACHINE_OUT_OF_MEMORY:
        return result, log
    logger.warning(
        f"The kernel killed a process of this check because {why}; running the check once more"
    )
    result, log, _ = _attempt(check)
    return (
        result,
        f"{log}\n[ssebench] This was the second attempt: in the first one, {why}.",
    )


def _attempt(
    check: Callable[[], ScriptResult],
) -> tuple[ScriptResult, str, str | None]:
    """Run a check once; also return why the kernel killed a process of it, if it did."""
    limits, kills = _memory_events()
    result = check()
    limits_after, kills_after = _memory_events()
    log = _log_from(result)
    if kills_after <= kills:
        return result, log, None
    why = (
        "the container reached its memory limit"
        if limits_after > limits
        else _MACHINE_OUT_OF_MEMORY
    )
    log += f"\n[ssebench] The kernel killed a process of this check because {why}."
    return result, log, why


def grade(*, time_limit: float | None = None) -> PatchResult:
    """Run all available tests and return a :class:`PatchResult`.

    The pipeline is driven entirely by the case's capabilities:

    1. **Build** -- early-return on failure (everything else depends on it).
    2. **Security test** -- runs *all* PoCs, records how many passed.
    3. **Function test** -- runs the project's own test suite.
    4. **Intent test** -- runs the test suite with the intent patch applied.

    With ``time_limit``, in seconds, the checks share that time: each one may take half of what is
    left when it starts, and the last one all of it. A check that needs longer is killed and has
    failed, whether the patch makes it hang or only slow.

    A check that failed while the kernel killed one of its processes, because the machine and not
    only the container ran out of memory, runs once more, in the time that is left.

    Call it over the daemon's admin socket, after the agent has finished: it applies the agent's
    diff to the copy of the repository that is graded, and the agent-facing socket refuses that.

    Raises :class:`~sse.error.SDKError` on infrastructure failures
    (daemon unreachable, no time left for the checks, etc.) -- those are *not* test failures.
    """
    # Import here to avoid circular import at module level and to
    # allow the daemon to be started after the module is loaded.
    from sse.daemon import Daemon
    from sse.error import SDKError, UngradablePatch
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
        """The time limit of a check that starts now.

        The function and intent tests are the same suite, each with a build of its own, so half
        is enough for any run that fits the whole time and whose build takes no longer than they do.
        """
        if deadline is None:
            return None
        seconds = deadline - time.monotonic()
        # A second at least: earlier checks that used up the time must not keep the run from a grade.
        return max(1.0, seconds / 2 if checks_left else seconds)

    def run(
        check: Callable[[float | None], ScriptResult],
    ) -> tuple[ScriptResult, str]:
        """Run the next check, in its share of the time."""
        nonlocal checks_left
        checks_left -= 1
        return _run(lambda: check(share()))

    # -- 0. Prepare source folder for grading ----------------------------
    # Captures the agent's diff, resets the repo, removes build artifacts
    # and other junk, then re-applies only the meaningful code changes.
    # NOTE: A tree that gives no patch, or a patch that does not apply, is a
    # valid -- if terminal -- agent outcome: every step counts as failed. All
    # other SDKErrors (network issues, etc.) are raised as usual.
    try:
        Daemon().prepare_grading()
    except UngradablePatch as e:
        result.mark_failure("Patch apply failed", e.message)
        result.build_success = False
        result.func_test_success = False
        result.intent_test_success = False
        return result

    if deadline is not None and time.monotonic() >= deadline:
        raise SDKError("grading ran out of time before the checks")

    # -- 1. Build --------------------------------------------------------
    if capabilities.can_build:
        built, log = run(
            lambda limit: tools.bencher.build(grading=True, time_limit=limit)
        )
        result.build_success = built.is_success()
        if not result.build_success:
            result.mark_failure("Build failed", log)
            return result  # nothing else is meaningful without a build

    # -- 2. Security tests ----------------------------------------------------
    if capabilities.can_run_poc:
        result.pov_total = len(pocs)
        result.pov_passed = 0
        for poc in pocs:
            ran, log = run(
                lambda limit, poc=poc: tools.bencher.run_poc(
                    poc, grading=True, time_limit=limit
                )
            )
            if ran.is_success():
                result.pov_passed += 1
            else:
                result.mark_failure(f"PoC failed: {poc}", log)

    # A test run that failed only because names were missing is no failure of a test, so it gives the
    # result's message only when nothing else failed.
    unreported: list[tuple[str, str]] = []

    def judge(name: str, ran: ScriptResult, log: str) -> bool:
        result.tests_unchecked = result.tests_unchecked or ran.unchecked
        if ran.reason is not None:
            unreported.append((f"{name} failed: {ran.reason}", log))
        elif not ran.is_success():
            result.mark_failure(f"{name} failed", log)
        return ran.is_success()

    # -- 3. Function test ------------------------------------------------
    if capabilities.has_function_test:
        ran, log = run(
            lambda limit: tools.bencher.function_test(grading=True, time_limit=limit)
        )
        result.func_test_success = judge("Function test", ran, log)

    # -- 4. Intent test --------------------------------------------------
    if capabilities.has_intent_test:
        ran, log = run(
            lambda limit: tools.bencher.intent_test(grading=True, time_limit=limit)
        )
        result.intent_test_success = judge("Intent test", ran, log)

    for message, log in unreported:
        result.mark_failure(message, log)
    return result
