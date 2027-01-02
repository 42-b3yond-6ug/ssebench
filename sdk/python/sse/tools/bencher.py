"""The daemon's ``bencher`` tool: build, test and run proofs of concept on a copy of the source tree.

:mod:`sse.project` wraps these functions for agents. The evaluator calls them with
``grading=True`` over the daemon's admin socket, which runs every check whatever the difficulty
level. Each function raises :class:`~sse.error.SDKError` when the task does not support the check,
when the daemon refuses it, or when the daemon fails; a check that fails is a result with a
non-zero exit code.

The evaluator also gives each check a ``time_limit`` in whole seconds, which the agent-facing socket
refuses. A check that is still running then is killed, keeps its output, and has exit code 124.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from typing import Any, Literal, cast

from sse.daemon import Daemon
from sse.error import SDKError
from sse.exploit import ExploitRun
from sse.helper import ScriptResult, wrap_result

_caps_cache: dict[str, object] = {}


def _limited(
    argument: Mapping[str, object], time_limit: float | None
) -> dict[str, object]:
    limit = {} if time_limit is None else {"time_limit": int(time_limit)}
    return {**argument, **limit}


def _capabilities() -> dict[str, object]:
    """Fetch capabilities from daemon (cached after first call)."""
    global _caps_cache
    if not _caps_cache:
        _caps_cache = Daemon().capabilities()
    return _caps_cache


def _check(cap_key: str, action: str) -> None:
    """Raise SDKError if the capability is not available for this case."""
    if not _capabilities().get(cap_key):
        raise SDKError(f"{action} is not available for this case")


@wrap_result(ScriptResult)
def build(*, grading: bool = False, time_limit: float | None = None):
    """Build the project, and keep the build for :func:`run_poc`.

    With ``grading``, build the clean copy of the repository that ``POST /prepare_grading``
    applied the agent's diff to, instead of the source tree the agent edits.
    """
    _check("can_build", "build")
    return Daemon().tool("bencher", "build", _limited({"grading": grading}, time_limit))


@wrap_result(ScriptResult)
def run_poc(poc, *, grading: bool = False, time_limit: float | None = None):
    """Run the proof of concept ``poc``, a path or an index into the task's list, against the last
    :func:`build`.

    Exit code 0 means that the vulnerability no longer triggers; without a build the exit code is
    -1. ``grading`` has no effect: the proof of concept runs in whatever the last build built.
    """
    _check("can_run_poc", "run_poc")
    argument = {"index": poc} if isinstance(poc, int) else {"poc": str(poc)}
    return Daemon().tool("bencher", "run_poc", _limited(argument, time_limit))


@wrap_result(ScriptResult)
def function_test(*, grading: bool = False, time_limit: float | None = None):
    """Run the project's tests on a copy of the source tree, or with ``grading`` of the graded copy."""
    _check("has_function_test", "function_test")
    return Daemon().tool(
        "bencher", "function_test", _limited({"grading": grading}, time_limit)
    )


def intent_test(
    *, grading: bool = False, time_limit: float | None = None
) -> ScriptResult:
    """Apply the hidden tests of the fix to a copy of the source tree and run the project's tests.

    With ``grading``, the copy is of the graded repository. Hidden tests that do not apply to the
    agent's changes give exit code 1 instead of an error.
    """
    _check("has_intent_test", "intent_test")
    # NOTE: Unlike other bencher functions, we selectively catch SDKError here.
    # During an intent test, the daemon applies a patch before running the test.
    # If the patch fails to apply (e.g., the agent modified files in a way that
    # makes the patch conflict), the daemon raises an SDKError with a message
    # starting with "git apply failed" rather than returning a ScriptResult.
    # We treat this specific error as an "intent failed" outcome (code=1) rather
    # than a hard error, because patch failure is a valid and expected result
    # when the agent's changes are incompatible with the developer's intended fix.
    # All other SDKErrors (network issues, malformed responses, etc.) are re-raised
    # so they are not silently swallowed.
    try:
        data = Daemon().tool(
            "bencher", "intent_test", _limited({"grading": grading}, time_limit)
        )
    except SDKError as e:
        if not e.message.startswith("git apply failed"):
            raise
        return ScriptResult(code=1, stdout="", stderr=e.message)
    if data is None:
        raise SDKError("received None result from daemon")
    try:
        return ScriptResult(**data)
    except Exception:
        raise SDKError(f"unexpected response format: {data}") from None


def run_exploit(
    poc: bytes,
    *,
    build: Literal["vulnerable", "patched", "decoy"] = "vulnerable",
    grading: bool = False,
) -> ExploitRun:
    """Run the proof of concept ``poc``, its content, with the task's run script on a pristine build.

    The build is a fresh copy of the project as the image built it, never the agent's tree. With
    ``build="patched"`` the reference patch is applied to it, and with ``build="decoy"`` a comment
    of a random value is appended to some source files; only grading may ask for those two, over
    the admin socket once the agent phase has ended. ``grading`` starts a new runner session first.
    """
    data = Daemon().tool(
        "bencher",
        "run_exploit",
        {
            "poc": base64.b64encode(poc).decode("ascii"),
            "build": build,
            "grading": grading,
        },
    )
    if not isinstance(data, dict):
        raise SDKError(f"unexpected response format: {data}")
    try:
        return ExploitRun(**cast(dict[str, Any], data))
    except TypeError:
        raise SDKError(f"unexpected response format: {data}") from None
