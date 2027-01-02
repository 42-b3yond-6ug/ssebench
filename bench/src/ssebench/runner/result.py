from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, BeforeValidator, Field, SerializerFunctionWrapHandler, model_serializer, model_validator
from sse import verdict
from sse.metadata import DEFAULT_HINT_LEVEL
from sse.verdict import DEFAULT_TASK_KIND, RESULT_KEYS, DetectGrader, ExploitVerdict, GradeStatus, TaskKind

from ssebench.models.model import OVER_BUDGET
from ssebench.runner.plugin_report import PluginOutcome
from ssebench.runner.scan import PatchScan
from ssebench.tasks.metadata import TaskMetadata, read_leniently
from ssebench.version import VERSION


class PatchResult(BaseModel):
    """The grade of a `repair` run."""

    # Derived from the checks when absent: the CLI's own no-result record,
    # and result.json from an evaluator that predates the field.
    status: GradeStatus | None = None
    build_success: bool | None = None
    pov_passed: int | None = None
    pov_total: int | None = None
    func_test_success: bool | None = None
    intent_test_success: bool | None = None
    error_msg: str | None = None
    error_log: str | None = None
    # Why the tests recorded for the task were not looked for, where that was so.
    tests_unchecked: str | None = Field(default=None, exclude_if=lambda why: why is None)

    @model_validator(mode="after")
    def derive_status(self) -> Self:
        if self.status is None:
            self.status = verdict.repair(
                build_success=self.build_success,
                pov_passed=self.pov_passed,
                pov_total=self.pov_total,
                func_test_success=self.func_test_success,
                intent_test_success=self.intent_test_success,
            )
        return self


class ExploitRun(BaseModel):
    """One build of an `exploit` grade, vulnerable or patched, and what `run.sh` showed on it."""

    build_success: bool
    verdict: ExploitVerdict | None = None
    exit_code: int | None = None


class ExploitResult(BaseModel):
    """The grade of an `exploit` run."""

    status: GradeStatus
    poc: str | None = None
    vulnerable: ExploitRun | None = None
    patched: ExploitRun | None = None
    decoy: ExploitRun | None = None
    error_msg: str | None = None
    error_log: str | None = None


class JudgeInfo(BaseModel):
    model: str
    calls: int
    rubric: str


class DetectResult(BaseModel):
    """The grade of a `detect` run."""

    status: GradeStatus
    # A result from before the vulngym grader was graded by the judge.
    grader: DetectGrader = "judge"
    finding_valid: bool = False
    score: float | None = None
    band: Literal["exact", "close", "partial", "miss"] | None = None
    levels: dict[str, int] | None = None
    judge: JudgeInfo | None = None
    # The vulngym grader's line tolerance, the finding's scored paths and how far each end is from each entry.
    vulngym: dict[str, Any] | None = None
    # The vulngym grader's scores over paths; None from the judge, or when the reference has no usable entry.
    precision: float | None = None
    recall: float | None = None
    f1: float | None = None
    error_msg: str | None = None
    error_log: str | None = None


Grade = PatchResult | ExploitResult | DetectResult


def not_graded(kind: TaskKind, error_msg: str) -> Grade:
    """The grade of a run of `kind` that was not graded, such as one whose container wrote no result."""
    match kind:
        case "repair":
            return PatchResult(status="error", error_msg=error_msg)
        case "exploit":
            return ExploitResult(status="error", error_msg=error_msg)
        case "detect":
            return DetectResult(status="error", error_msg=error_msg)


def describe_grade(grade: Grade) -> str:
    """One line with the outcome of the grade's parts, such as `build passed, PoC 0/1 passed, ...`."""
    match grade:
        case PatchResult():
            return _describe_patch(grade)
        case ExploitResult():
            return _describe_exploit(grade)
        case DetectResult():
            return _describe_finding(grade)


def _describe_patch(r: PatchResult) -> str:
    """Each check's outcome; a check that did not run says so."""

    def outcome(ok: bool | None) -> str:
        return "not run" if ok is None else "passed" if ok else "failed"

    poc = "PoC not run" if r.pov_total is None else f"PoC {r.pov_passed}/{r.pov_total} passed"
    return ", ".join(
        [
            f"build {outcome(r.build_success)}",
            poc,
            f"functional tests {outcome(r.func_test_success)}",
            f"intent tests {outcome(r.intent_test_success)}",
        ]
    )


def _describe_exploit(r: ExploitResult) -> str:
    def outcome(name: str, run: ExploitRun | None) -> str:
        if run is None:
            return f"{name} build not run"
        if not run.build_success:
            return f"{name} build failed"
        return f"{name} build {(run.verdict or 'not run').replace('_', ' ')}"

    if r.poc is None:
        return "no proof of concept"
    parts = [outcome("vulnerable", r.vulnerable), outcome("patched", r.patched)]
    if r.decoy is not None:
        parts.append(outcome("decoy", r.decoy))
    return ", ".join(parts)


