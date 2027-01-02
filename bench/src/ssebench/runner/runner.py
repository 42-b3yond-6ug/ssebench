import json
import logging
import os
import shutil
import tempfile
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, final, override

from sse.metadata import DEFAULT_HINT_LEVEL, HINT_LEVEL_ENV
from sse.verdict import (
    DEFAULT_DETECT_GRADER,
    DEFAULT_TASK_KIND,
    DETECT_GRADER_ENV,
    LINE_TOLERANCE_ENV,
    RESULT_KEYS,
    TASK_KIND_ENV,
    DetectGrader,
    TaskKind,
)
from sse.vulngym import DEFAULT_LINE_TOLERANCE

from ssebench import stack
from ssebench.agents import Agent
from ssebench.backends import (
    AGENT_LABEL,
    ARCHIVE_PATH,
    DIFFICULTY_LABEL,
    HINT_LEVEL_LABEL,
    JUDGE_LABEL,
    JUDGE_SETTINGS_FILE,
    MODEL_LABEL,
    RESULTS_LABEL,
    RESULTS_PATH,
    RUN_ID_LABEL,
    TASK_KIND_LABEL,
    TASK_LABEL,
    WEBUI_LABEL,
    Backend,
    BackendError,
    Egress,
    ImageRequest,
    Images,
    Mode,
    Mount,
    NetworkPolicy,
    RunSpec,
    SidecarPair,
)
from ssebench.backends.base import grading_timeout
from ssebench.errors import UserError
from ssebench.extensions import DEFAULT_BACKEND, DEFAULT_TOOL_LAYER, get_backend, get_tool_layer
from ssebench.models import Model, NoModel
from ssebench.models.model import MAX_BUDGET, SPEND_ATTEMPTS, SPEND_RETRY_SECONDS, SPEND_SETTLE_SECONDS
from ssebench.runner.judge import Judge
from ssebench.runner.layout import (
    LATEST,
    RESULTS_DIR,
    SUMMARY_FILE,
    group_dir,
    mark_latest,
    new_run_id,
    run_dir,
    staging_dir,
)
from ssebench.runner.lifecycle import RunEnd, execute, stopped_at
from ssebench.runner.plugin_report import read_plugin_report
from ssebench.runner.reference import (
    is_reference_run,
    reference_artifacts,
    reference_deliverable,
    reference_finding,
    reference_patch,
    reference_run_labels,
)
from ssebench.runner.regrade import (
    DISK_FULL,
    REGRADE_DIR,
    REPLAY_COMMAND,
    STOPPED,
    Attempt,
    Undecided,
    saved_deliverable,
    settle,
    write_replay,
)
from ssebench.runner.result import (
    EvaluationResult,
    FrameworkResult,
    Grade,
    PerTaskEvaluationResult,
    RunConfig,
    RuntimeResult,
    model_never_answered,
    not_graded,
)
from ssebench.runner.scan import scan_run
from ssebench.tasks import Task
from ssebench.tasks.hints import check_hint_level
from ssebench.tasks.kinds import check_task_kind

logger = logging.getLogger(__name__)

ARCHIVE_DIR = "archive"
REFERENCE_PATCH_FILE = "reference.patch"
MIN_FREE_BYTES = 200 * 2**20
"""The free space below which no run starts; the archive of a large project takes tens of megabytes."""

# What a stopped container ends with: 128 plus SIGTERM, or plus SIGKILL, which follows the grace period.
STOP_STATUSES = (143, 137)
GRADE_POLL_SECONDS = 2


def check_free_space(results_path: Path) -> None:
    """Refuse a run whose results the disk of `results_path` cannot hold: it would be paid for and then lost.

    Raises:
        UserError: If less than `MIN_FREE_BYTES` are free there.
    """
    directory = next(parent for parent in results_path.absolute().parents if parent.exists())
    try:
        disk = shutil.disk_usage(directory)
    except OSError as e:
        logger.debug(f"Could not read the free space of {directory}: {e}")
        return
    # Some network file systems report no size at all.
    if disk.total > 0 and disk.free < MIN_FREE_BYTES:
        raise UserError(
            f"Only {disk.free // 2**20} MiB are free on the disk of {directory}, and a run needs "
            f"{MIN_FREE_BYTES // 2**20} MiB for its results. Free some space, then start the run again"
        )


def prepare_run_directory(results_path: Path, staging: Path | None = None) -> Path:
    """Create the run directory with its agent archive, and return the path of its `result.json`.

    With `staging`, the directory is created there and `results_path` is a link to it until
    `settle_run_directory`, so the container's mounts name no task; see `layout.staging_dir`.

    Raises:
        UserError: If the directory exists, since a run never adds to another run's results, or if its disk is
            almost full.
    """
    check_free_space(results_path)
    results_path.parent.mkdir(parents=True, exist_ok=True)
    taken = UserError(f"{results_path} already has results; give the run another --run-id")
    if staging is not None and (results_path.exists() or results_path.is_symlink()):
        raise taken
    directory = staging or results_path
    directory.parent.mkdir(parents=True, exist_ok=True)
    try:
        directory.mkdir()
    except FileExistsError:
        raise taken from None
    try:
        (directory / ARCHIVE_DIR).mkdir()
        (directory / "result.json").touch()
        if staging is not None:
            _link(results_path, staging)
    except OSError as e:
        # A run that started at the same moment with the same run ID, or a file system error: this run
        # leaves nothing behind.
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        if isinstance(e, FileExistsError):
            raise taken from None
        raise UserError(f"Could not create the run directory {results_path}: {e}") from e
    return results_path / "result.json"


