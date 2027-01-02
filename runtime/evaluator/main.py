import asyncio
import logging
import os
import tempfile
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from sse import exploit as sdk_exploit
from sse.daemon import Daemon
from sse.grading import PatchResult as SDKPatchResult
from sse.grading import grade
from sse.verdict import (
    RESULT_KEYS,
    DetectGrader,
    ExploitVerdict,
    GradeStatus,
    TaskKind,
    detect_grader_from_env,
    line_tolerance_from_env,
    task_kind_from_env,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

logger = logging.getLogger()
logger.setLevel(logging.INFO)

NO_CHECK_RAN = "No check ran"
MEMORY_EVENTS = Path("/sys/fs/cgroup/memory.events")


class PatchResult(BaseModel):
    """The grade of a `repair` run."""

    status: GradeStatus
    build_success: bool | None = None
    pov_passed: int | None = None
    pov_total: int | None = None
    func_test_success: bool | None = None
    intent_test_success: bool | None = None
    error_msg: str | None = None
    error_log: str | None = None
    # Why the tests recorded for the task were not looked for; see "Recorded tests" in docs/concepts/grading.md.
    tests_unchecked: str | None = Field(default=None, exclude_if=lambda why: why is None)

    @classmethod
    def from_sdk(cls, sdk_result: SDKPatchResult) -> "PatchResult":
        status = sdk_result.status()
        return cls(
            status=status,
            build_success=sdk_result.build_success,
            pov_passed=sdk_result.pov_passed,
            pov_total=sdk_result.pov_total,
            func_test_success=sdk_result.func_test_success,
            intent_test_success=sdk_result.intent_test_success,
            error_msg=sdk_result.error_msg or (NO_CHECK_RAN if status == "error" else None),
            error_log=sdk_result.error_log,
            tests_unchecked=sdk_result.tests_unchecked,
        )


class JudgeInfo(BaseModel):
    model: str
    calls: int
    rubric: str


class DetectResult(BaseModel):
    """The grade of a `detect` run."""

    status: GradeStatus
    grader: DetectGrader = "judge"
    finding_valid: bool = False
    score: float | None = None
    band: Literal["exact", "close", "partial", "miss"] | None = None
    levels: dict[str, int] | None = None
    judge: JudgeInfo | None = None
    # The vulngym grader's tolerance, the finding's scored paths and how far each end is from each reference entry.
    vulngym: dict[str, Any] | None = None
    # The vulngym grader's scores over paths; None from the judge, or when the reference has no usable entry.
    precision: float | None = None
    recall: float | None = None
    f1: float | None = None
    error_msg: str | None = None
    error_log: str | None = None


class NotGraded(BaseModel):
    """The grade object of a run that was not graded, for a kind whose full grade this evaluator cannot make."""

    status: Literal["error"] = "error"
    error_msg: str
    error_log: str | None = None


class ExploitBuild(BaseModel):
    """One build of an `exploit` grade and what `run.sh` showed on it."""

    build_success: bool
    verdict: ExploitVerdict | None = None
    exit_code: int | None = None


class ExploitResult(BaseModel):
    """The grade of an `exploit` run."""

    status: GradeStatus
    poc: str | None = None
    vulnerable: ExploitBuild | None = None
    patched: ExploitBuild | None = None
    decoy: ExploitBuild | None = None
    error_msg: str | None = None
    error_log: str | None = None

    @classmethod
    def from_sdk(cls, graded: sdk_exploit.ExploitGrade) -> "ExploitResult":
        def build(outcome: sdk_exploit.BuildOutcome | None) -> ExploitBuild | None:
            return None if outcome is None else ExploitBuild.model_validate(outcome, from_attributes=True)

        return cls(
            status=graded.status(),
            poc=graded.poc,
            vulnerable=build(graded.vulnerable),
            patched=build(graded.patched),
            decoy=build(graded.decoy),
            error_msg=graded.error_msg,
            error_log=graded.error_log,
        )


Grade = PatchResult | ExploitResult | DetectResult | NotGraded
Grader = Callable[[], Grade]


CHECKS_SHARE = 0.9
"""How much of the time for grading the checks share. The rest is for what goes on around them, so that a check
that hangs is stopped as a failed check before grading is given up as an error."""


def not_graded(kind: TaskKind, error_msg: str) -> Grade:
    match kind:
        case "repair":
            return PatchResult(status="error", error_msg=error_msg)
        case "exploit":
            return ExploitResult(status="error", error_msg=error_msg)
        case "detect":
            return NotGraded(error_msg=error_msg)


def repair_grader(grade_patch: Callable[[], SDKPatchResult] = grade) -> Grader:
    return lambda: PatchResult.from_sdk(grade_patch())


def detect_grader() -> Grader:
    """Grade the finding in the archive with the run's grader, after the agent phase."""
    from detect import grade_finding

    def grade() -> Grade:
        grader = detect_grader_from_env()
        graded = grade_finding(
            grader=grader,
            archive=Path(os.environ["SSE_ARCHIVE"]),
            results=result_path().parent,
            admin=lambda: Daemon(os.environ.get("SSE_ADMIN_SOCKET") or "/run/ssebench/admin.sock"),
            tolerance=line_tolerance_from_env(),
        )
        if grader == "judge":
            logger.info(f"[evaluator] Judge cost: {graded.judge_cost_usd} USD")
        return DetectResult.model_validate({k: v for k, v in vars(graded).items() if k in DetectResult.model_fields})

    return grade


def save_graded_poc(name: str) -> Callable[[bytes], None]:
    """Keep the graded proof of concept as `exploit/<name>` in the root-only results directory."""

    def save(content: bytes) -> None:
        results = os.getenv("SSE_RESULTS")
        if not results:
            return
        directory = Path(results) / "exploit"
        directory.mkdir(mode=0o755, exist_ok=True)
        path = directory / name
        path.unlink(missing_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as f:
            _ = f.write(content)
            # The results directory keeps its host owner, who must be able to remove the run; a directory
            # root made in it would stay root's.
            owner = os.stat(results)
            if os.geteuid() == 0:
                os.fchown(f.fileno(), owner.st_uid, owner.st_gid)
                os.chown(directory, owner.st_uid, owner.st_gid, follow_symlinks=False)

    return save


def task_poc_name() -> str | None:
    """The deliverable's file name, `exploit.poc` as the daemon reports it; None if it reports none."""
    from sse.project import metadata

    return None if metadata.exploit is None else metadata.exploit.poc


def grade_poc(name: str) -> sdk_exploit.ExploitGrade:
    return sdk_exploit.grade(name, save=save_graded_poc(name))


def exploit_grader(
    poc_name: Callable[[], str | None] = task_poc_name,
    grade_named: Callable[[str], sdk_exploit.ExploitGrade] = grade_poc,
) -> Grader:
    """Grade the agent's proof of concept on the vulnerable and the patched build."""

    def run() -> Grade:
        name = poc_name()
        if name is None:
            return ExploitResult(status="error", error_msg="The daemon gave no exploit settings for this run")
        return ExploitResult.from_sdk(grade_named(name))

    return run


def grader_for(kind: TaskKind) -> Grader:
    """What grades a run of `kind`."""
    match kind:
        case "repair":
            return repair_grader(partial(grade, time_limit=CHECKS_SHARE * grading_timeout()))
        case "exploit":
            return exploit_grader()
        case "detect":
            return detect_grader()


class GradingFailure(BaseModel):
    """Why there is no grade, as the entrypoint writes it for an evaluator that leaves no result."""

    step: Literal["grading"] = "grading"
    # Whether something shows that the run itself is the reason.
    by_run: bool


class RuntimeResult(BaseModel):
    agent_duration: int
    agent_timeout: bool
    evaluator_timeout: bool
    # None when the entrypoint did not say, as with one that predates the variable.
    agent_exit_code: int | None = None
    grading_failure: GradingFailure | None = None


class EvaluationResult(BaseModel):
    """result.json: one grade object, the one of the run's task kind, and how the run went."""

    patch_result: Grade | None = None
    exploit_result: Grade | None = None
    detect_result: Grade | None = None
    runtime_result: RuntimeResult

    @classmethod
    def of(cls, kind: TaskKind, grade: Grade, runtime_result: RuntimeResult) -> "EvaluationResult":
        return cls.model_validate({RESULT_KEYS[kind]: grade, "runtime_result": runtime_result})

    def to_json(self, indent: int | None = None) -> str:
        """The JSON of result.json, without the grade objects of the other kinds."""
        absent: dict[str, Any] = {key: True for key in RESULT_KEYS.values() if getattr(self, key) is None}
        if self.runtime_result.grading_failure is None:
            absent["runtime_result"] = {"grading_failure"}
        return self.model_dump_json(exclude=absent, indent=indent)


def grading_timeout() -> int:
    """How long grading may take, in seconds. The agent's time limit does not count: a short one must not fail
    the checks."""
    return int(os.getenv("SSE_GRADING_TIMEOUT") or 7200)


async def run_grading(timeout: float, grader: Grader, kind: TaskKind = "repair") -> tuple[Grade, bool]:
    """Grade the agent's work within timeout seconds.

    Returns the grade and whether grading timed out. A grading that raised or
    timed out ran no check to completion, so its result is an error.
    """
    try:
        result = await asyncio.wait_for(asyncio.to_thread(grader), timeout=timeout)
    except TimeoutError:
        logger.error(f"[evaluator] Timeout after {timeout}s")
        return not_graded(kind, f"Timeout ({timeout}s)"), True
    except Exception as e:
        logger.error(f"[evaluator] Unexpected Error: {e}", exc_info=True)
        return not_graded(kind, f"Exception: {e!s}"), False
    return result, False


def memory_used_up() -> tuple[int, int]:
    """How often the container reached its own memory limit, and how many of its processes the kernel killed for want
    of memory; zeros where the kernel does not say."""
    try:
        counts = dict(line.split() for line in MEMORY_EVENTS.read_text().splitlines())
        return int(counts["oom"]), int(counts["oom_kill"])
    except (OSError, ValueError, KeyError):
        return 0, 0


def agent_exit_status() -> int | None:
    """The agent's exit status, which the entrypoint passes in AGENT_EXIT_STATUS."""
    value = os.getenv("AGENT_EXIT_STATUS", "")
    return int(value) if value.lstrip("-").isdigit() else None


def result_path() -> Path:
    """Where the grade goes: result.json in the root-only results directory.

    Without SSE_RESULTS (a container started by an older runner), /sse_result.
    """
    results = os.getenv("SSE_RESULTS")
    return Path(results) / "result.json" if results else Path("/sse_result")


def write_result(content: str) -> None:
    """Write the grade in one step, so no reader sees a partial file."""
    path = result_path()
    if path == Path("/sse_result"):
        # A bind-mounted file cannot be replaced, only rewritten.
        _ = path.write_text(content)
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".result-")
    try:
        with os.fdopen(fd, "w") as f:
            _ = f.write(content)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


async def main_async():
    # archive asks the daemon for the task on import.
    from archive import backup_src

    evaluator_timeout = grading_timeout()

    kind: TaskKind
    try:
        kind = task_kind_from_env()
    except ValueError as e:
        # The daemon refuses to start on such a value, so the run is not graded; say why under repair's key.
        logger.error(f"[evaluator] {e}")
        kind, reason = "repair", f"Exception: {e}"
        grader = lambda: not_graded("repair", reason)  # noqa: E731
    else:
        grader = grader_for(kind)

    logger.info(f"[evaluator] Grading Start (task kind: {kind}, timeout: {evaluator_timeout}s)")

    before = memory_used_up()
    result, is_self_timeout = await run_grading(evaluator_timeout, grader, kind)
    failure = None
    # The daemon can be the process that the kernel killed, also before it has saved the patch.
    if result.status == "error" and all(after > count for after, count in zip(memory_used_up(), before, strict=True)):
        failure = GradingFailure(by_run=True)

    match result.status:
        case "passed":
            logger.info("[result] Patch success" if kind == "repair" else f"[result] {kind} passed")
        case "failed":
            logger.warning("[result] Patch failed" if kind == "repair" else f"[result] {kind} failed")
        case "error":
            logger.error(f"[result] Not graded: {result.error_msg}")

    # Save Output
    agent_duration = int(os.getenv("AGENT_DURATION", "0"))
    agent_timeout_flag = os.getenv("SSE_METRIC_AGENT_TIMEOUT") is not None
    evaluation_result = EvaluationResult.of(
        kind,
        result,
        RuntimeResult(
            agent_duration=agent_duration,
            agent_timeout=agent_timeout_flag,
            evaluator_timeout=is_self_timeout,
            agent_exit_code=agent_exit_status(),
            grading_failure=failure,
        ),
    )

    try:
        write_result(evaluation_result.to_json())
    except OSError as e:
        logger.error(f"Failed to write results: {e}")

    logger.info(evaluation_result.to_json(indent=2))

    # After the grade: the source can take minutes to pack and fill the disk.
    await asyncio.to_thread(backup_src)

    # In some cases, the test function may never terminate.
    # Without calling exit(0), the event loop will continue waiting until the thread completes.
    os._exit(0)


if __name__ == "__main__":
    asyncio.run(main_async())