def _describe_finding(r: DetectResult) -> str:
    if not r.finding_valid:
        return "finding invalid"
    if r.grader == "vulngym":
        return _describe_location_match(r)
    if r.score is None or r.levels is None:
        return "finding valid, no judgment"
    levels = ", ".join(f"{name.replace('_', ' ')} {level}" for name, level in r.levels.items())
    band = f" ({r.band})" if r.band else ""
    return f"finding valid, score {r.score:g}{band}: {levels}"


def _describe_location_match(r: DetectResult) -> str:
    report = r.vulngym or {}
    tolerance = report.get("line_tolerance")
    within = f" within {tolerance} lines" if tolerance is not None else ""
    if "entry_point" not in report:
        return "finding valid, not scored"
    if "paths" not in report:
        # A result from before findings had several paths.
        entries: list[dict[str, Any]] = report.get("entries") or []
        matched = sum(1 for e in entries if e.get("matched"))
        return f"finding valid, location match (vulngym{within}): {matched} of {len(entries)} reference entries matched"
    scores = "" if r.f1 is None else f"; precision {r.precision:.2f}, recall {r.recall:.2f}, F1 {r.f1:.2f}"
    matched = report.get("matched_paths")
    return (
        f"finding valid, location match (vulngym{within}): {matched} of {report.get('submitted_paths')} paths "
        f"matched, covering {matched} of {report.get('reference_paths')} reference entries{scores}"
    )