def _link(results_path: Path, staging: Path) -> None:
    """Point the run directory at its staging directory, by a relative path between their real places."""
    target = os.path.relpath(staging.resolve(), results_path.parent.resolve())
    results_path.symlink_to(target, target_is_directory=True)


def settle_run_directory(results_path: Path, staging: Path | None = None) -> None:
    """Move a staged run directory to its place, replacing the link to it; nothing for a plain directory.

    Somebody can remove or rename the link's folder while the run lasts. Then `staging` still says where the
    files are, and when they are gone too, the run gets an empty directory to be recorded in.
    """
    if results_path.is_symlink():
        staging = results_path.resolve()
        results_path.unlink()
    elif results_path.exists():
        return
    if staging is None or not staging.exists():
        logger.error(f"The files of the run are gone: {results_path} was moved or removed while the run lasted")
        try:
            results_path.mkdir(parents=True)
        except OSError as e:
            logger.error(f"Could not create {results_path}: {e}")
        return
    try:
        results_path.parent.mkdir(parents=True, exist_ok=True)
        _ = staging.rename(results_path)
    except OSError as e:
        logger.error(f"Could not move {staging} to {results_path}: {e}; the run's files stay in {staging}")
        try:
            _link(results_path, staging)
        except OSError as link_error:
            logger.error(f"Could not link {results_path} to {staging}: {link_error}")


def run_mounts(results_path: Path) -> tuple[Mount, Mount]:
    """The results and archive mounts of a run directory; a staged one by its staging path, which names no task."""
    if results_path.is_symlink():
        results_path = results_path.resolve()
    return (
        Mount(source=str(results_path), target=RESULTS_PATH),
        Mount(source=str(results_path / ARCHIVE_DIR), target=ARCHIVE_PATH),
    )


def read_reference_patch(task: Task) -> bytes | None:
    """The task's reference patch from the task folder, or None without a local copy of it."""
    patch = task.get_task_metadata().files.patch
    source = task.task_file(patch) if patch is not None else None
    if source is None:
        logger.debug(f"No local copy of the reference patch of {task.name}")
        return None
    return source.read_bytes()


def save_reference_patch(patch: bytes | None, results_path: Path) -> None:
    """Write the task's reference patch into the run directory after the run, for reports and the web UI.

    The daemon serves it only on its admin socket, so this is how tools on the host get it. Best effort: the
    run is recorded without it.
    """
    if patch is None:
        return
    path = results_path / REFERENCE_PATCH_FILE
    try:
        _ = path.write_bytes(patch)
    except OSError as e:
        with suppress(OSError):
            path.unlink(missing_ok=True)  # a cut-off patch would pass for the task's
        logger.warning(f"Could not save the reference patch in {results_path}: {e}")


def replace_file(path: Path, content: str) -> None:
    """Replace `path` in one step. The container's root wrote it, so it cannot be rewritten in place."""
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        _ = tmp.write_text(content)
        _ = tmp.replace(path)
    except OSError:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def stopped_after_grading(returncode: int, keep_container: bool, evaluator_file: Path) -> bool:
    """Whether a container that exited with `returncode` was stopped after grading, as a kept one is.

    A kept container waits to be stopped once the evaluator has written the grade, so that stop
    is how the run ends. The same status before the grade exists is a failed run.
    """
    try:
        graded = evaluator_file.stat().st_size > 0
    except OSError:
        graded = False
    return keep_container and returncode in STOP_STATUSES and graded


@dataclass(frozen=True)
class RunOutcome:
    """What a finished run left: its directory and the summary written there."""

    directory: Path
    summary: PerTaskEvaluationResult

    @property
    def passed(self) -> bool:
        return self.summary.grade.status == "passed"


JUDGE_RESULT_FILE = "judge.json"
INVALID_RESULT_FILE = "result.invalid.json"


