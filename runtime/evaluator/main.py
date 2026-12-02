import asyncio
import logging
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from sse.daemon import Daemon
from sse.grading import PatchResult as SDKPatchResult
from sse.grading import grade
from sse.verdict import RESULT_KEYS, GradeStatus, TaskKind, task_kind_from_env

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

logger = logging.getLogger()
logger.setLevel(logging.INFO)

NO_CHECK_RAN = "No check ran"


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
        )


class JudgeInfo(BaseModel):
    model: str
    calls: int
    rubric: str


class DetectResult(BaseModel):
    """The grade of a `detect` run."""

    status: GradeStatus
    finding_valid: bool = False
    score: float | None = None
    band: Literal["exact", "close", "partial", "miss"] | None = None
    levels: dict[str, int] | None = None
    judge: JudgeInfo | None = None
    error_msg: str | None = None
    error_log: str | None = None


class NotGraded(BaseModel):
    """The grade object of a run that was not graded, for a kind whose full grade this evaluator cannot make."""

    status: Literal["error"] = "error"
    error_msg: str
    error_log: str | None = None


Grade = PatchResult | DetectResult | NotGraded
Grader = Callable[[], Grade]


def not_graded(kind: TaskKind, error_msg: str) -> Grade:
    return PatchResult(status="error", error_msg=error_msg) if kind == "repair" else NotGraded(error_msg=error_msg)


def repair_grader(grade_patch: Callable[[], SDKPatchResult] = grade) -> Grader:
    return lambda: PatchResult.from_sdk(grade_patch())


def detect_grader() -> Grader:
    """Grade the finding in the archive with the judge, after the agent phase."""
    from judge.grade import grade_detect, load_judge_settings

    def grade_finding() -> Grade:
        grade = grade_detect(
            archive=Path(os.environ["SSE_ARCHIVE"]),
            results=result_path().parent,
            settings=load_judge_settings(),
            admin=lambda: Daemon(os.environ.get("SSE_ADMIN_SOCKET") or "/run/ssebench/admin.sock"),
        )
        logger.info(f"[evaluator] Judge cost: {grade.judge_cost_usd} USD")
        return DetectResult.model_validate({k: v for k, v in vars(grade).items() if k in DetectResult.model_fields})

    return grade_finding


def not_implemented(kind: TaskKind) -> Grader:
    return lambda: NotGraded(error_msg=f"Task kind {kind} is not implemented in this build")


def grader_for(kind: TaskKind) -> Grader:
    """What grades a run of `kind`."""
    match kind:
        case "repair":
            return repair_grader()
        case "detect":
            return detect_grader()
        case "exploit":
            return not_implemented(kind)


class RuntimeResult(BaseModel):
    agent_duration: int
    agent_timeout: bool
    evaluator_timeout: bool
    # None when the entrypoint did not say, as with one that predates the variable.
    agent_exit_code: int | None = None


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
        absent = {key for key in RESULT_KEYS.values() if getattr(self, key) is None}
        return self.model_dump_json(exclude=absent, indent=indent)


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

    evaluator_timeout = int(os.getenv("TIMEOUT", 30 * 60))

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

    result, is_self_timeout = await run_grading(evaluator_timeout, grader, kind)

    match result.status:
        case "passed":
            logger.info("[result] Patch success" if kind == "repair" else f"[result] {kind} passed")
        case "failed":
            logger.warning("[result] Patch failed" if kind == "repair" else f"[result] {kind} failed")
        case "error":
            logger.error(f"[result] Not graded: {result.error_msg}")

    # Save Output
    await asyncio.to_thread(backup_src)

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
        ),
    )

    try:
        write_result(evaluation_result.to_json())
    except OSError as e:
        logger.error(f"Failed to write results: {e}")

    logger.info(evaluation_result.to_json(indent=2))

    # In some cases, the test function may never terminate.
    # Without calling exit(0), the event loop will continue waiting until the thread completes.
    os._exit(0)


if __name__ == "__main__":
    asyncio.run(main_async())