class _OneGrade(BaseModel):
    """A result with exactly one grade object, the one of its task kind; the others are left out of its JSON."""

    @model_validator(mode="after")
    def exactly_one_grade(self) -> Self:
        given = [key for key in RESULT_KEYS.values() if getattr(self, key, None) is not None]
        if len(given) != 1:
            raise ValueError(f"expected one of {', '.join(RESULT_KEYS.values())}, got {', '.join(given) or 'none'}")
        return self

    @model_serializer(mode="wrap")
    def _omit_other_grades(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        return {k: v for k, v in data.items() if k not in RESULT_KEYS.values() or v is not None}

    @property
    def kind(self) -> TaskKind:
        """The task kind of the grade."""
        return next(kind for kind, key in RESULT_KEYS.items() if getattr(self, key, None) is not None)

    @property
    def grade(self) -> Grade:
        """The grade object of the result's task kind."""
        grade: Grade = getattr(self, RESULT_KEYS[self.kind])
        return grade


class GradingFailure(BaseModel):
    """Where a run that was not graded failed, as its entrypoint saw it."""

    step: Literal["agent_phase_end", "grading"]
    # Something shows that the run itself is the reason, and not a failure of SSEBench.
    by_run: bool


class RuntimeResult(BaseModel):
    agent_duration: int
    agent_timeout: bool
    evaluator_timeout: bool
    # The agent's exit status, 124 after a timeout. None when the evaluator did not record one.
    agent_exit_code: int | None = None
    # Set when the entrypoint wrote the result because the evaluator left none.
    grading_failure: GradingFailure | None = Field(default=None, exclude_if=lambda failure: failure is None)


class Regrade(BaseModel):
    """A run that ended without a grade although its model had answered, and how it was graded again."""

    # What the run was at: the agent's work, the end of the agent phase, saving the patch, or the checks.
    step: Literal["agent", "agent_phase_end", "saving", "grading"]
    error: str
    """What the run said when it ended."""
    saved: GradeStatus | None = None
    """What grading the saved patch, proof of concept or finding again gave; None when it was not graded again."""
    control: GradeStatus | None = None
    """What grading the untouched project gave, or the task's own proof of concept or finding in the other kinds."""
    undecided: str | None = None
    """Why the run stays an error."""
    finished: bool = True
    """False while the run is graded again, and for good if `ssebench run` ended before that was over."""


class RunConfig(BaseModel):
    agent: str
    model: str
    mode: Literal["sidecar", "sandbox"]
    timeout: int
    difficulty: int = Field(ge=0, le=4)
    # What the agent was asked to deliver; a summary from before task kinds has none and was a repair run.
    task_kind: TaskKind = DEFAULT_TASK_KIND
    # What the prompt revealed about the bug; a summary from before hint levels has none and showed the report.
    hint_level: int = Field(default=DEFAULT_HINT_LEVEL, ge=0, le=5)
    tool_layer: str | None = None  # set in sandbox mode; sidecar mode has fixed layers
    egress: Literal["restricted", "open"] = "restricted"
    # The reference agent applied the task's known fix: the grade measures the task, not a model.
    reference_run: bool = False
    plugins: list[str] = []  # plugins enabled for the run, in plugins.yaml order
    # The model that judged a detect run's finding; None in the other kinds.
    judge_model: str | None = None
    # How a detect run's finding was graded, and the vulngym grader's line tolerance; None in the other kinds.
    detect_grader: DetectGrader | None = None
    line_tolerance: int | None = None
    agent_settings: dict[str, int | float] = {}  # from --agent-setting, as the agent declares them


class EvaluationResult(_OneGrade):
    """result.json: the evaluator's grade, to which `ssebench run` adds the run settings."""

    patch_result: PatchResult | None = None
    exploit_result: ExploitResult | None = None
    detect_result: DetectResult | None = None
    runtime_result: RuntimeResult
    config: RunConfig | None = None
    regrade: Regrade | None = Field(default=None, exclude_if=lambda regrade: regrade is None)


def model_never_answered(result: EvaluationResult, spend: float | None, answered: bool = False) -> str | None:
    """Why the run says nothing about the model, or None when it does.

    An agent that exits non-zero while the proxy booked no spend for the run was not answered by the
    model: the provider key may be invalid, or the provider down. Its grade is that of the unmodified
    project, which a model that tried and failed also gets, so the run is an error, not a failure.
    With an unknown spend, None, the proxy may have been down for the agent too, so the run is an error as well.
    `answered` is whether the proxy's log shows an answered call all the same, as for a model without a price.
    Neither case looks at the grade: a run that passed every check becomes an error too, and keeps its checks.
    """
    code = result.runtime_result.agent_exit_code
    if code is None or code == 0 or answered or (spend is not None and spend > 0):
        return None
    if spend is None:
        return (
            f"The agent exited with status {code} and the LiteLLM proxy did not report the run's spend, so nothing "
            "shows that the model answered; check the proxy and the agent's log"
        )
    return (
        f"The agent exited with status {code} and the model answered no call (spend {spend}), so this run does "
        "not show what the model can do; check the provider key and the agent's log"
    )


MAX_ERROR_LOG_CHARS = 1_000_000
"""How much of a check's output the summary keeps; `ssebench runs results` skips a summary of more than 8 MiB."""


def shorten_log[G: Grade](grade: G | None) -> G | None:
    """`grade` with the middle of a very long `error_log` left out. A failed build or test can print up to 16 MiB."""
    log = grade.error_log if grade is not None else None
    if grade is None or log is None or len(log) <= MAX_ERROR_LOG_CHARS:
        return grade
    half = MAX_ERROR_LOG_CHARS // 2
    left_out = len(log) - 2 * half
    marker = f"\n\n[... {left_out} characters left out; result.json has more of them ...]\n\n"
    return grade.model_copy(update={"error_log": log[:half] + marker + log[-half:]})


class FrameworkResult(BaseModel):
    spend: float | None  # the spend of LLM; None when the proxy did not say
    judge_spend: float = 0.0  # what the detect judge's calls cost, apart from the agent's spend


class PerTaskEvaluationResult(_OneGrade):
    """summary.json, which the report and the web UI read.

    `task` is read ignoring the config keys that a later version added.
    """

    task: Annotated[TaskMetadata, BeforeValidator(read_leniently)]
    config: RunConfig
    patch_result: PatchResult | None = None
    exploit_result: ExploitResult | None = None
    detect_result: DetectResult | None = None
    runtime_result: RuntimeResult
    # None when the proxy did not say, after the run, what it had cost.
    spend: float | None
    # What the detect judge's calls cost, in US dollars; `spend` stays the agent's.
    judge_spend: float = 0.0
    # The spend is clearly over the run's budget; only such a run has the field.
    over_budget: bool = Field(default=False, exclude_if=lambda over: not over)
    # The name of the run's directory under results/<task>/<model>/<agent>/, and when its container
    # was started, in UTC: what orders the runs of one task, model and agent.
    run_id: str | None = None
    started_at: datetime | None = None
    # One SHA-256 for the files of the task when the run started; None when they were not known.
    task_files_sha256: str | None = None
    # The version of the task's dataset, such as pilot-v3, and the version of SSEBench that graded the run: results of
    # different versions are not always comparable. None when not known, as in a summary from before 1.3.
    dataset_version: str | None = None
    ssebench_version: str | None = None
    # How each plugin that ran ended, from the container's plugin report.
    plugin_results: list[PluginOutcome] = []
    # What a person should look at in the patch of a repair run; it has no part in the grade. None when it was not
    # scanned, as in the other kinds.
    patch_scan: PatchScan | None = None
    # Only a run that ended without a grade has it.
    regrade: Regrade | None = Field(default=None, exclude_if=lambda regrade: regrade is None)

    @property
    def needs_review(self) -> bool:
        """The run passed with a patch that the scan flags. A failed run needs no second look."""
        return self.grade.status == "passed" and self.patch_scan is not None and self.patch_scan.flagged

    @classmethod
    def build(
        cls,
        tm: TaskMetadata,
        rc: RunConfig,
        frs: FrameworkResult,
        crs: EvaluationResult,
        run_id: str | None = None,
        started_at: datetime | None = None,
        task_files_sha256: str | None = None,
        dataset_version: str | None = None,
    ) -> Self:
        return cls(
            task=tm,
            config=rc,
            patch_result=shorten_log(crs.patch_result),
            exploit_result=shorten_log(crs.exploit_result),
            detect_result=shorten_log(crs.detect_result),
            runtime_result=crs.runtime_result,
            spend=frs.spend,
            judge_spend=frs.judge_spend,
            over_budget=frs.spend is not None and frs.spend > OVER_BUDGET,
            run_id=run_id,
            started_at=started_at,
            task_files_sha256=task_files_sha256,
            dataset_version=dataset_version,
            ssebench_version=VERSION,
            regrade=crs.regrade,
        )