def judged_cost(path: Path) -> float:
    """What the judge's calls cost, as the evaluator counted them in `judge.json`; 0 without a judgment."""
    try:
        usage = json.loads(path.read_text()).get("usage") or {}
        return float(usage.get("cost_usd") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return 0.0


def read_evaluation(path: Path, container_over: bool = True) -> EvaluationResult | str:
    """The evaluator's result.json, or why there is no result.

    A file that is there but cannot be parsed, such as one that was cut off, is kept as `INVALID_RESULT_FILE`
    once the container is over; until then it is left alone.
    """
    try:
        content = path.read_text().strip()
        if content:
            return EvaluationResult.model_validate_json(content)
    except OSError as e:
        return f"{path.name} cannot be read: {e.strerror or e}"
    except ValueError as e:  # not UTF-8, not JSON or not a grade
        logger.error(f"{path} is not a grade: {e}")
        if not container_over:
            return f"{path.name} is not a grade"
        with suppress(OSError):
            _ = path.replace(path.with_name(INVALID_RESULT_FILE))
        return f"{path.name} is not a grade; it is kept as {INVALID_RESULT_FILE}"
    return "evaluator did not produce output"


GradeAgain = Callable[[EvaluationResult, bool, Callable[[EvaluationResult], None]], EvaluationResult]
"""Grades a run again that ended in an error: from its result, whether its container wrote that, and what records a
result before gradings that can take hours, to the result to record."""


def blame_nobody(grade: Grade, reason: str) -> None:
    """Turn `grade` into an error for which the model is not to blame, and keep what grading said."""
    logger.error(reason)
    grade.error_msg = f"{reason}; grading said: {grade.error_msg}" if grade.error_msg else reason
    grade.status = "error"


def record_results(
    task: Task,
    run_config: RunConfig,
    spend: float | None,
    evaluator_file: Path,
    run_id: str | None = None,
    started_at: datetime | None = None,
    settled_spend: Callable[[], float | None] | None = None,
    judge: Judge | None = None,
    container_over: bool = True,
    proxy_broke: Callable[[float], bool] | None = None,
    out_of_credit: Callable[[float], bool] | None = None,
    failure: str | None = None,
    task_files_sha256: str | None = None,
    dataset_version: str | None = None,
    stopped_at: float | None = None,
    answered: Callable[[], bool] | None = None,
    grade_again: GradeAgain | None = None,
) -> PerTaskEvaluationResult:
    """Complete the run's result.json with the run settings, write the summary beside it, and return it.

    With `container_over` unset, a kept container still has its result.json, which is then left as it is.

    When the agent failed and the proxy has booked no spend, `settled_spend` is asked once more, after the
    proxy's delay in booking it, before the run is recorded as an error for which the model is not to blame.
    A failed agent whose spend the proxy does not report, None, is recorded as such an error too.
    A failed agent is not blamed either when `proxy_broke` says that the proxy stopped before the time of the grade,
    or `out_of_credit` that the provider's account had no credit left by then; a run that passed all the same stays
    passed.
    A run with no `settled_spend` uses no model. `judge` is the judge of a detect run, whose spend is recorded
    apart from the agent's. `failure` is why the backend could not finish the run, in words that
    may be published; it is recorded when the run has no result.
    `stopped_at` is when somebody stopped the run. A grade `failed` from after that says nothing: the build or a
    test was stopped too.
    `answered` is whether the proxy's log shows that the model answered, for a run with no spend. If the model
    answered and the run has an error for a grade, `grade_again` finds out whether the run is the reason. What it
    returns is recorded, and the rules for a failed agent apply to it as to any grade.

    Raises:
        UserError: If the summary cannot be written, for example because the disk is full. It holds the summary.
    """
    evaluation = read_evaluation(evaluator_file, container_over)
    if isinstance(evaluation, EvaluationResult):
        container_result = evaluation
        if container_result.kind != run_config.task_kind:
            reason = (
                f"The evaluator graded task kind {container_result.kind}, but the run asked for "
                f"{run_config.task_kind}; the grade is not recorded"
            )
            logger.error(reason)
            container_result = EvaluationResult.model_validate(
                {
                    RESULT_KEYS[run_config.task_kind]: not_graded(run_config.task_kind, reason),
                    "runtime_result": container_result.runtime_result,
                }
            )
    else:
        if failure is not None:
            evaluation = f"{evaluation}: {failure}"
        logger.error(f"No result: {evaluation}; recording framework failure.")
        grade = not_graded(run_config.task_kind, f"No result: {evaluation}")
        container_result = EvaluationResult.model_validate(
            {
                RESULT_KEYS[run_config.task_kind]: grade,
                "runtime_result": RuntimeResult(agent_duration=0, agent_timeout=False, evaluator_timeout=False),
            }
        )

    def build() -> PerTaskEvaluationResult:
        judge_spend = 0.0
        if judge is not None:
            judge_spend = judge.spend(judged_cost(evaluator_file.with_name(JUDGE_RESULT_FILE)))
        result = PerTaskEvaluationResult.build(
            tm=task.get_task_metadata(),
            rc=run_config,
            frs=FrameworkResult(spend=spend, judge_spend=judge_spend),
            crs=container_result,
            run_id=run_id,
            started_at=started_at,
            task_files_sha256=task_files_sha256,
            dataset_version=dataset_version,
        )
        result.plugin_results = read_plugin_report(evaluator_file.parent)
        return result

    summary_file = evaluator_file.with_name(SUMMARY_FILE)

    def record_meanwhile(result: EvaluationResult) -> None:
        nonlocal container_result
        container_result = result
        try:
            replace_file(summary_file, build().model_dump_json())
        except OSError as e:
            logger.warning(f"Could not write the summary yet; it follows when the run is graded again: {e}")

    grade = container_result.grade
    if grade.status == "error" and grade_again is not None and (spend or (answered is not None and answered())):
        container_result = grade_again(container_result, isinstance(evaluation, EvaluationResult), record_meanwhile)
        grade = container_result.grade
    if stopped_at is not None and grade.status == "failed" and evaluator_file.stat().st_mtime > stopped_at:
        reason = "The run was stopped before its grading was over; run it again"
        logger.error(reason)
        grade.error_msg = f"{reason}; grading said: {grade.error_msg}" if grade.error_msg else reason
        grade.status = "error"
    if settled_spend is not None and container_result.runtime_result.agent_exit_code not in (None, 0):
        if spend == 0:
            spend = settled_spend()
        has_answer = spend == 0 and answered is not None and answered()
        if (reason := model_never_answered(container_result, spend, has_answer)) is not None:
            blame_nobody(container_result.grade, reason)
        elif container_result.grade.status == "failed":
            graded_at, code = evaluator_file.stat().st_mtime, container_result.runtime_result.agent_exit_code
            if proxy_broke is not None and proxy_broke(graded_at):
                reason = (
                    f"The agent exited with status {code} and the LiteLLM proxy restarted or stopped during the run, so "
                    "this run does not show what the model can do; run it again"
                )
                blame_nobody(container_result.grade, reason)
            elif out_of_credit is not None and out_of_credit(graded_at):
                reason = (
                    f"The agent exited with status {code} and the provider refused its model calls because the "
                    "account has no credit left, so this run does not show what the model can do; add credit and run "
                    "it again"
                )
                blame_nobody(container_result.grade, reason)
    container_result.config = run_config
    if container_over:
        try:
            replace_file(evaluator_file, container_result.model_dump_json())
        except OSError as e:
            logger.error(f"Could not add the run settings to {evaluator_file}: {e}")

    per_task_result = build()
    if per_task_result.over_budget:
        logger.warning(f"The run spent ${spend:.2f}, clearly more than its budget of ${MAX_BUDGET}: look at its calls")
    per_task_result.patch_scan = scan_run(evaluator_file.parent, run_config.task_kind, per_task_result.task.language)
    if per_task_result.needs_review:
        logger.warning("The run passed, but its patch has something that a person should look at: see its summary")
    summary = per_task_result.model_dump_json()
    try:
        replace_file(summary_file, summary)
    except OSError as e:
        raise UserError(
            f"The run is over, but its summary could not be written: {e}\n"
            f"Solve that, then save the next line as {summary_file}:\n{summary}"
        ) from e
    return per_task_result


class BenchmarkRunner(ABC):
    """One run of an agent on a task: it prepares the images, describes the run to a backend and records the results.

    The runner knows what a run is and never touches a container platform; the `Backend` does.
    `prebuilt` uses the published agent images of the run instead of building its layers.
    """

    mode: ClassVar[Mode]
    running_message: ClassVar[str]

    def __init__(
        self,
        model: Model | NoModel,
        agent: Agent,
        task: Task,
        timeout: int,
        difficulty: int,
        keep_container: bool = False,
        egress: Egress = "restricted",
        run_id: str | None = None,
        backend: Backend | None = None,
        prebuilt: bool = False,
        task_kind: TaskKind = DEFAULT_TASK_KIND,
        judge: Judge | None = None,
        hint_level: int = DEFAULT_HINT_LEVEL,
        detect_grader: DetectGrader = DEFAULT_DETECT_GRADER,
        line_tolerance: int = DEFAULT_LINE_TOLERANCE,
    ):
        self.model = model
        self.agent = agent
        self.task = task
        self.timeout = timeout
        self.difficulty = difficulty
        self.keep_container = keep_container
        self.egress: Egress = egress
        self.run_id = run_id or new_run_id()
        self.backend = backend or get_backend(DEFAULT_BACKEND)
        self.prebuilt = prebuilt
        # The runners are public API, so they refuse a kind themselves rather than trust the CLI to.
        check_task_kind(task.get_task_metadata(), task_kind)
        check_hint_level(task.get_task_metadata(), hint_level)
        self.task_kind: TaskKind = task_kind
        if (task_kind == "detect" and detect_grader == "judge") != (judge is not None):
            raise UserError("a detect run graded by the judge needs a judge, and no other run has one")
        if line_tolerance < 0:
            raise UserError(f"the line tolerance must be 0 or more, not {line_tolerance}")
        self.detect_grader: DetectGrader = detect_grader
        self.line_tolerance = line_tolerance
        if judge is not None and not self.backend.supports_judge:
            raise UserError(f"The {self.backend.name} backend cannot give a detect run its judge")
        self.judge = judge
        self.reference_finding_file: Path | None = None
        """In a detect reference run, the finding the reference agent submits, while the run lasts."""
        self.hint_level = hint_level
        self.images: Images | None = None
        self.pinned_images: dict[str, str] = {}
        """The images that the run started with, by the names it used; see `Backend.pin_image`."""
        self.task_files: str | None = None
        self.dataset_version: str | None = None

    def build(self):
        """Make the images of the run available: build the layers, or with `prebuilt` pull the published ones."""
        if not self.prebuilt and not self.backend.builds_images:
            raise UserError(f"The {self.backend.name} backend cannot build images; use prebuilt images")
        # Before the images, which hold these files: they can change during a build.
        self.task_files, self.dataset_version = self.task.files_sha256(), self.task.dataset_version()
        self.images = self.backend.prepare_images(self.image_request())

    @abstractmethod
    def image_request(self) -> ImageRequest: ...

    @abstractmethod
    def run_spec(self, results_path: Path, reference: Path | None) -> RunSpec: ...

    @abstractmethod
    def _run_config(self) -> RunConfig: ...

    def graded_run(self) -> tuple[Path, str] | None:
        """The earlier run that makes this one needless, and its grade, passed or failed.

        It is the run that the report counts for this task, model and agent: the latest with the same settings
        that change what a run measures. Its other settings, the task's files and the dataset version, of which the
        report counts one, must be the same too.
        """
        config, files = self._run_config(), self.task.files_sha256()
        measured = {"task_kind", "hint_level", "difficulty", "detect_grader", "line_tolerance"}
        runs: list[tuple[datetime, str, PerTaskEvaluationResult]] = []
        directory = group_dir(self.task.name, self.agent.agent_name, self.model.model_name)
        for path in directory.glob(f"*/{SUMMARY_FILE}"):
            try:
                earlier = PerTaskEvaluationResult.model_validate_json(path.read_text())
            except (OSError, ValueError):
                continue
            if path.parent.name != LATEST and earlier.config.model_dump(include=measured) == config.model_dump(
                include=measured
            ):
                runs.append((earlier.started_at or datetime.min.replace(tzinfo=UTC), path.parent.name, earlier))
        if files is None or not runs:
            return None
        _, run_id, latest = max(runs, key=lambda run: run[:2])
        status = latest.grade.status
        if status not in ("passed", "failed") or latest.config != config or latest.task_files_sha256 != files:
            return None
        if latest.dataset_version != self.task.dataset_version():
            return None
        return directory / run_id, status

    @abstractmethod
    def _report_exit(self, status: int, evaluator_file: Path) -> None: ...

    def _labels(self, results_path: Path) -> dict[str, str]:
        return {
            RESULTS_LABEL: str(results_path),
            WEBUI_LABEL: "true",
            TASK_LABEL: self.task.name,
            MODEL_LABEL: self.model.model_name,
            **({JUDGE_LABEL: self.judge.model_name} if self.judge is not None else {}),
            AGENT_LABEL: self.agent.agent_name,
            **reference_run_labels(self.agent.agent_name),
            RUN_ID_LABEL: self.run_id,
            TASK_KIND_LABEL: self.task_kind,
            DIFFICULTY_LABEL: str(self.difficulty),
            HINT_LEVEL_LABEL: str(self.hint_level),
        }

    def _detect_env(self) -> dict[str, str]:
        """A detect run's grader and line tolerance, for the prompt, `check_finding` and the evaluator."""
        if self.task_kind != "detect":
            return {}
        return {DETECT_GRADER_ENV: self.detect_grader, LINE_TOLERANCE_ENV: str(self.line_tolerance)}

    def _detect_config(self) -> dict[str, Any]:
        """The grader fields of the run's config: set in detect runs only."""
        if self.task_kind != "detect":
            return {}
        tolerance = self.line_tolerance if self.detect_grader == "vulngym" else None
        return {"detect_grader": self.detect_grader, "line_tolerance": tolerance}

    def _judge_settings(self) -> str | None:
        """The judge's settings, which the backend hands to the container that runs the evaluator alone."""
        return self.judge.settings() if self.judge is not None else None

    def _mounts(self, results_path: Path) -> tuple[Mount, Mount]:
        return run_mounts(results_path)

    def run(self) -> RunOutcome:
        assert self.images is not None

        # Read before the run, which can outlast the task folder, for example when the checkout changes branch.
        # It goes into the run directory only afterwards, because the container mounts that.
        patch_file = read_reference_patch(self.task)
        started_at = datetime.now(UTC)
        results_path = run_dir(self.task.name, self.agent.agent_name, self.model.model_name, self.run_id).absolute()
        staging = staging_dir(Path(RESULTS_DIR).absolute())
        evaluator_file = prepare_run_directory(results_path, staging)
        mark_latest(results_path)

        known_spend: float | None = None
        failure: str | None = None
        uses_stack = isinstance(self.model, Model) and self.model.uses_stack
        proxy = stack.proxy_container() if uses_stack else None
        broke = False

        def proxy_broke(graded_at: float) -> bool:
            nonlocal broke
            # Remembered: the proxy can be replaced again by the time somebody stops a kept container.
            broke = broke or (proxy is not None and stack.proxy_broke(proxy, graded_at))
            return broke

        model_answered: bool | None = None

        def answered() -> bool:
            nonlocal model_answered
            if model_answered is None:
                model_answered = isinstance(self.model, Model) and self.model.answered()
            return model_answered

        # How the run's container ended, once it has.
        end: RunEnd | None = None
        settled: EvaluationResult | None = None

        def grade_again(
            first: EvaluationResult, has_result: bool, record_meanwhile: Callable[[EvaluationResult], None]
        ) -> EvaluationResult:
            nonlocal settled
            # Once: a kept run is recorded twice.
            if settled is None:
                settled = self._grade_again(first, results_path, has_result, end, record_meanwhile)
            return settled.model_copy(deep=True)

        no_credit: bool | None = None

        def out_of_credit(graded_at: float) -> bool:
            nonlocal no_credit
            # Asked once: a kept run is recorded twice, and the answer costs a model call.
            if no_credit is None:
                no_credit = isinstance(self.model, Model) and self.model.out_of_credit(graded_at)
            return no_credit

        def record(result_file: Path, container_over: bool = True) -> PerTaskEvaluationResult:
            nonlocal known_spend
            # While a kept container runs, the watcher has waited for the proxy already.
            spend = self.model.get_spend() if container_over else self.model.get_spend(attempts=1)
            # The proxy can be gone by the time somebody stops a kept container.
            known_spend = known_spend if spend is None else spend
            return record_results(
                self.task,
                self._run_config(),
                known_spend,
                result_file,
                self.run_id,
                started_at,
                settled_spend=None if isinstance(self.model, NoModel) else self.model.settled_spend,
                judge=self.judge,
                container_over=container_over,
                proxy_broke=proxy_broke,
                out_of_credit=out_of_credit,
                failure=failure,
                task_files_sha256=self.task_files,
                dataset_version=self.dataset_version,
                stopped_at=stopped_at(),
                answered=answered,
                grade_again=None if isinstance(self.model, NoModel) else grade_again,
            )

        # A prebuilt run has no case image; the image it runs holds the same task files.
        source_image = self.images.task_image() if self.prebuilt else None
        try:
            agent_name, kind = self.agent.agent_name, self.task_kind
            with (
                reference_patch(self.backend, agent_name, self.task, source_image, kind) as patch,
                reference_finding(self.backend, agent_name, self.task, source_image, kind) as finding,
            ):
                self.reference_finding_file = finding
                spec = self.run_spec(results_path, patch)
                logger.info(f"{self.running_message}: {self.task.name}")
                self.pinned_images = {
                    image: self.backend.pin_image(image)
                    for image in (spec.image, spec.sidecar and spec.sidecar.environment_image)
                    if image
                }
                try:
                    with self._recorded_once_graded(evaluator_file, record):
                        end = execute(self.backend, spec, results_path)
                except BackendError as e:
                    logger.error(f"{self.mode.capitalize()} run failed: {e}")
                    failure = e.public or "the backend could not finish the run, and the log of ssebench says why"
                else:
                    self._report_exit(end.status, evaluator_file)
                finally:
                    # The entrypoint deletes it when it starts; a run that failed before then leaves the judge's key.
                    (results_path / JUDGE_SETTINGS_FILE).unlink(missing_ok=True)
        finally:
            settle_run_directory(results_path, staging)
        save_reference_patch(patch_file, results_path)

        return RunOutcome(results_path, record(evaluator_file))

    def _grade_again(
        self,
        first: EvaluationResult,
        results_path: Path,
        has_result: bool,
        end: RunEnd | None,
        record_meanwhile: Callable[[EvaluationResult], None],
    ) -> EvaluationResult:
        """Grade a run again whose `first` grading ended in an error; see `regrade.settle`.

        `end` is how its container ended, or None while a kept one runs.
        """
        deliverable = saved_deliverable(results_path, self.task_kind, self.task)

        def attempt(which: Attempt) -> EvaluationResult | None:
            if stopped_at() is not None:
                raise Undecided(STOPPED)
            if not self.backend.supports_command:
                raise Undecided(f"the {self.backend.name} backend cannot grade a run again")
            what = "what the run saved" if which == "saved" else "the untouched project"
            logger.warning(f"The run ended without a grade; grading {what} in a fresh container")
            return self._grade_in_fresh_container(results_path / REGRADE_DIR / which, which, deliverable)

        outside = None
        if stopped_at() is not None or (end is not None and end.stopped and not has_result):
            outside = STOPPED
        else:
            try:
                check_free_space(results_path)
            except UserError as e:
                logger.error(f"Could not grade the run again: {e}")
                outside = DISK_FULL
        return settle(
            first,
            self._run_config(),
            has_result=has_result,
            out_of_memory=end is not None and end.out_of_memory,
            outside=outside,
            saved=deliverable is not None,
            attempt=attempt,
            record_meanwhile=record_meanwhile,
        )

    def _grade_in_fresh_container(
        self, directory: Path, which: Attempt, deliverable: Path | None
    ) -> EvaluationResult | None:
        """What a fresh container of the run says to `deliverable` or, for the control, to the untouched project.

        No agent, model or plugin takes part. None when the kernel ended the container for want of memory.

        Raises:
            Undecided: If the container got to no result for a reason that need not be the deliverable.
        """
        assert self.images is not None
        # A prebuilt run has no case image; the image it runs holds the same task files.
        source_image = self.images.task_image() if self.prebuilt else None
        try:
            (directory / ARCHIVE_DIR).mkdir(parents=True)
            result_file = directory / "result.json"
            result_file.touch()
            with (
                tempfile.TemporaryDirectory(prefix="ssebench-regrade-") as tmp,
                nullcontext(deliverable)
                if which == "saved"
                else reference_deliverable(self.backend, self.task, source_image, self.task_kind) as submitted,
            ):
                files = write_replay(Path(tmp), self.task_kind, self.task, submitted, self.backend.artifact_limit)
                end = execute(self.backend, self._regrade_spec(directory.resolve(), which, files), directory)
            if end.stopped:
                raise Undecided(STOPPED)
            # A disk that is full by now can be the reason for what the container says.
            check_free_space(directory)
        except UserError as e:
            logger.error(f"Could not grade the run again: {e}")
            raise Undecided(DISK_FULL) from e
        except (RuntimeError, OSError) as e:
            logger.error(f"Could not grade the run again: {e}")
            public = e.public if isinstance(e, BackendError) else None
            raise Undecided(f"a fresh container could not grade it{f': {public}' if public else ''}") from e
        finally:
            # A container that did not start leaves the judge's key.
            for copy in (directory / "source.tar.gz", directory / ARCHIVE_DIR, directory / JUDGE_SETTINGS_FILE):
                with suppress(OSError):
                    shutil.rmtree(copy) if copy.is_dir() else copy.unlink(missing_ok=True)
            # The run's only judgment: `judge_spend` counts its cost, and the web UI shows its reasons.
            with suppress(OSError):
                _ = shutil.copyfile(directory / JUDGE_RESULT_FILE, directory.parents[1] / JUDGE_RESULT_FILE)
        evaluation = read_evaluation(result_file)
        if isinstance(evaluation, EvaluationResult):
            if evaluation.kind != self.task_kind:
                raise Undecided(f"a fresh container graded task kind {evaluation.kind}")
            return evaluation
        if not end.out_of_memory:
            raise Undecided(f"a fresh container ended with status {end.status} and without a result")
        return None

    def _regrade_spec(self, directory: Path, which: Attempt, files: list[Mount]) -> RunSpec:
        """The run's own spec, for a container that only submits `files` and grades them.

        The judge gets the run's saved finding only. The control is graded by location match, which costs nothing.
        """
        spec = self.run_spec(directory, None)
        pinned = self.pinned_images
        grader = {DETECT_GRADER_ENV: "vulngym"} if which == "control" and self.judge is not None else {}
        if (pair := spec.sidecar) is not None:
            image, detect_env = pinned[pair.environment_image], {**pair.detect_env, **grader}
            pair = replace(pair, environment_image=image, keep_alive=False, detect_env=detect_env)
        return replace(
            spec,
            image=pinned[spec.image],
            run_id=f"{self.run_id[:50]}.{which}",
            env={**spec.env, **grader, "SSE_API_KEY": "", "SSE_KEEP_ALIVE": "0", "SSE_PLUGINS": ""},
            sidecar=pair,
            artifacts=tuple(files),
            command=REPLAY_COMMAND,
            # Not the run's labels, by which the web UI and `ssebench runs` find the run.
            labels={TASK_LABEL: self.task.name, TASK_KIND_LABEL: self.task_kind},
            keep=False,
            judge_settings=spec.judge_settings if which == "saved" else None,
            agent_settings={},
        )

    @contextmanager
    def _recorded_once_graded(
        self, result_file: Path, record: Callable[[Path, bool], PerTaskEvaluationResult]
    ) -> Iterator[None]:
        """While a kept container runs, write the summary as soon as the run has its grade.

        The container can stay for days, and a host that goes down meanwhile takes this process with it.
        The run is recorded again when the container ends.
        """
        if not self.keep_container:
            yield
            return
        over = threading.Event()

        def graded() -> bool:
            with suppress(OSError):
                return result_file.stat().st_size > 0
            return False

        def watch() -> None:
            while not graded():
                if over.wait(GRADE_POLL_SECONDS):
                    return
            # The proxy books the last calls with a delay.
            if over.wait(0 if isinstance(self.model, NoModel) else SPEND_SETTLE_SECONDS):
                return
            # Not one long `get_spend`, which would hold up the end of the run while the proxy is down.
            for _ in range(SPEND_ATTEMPTS):
                if self.model.get_spend(attempts=1) is not None:
                    break
                if over.wait(SPEND_RETRY_SECONDS):
                    return
            try:
                summary = record(result_file, False)
            except Exception as e:
                logger.warning(f"Could not write the summary yet; it follows when the container ends: {e}")
                return
            logger.info(f"Grade: {summary.grade.status}. The container is kept until you stop it")

        watcher = threading.Thread(target=watch, name="grade-watcher", daemon=True)
        watcher.start()
        try:
            yield
        finally:
            over.set()
            watcher.join()


@final
class BenchmarkSandboxRunner(BenchmarkRunner):
    mode = "sandbox"
    running_message = "Running Benchmark"

    def __init__(
        self,
        model: Model | NoModel,
        agent: Agent,
        task: Task,
        timeout: int,
        difficulty: int,
        keep_container: bool = False,
        tool_layer: str = DEFAULT_TOOL_LAYER,
        egress: Egress = "restricted",
        plugins: list[str] | None = None,
        select_plugins: bool = False,
        run_id: str | None = None,
        backend: Backend | None = None,
        prebuilt: bool = False,
        task_kind: TaskKind = DEFAULT_TASK_KIND,
        judge: Judge | None = None,
        hint_level: int = DEFAULT_HINT_LEVEL,
        detect_grader: DetectGrader = DEFAULT_DETECT_GRADER,
        line_tolerance: int = DEFAULT_LINE_TOLERANCE,
    ):
        super().__init__(
            model,
            agent,
            task,
            timeout,
            difficulty,
            keep_container,
            egress,
            run_id,
            backend,
            prebuilt,
            task_kind,
            judge,
            hint_level,
            detect_grader,
            line_tolerance,
        )
        if prebuilt and (tool_layer != DEFAULT_TOOL_LAYER or select_plugins):
            raise UserError(
                "Prebuilt images come with their tool layer and plugins; --tool-layer and --plugin need a build"
            )
        self.tool_layer_name = tool_layer
        self.tool_layer = get_tool_layer(tool_layer)
        # plugins: the names to install and enable for the run.
        # select_plugins is True when the user chose them with --plugin, so the
        # container is told exactly which to run (SSE_PLUGINS); when False the
        # set came from plugins.yaml's enabled field and the container reads the
        # same file.
        self.plugins = plugins or []
        self.select_plugins = select_plugins

    @override
    def image_request(self) -> ImageRequest:
        return ImageRequest(
            mode="sandbox",
            task=self.task,
            agent=self.agent,
            tool_layer=self.tool_layer,
            plugins=tuple(self.plugins),
            prebuilt=self.prebuilt,
        )

    @override
    def run_spec(self, results_path: Path, reference: Path | None) -> RunSpec:
        assert self.images is not None
        results, archive = self._mounts(results_path)
        return RunSpec(
            run_id=self.run_id,
            mode="sandbox",
            task_name=self.task.name,
            image=self.images.agent,
            env={
                "SSE_API_KEY": self.model.api_key,
                "SSE_BASE_URL": self.model.service_url,
                "SSE_MODEL_NAME": self.model.model_name,
                "SSE_ARCHIVE": ARCHIVE_PATH,
                "SSE_DIFFICULTY": str(self.difficulty),
                TASK_KIND_ENV: self.task_kind,
                HINT_LEVEL_ENV: str(self.hint_level),
                **self._detect_env(),
                "TIMEOUT": str(self.timeout),
                "SSE_GRADING_TIMEOUT": str(grading_timeout(self.timeout)),
                "SSE_KEEP_ALIVE": "1" if self.keep_container else "0",
                **({"SSE_PLUGINS": ",".join(self.plugins)} if self.select_plugins else {}),
            },
            judge_settings=self._judge_settings(),
            results=results,
            archive=archive,
            artifacts=reference_artifacts(self.agent.agent_name, reference, self.reference_finding_file),
            network=NetworkPolicy(egress=self.egress),
            platform=self.task.platform,
            labels=self._labels(results_path),
            timeout=self.timeout,
            keep=self.keep_container,
            agent_settings=self.agent.settings_text(),
        )

    @override
    def _report_exit(self, status: int, evaluator_file: Path) -> None:
        if status == 0:
            return
        if stopped_after_grading(status, self.keep_container, evaluator_file):
            logger.info(f"The kept container was stopped after grading (exit status {status})")
        else:
            logger.error(f"Agent container stopped with a non-zero exit status: {status}")

    @override
    def _run_config(self) -> RunConfig:
        return RunConfig(
            agent=self.agent.agent_name,
            model=self.model.model_name,
            mode="sandbox",
            timeout=self.timeout,
            difficulty=self.difficulty,
            task_kind=self.task_kind,
            hint_level=self.hint_level,
            tool_layer=self.tool_layer_name,
            egress="open" if self.egress == "open" else "restricted",
            reference_run=is_reference_run(self.agent.agent_name),
            plugins=self.plugins,
            judge_model=self.judge.model_name if self.judge else None,
            **self._detect_config(),
            agent_settings=self.agent.settings,
        )


@final
class BenchmarkSidecarRunner(BenchmarkRunner):
    mode = "sidecar"
    running_message = "Running agent"

    @override
    def image_request(self) -> ImageRequest:
        return ImageRequest(mode="sidecar", task=self.task, agent=self.agent, tool_layer=None, prebuilt=self.prebuilt)

    @override
    def run_spec(self, results_path: Path, reference: Path | None) -> RunSpec:
        assert self.images is not None and self.images.environment is not None
        results, archive = self._mounts(results_path)
        return RunSpec(
            run_id=self.run_id,
            mode="sidecar",
            task_name=self.task.name,
            image=self.images.agent,
            env={
                "SSE_API_KEY": self.model.api_key,
                "SSE_BASE_URL": self.model.service_url,
                "SSE_MODEL_NAME": self.model.model_name,
                "TIMEOUT": str(self.timeout),
                "SSE_GRADING_TIMEOUT": str(grading_timeout(self.timeout)),
            },
            # The agent container runs the evaluator; the environment container never reads the judge.
            judge_settings=self._judge_settings(),
            results=results,
            archive=archive,
            artifacts=reference_artifacts(self.agent.agent_name, reference, self.reference_finding_file),
            network=NetworkPolicy(egress=self.egress),
            platform=self.task.platform,
            labels=self._labels(results_path),
            timeout=self.timeout,
            keep=self.keep_container,
            agent_settings=self.agent.settings_text(),
            sidecar=SidecarPair(
                task_name=self.task.name,
                source_dir=self.task.get_task_metadata().source,
                environment_image=self.images.environment,
                difficulty=self.difficulty,
                task_kind=self.task_kind,
                hint_level=self.hint_level,
                detect_env=self._detect_env(),
                keep_alive=self.keep_container,
            ),
        )

    @override
    def _report_exit(self, status: int, evaluator_file: Path) -> None:
        if status != 0:
            logger.error(f"Sidecar run failed: `docker run` exited with status {status}")

    @override
    def _run_config(self) -> RunConfig:
        return RunConfig(
            agent=self.agent.agent_name,
            model=self.model.model_name,
            mode="sidecar",
            timeout=self.timeout,
            difficulty=self.difficulty,
            task_kind=self.task_kind,
            hint_level=self.hint_level,
            egress="open" if self.egress == "open" else "restricted",
            reference_run=is_reference_run(self.agent.agent_name),
            judge_model=self.judge.model_name if self.judge else None,
            **self._detect_config(),
            agent_settings=self.agent.settings,
        )
