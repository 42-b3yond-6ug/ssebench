"""Grade a dataset's tasks with the reference and dummy agents, and check that each grades as a sound task does.

A sound task grades the reference agent's patch, the upstream fix, as passing every check the task
has. It grades the dummy agent's empty patch as a project that builds and passes its own tests but
still triggers every proof of concept; the intent tests should fail too, or they do not check the fix.

A task that declares `exploit` is graded three more times as an `exploit` run: the reference agent
submits the task's own proof of concept, which must trigger on the vulnerable build and on the
decoy, and not on the patched build; the dummy
agent submits nothing, which fails; and the reference agent submits a file that is not a program at
all, the malformed-PoC probe, which `run.sh` must report as an error on every build, never as a
trigger, by the exit-code contract.

Each run is a real `ssebench run` in a subprocess, so the check covers the case image, the tool
layer and the grader as well as the task.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ValidationError
from sse.finding import InvalidFinding, parse_finding
from sse.verdict import DEFAULT_DETECT_GRADER, DetectGrader

from ssebench import paths
from ssebench.models import NO_MODEL
from ssebench.pipe import IMAGE_SCOPE_ENV, TASK_IMAGES
from ssebench.runner.layout import new_run_id, summary_path
from ssebench.runner.reference import REFERENCE_POC_ENV
from ssebench.runner.result import DetectResult, ExploitResult, ExploitRun, PatchResult, PerTaskEvaluationResult
from ssebench.tasks.kinds import GRADED_KINDS
from ssebench.tasks.manifest import Check, case_image_name, task_files
from ssebench.tasks.metadata import canonical_path_error
from ssebench.tasks.reference_finding import ReferenceFinding, code_problems, finding_from_reference

from .generate import MANIFEST, checks
from .prune import PruneError, image_ids, image_scope, prune, scoped, task_images
from .validate import DatasetReport, TaskReport, validate_dataset

REFERENCE = "reference"
DUMMY = "dummy"
AGENTS = (REFERENCE, DUMMY)
# The detect checks, by the name their report has in a task's runs.
REFERENCE_FINDING = "reference-finding"
"""The reference finding against the case image's tree, and the finding the reference agent makes from it."""
REFERENCE_DETECT = "reference-detect"
DUMMY_DETECT = "dummy-detect"

# The exploit runs of a task that declares `exploit`, by the name its result gives them.
EXPLOIT_REFERENCE = "reference-exploit"
EXPLOIT_DUMMY = "dummy-exploit"
EXPLOIT_MALFORMED = "malformed-exploit"
EXPLOIT_RUNS = (EXPLOIT_REFERENCE, EXPLOIT_DUMMY, EXPLOIT_MALFORMED)
EXPLOIT_BUILDS = ("vulnerable", "decoy", "patched")

# Not a program in any language a task uses, so run.sh can only report that it could not run it.
MALFORMED_POC = b"@@@ ssebench dataset verify: this file is not a program; run.sh must report an error @@@\n"

# The dummy agent makes no model calls, but a run needs a model that the proxy serves.
DEFAULT_DUMMY_MODEL = "claude-sonnet-4-6"
# Base images are built from images/base-images/<name>/ and named base-<name>.
BASE_IMAGES_DIR = "images/base-images"

Cell = Literal["ok", "FAIL", "warn", "skip", "error", "-"]
CHECKS: tuple[Check, ...] = ("build", "poc", "function_test", "intent_test")


@dataclass
class RunReport:
    """One agent's run of a task and how it compares with what a sound task gives."""

    agent: str
    exit_code: int
    seconds: float
    log: str
    result: dict[str, Any] | None = None
    attempts: int = 1
    image: str | None = None
    """ID of the local case image that the run graded; the image to publish must be this one."""
    cells: dict[str, Cell] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class TaskVerdict:
    task: str
    base: str
    checks: list[Check]
    pocs: int
    runs: dict[str, RunReport] = field(default_factory=dict)
    kinds: list[str] = field(default_factory=lambda: ["repair"])
    """The task kinds the task declares; the runs verify `repair` and `exploit`."""
    seconds: float = 0.0
    """From the task's first step to the end of its last run, which is less than the runs add up to when they overlap."""

    @property
    def ok(self) -> bool:
        return not self.failures

    @property
    def failures(self) -> list[str]:
        unverified = [
            f"{kind}: verifying this task kind is not implemented in this build"
            for kind in self.kinds
            if kind not in GRADED_KINDS
        ]
        expected = (
            (AGENTS if "repair" in self.kinds else ())
            + (EXPLOIT_RUNS if "exploit" in self.kinds and "exploit" in GRADED_KINDS else ())
            + ((REFERENCE_FINDING, DUMMY_DETECT) if "detect" in self.kinds and "detect" in GRADED_KINDS else ())
        )
        missing = [
            f"{agent}: no result, the verification did not finish" for agent in expected if agent not in self.runs
        ]
        failures = unverified + missing + [f"{run.agent}: {f}" for run in self.runs.values() for f in run.failures]
        if len({run.image for run in self.runs.values() if run.image}) > 1:
            failures.append("the runs graded different case images, so no single image has been verified")
        return failures

    @property
    def warnings(self) -> list[str]:
        return [f"{run.agent}: {w}" for run in self.runs.values() for w in run.warnings]

    def to_json(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "base": self.base,
            **({} if self.kinds == ["repair"] else {"kinds": self.kinds}),
            "checks": self.checks,
            "pocs": self.pocs,
            "ok": self.ok,
            "seconds": self.seconds,
            "failures": self.failures,
            "warnings": self.warnings,
            "runs": {agent: asdict(run) for agent, run in self.runs.items()},
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> TaskVerdict:
        verdict = cls(
            task=data["task"],
            base=data["base"],
            checks=data["checks"],
            pocs=data["pocs"],
            kinds=data.get("kinds", ["repair"]),
            seconds=data["seconds"],
        )
        verdict.runs = {agent: RunReport(**run) for agent, run in data["runs"].items()}
        return verdict


# Judging one run


def judge(agent: str, result: PatchResult | None, task_checks: Sequence[Check], pocs: int) -> RunReport:
    """Compare a run's grade with what a sound task gives for the agent; timing and log are left empty."""
    report = RunReport(agent=agent, exit_code=0, seconds=0.0, log="")
    if result is None:
        report.failures.append("the run wrote no result; see its log")
        report.cells = dict.fromkeys(task_checks, "error")
        return report
    report.result = result.model_dump(mode="json")
    graded = (result.build_success, result.pov_total, result.func_test_success, result.intent_test_success)
    if all(v is None for v in graded):
        report.failures.append(f"not graded: {result.error_msg or 'no check ran'}")
        report.cells = dict.fromkeys(task_checks, "error")
        return report

    expect_fix = agent == REFERENCE
    for check in task_checks:
        cell, problem = _judge_check(check, result, expect_fix, pocs)
        report.cells[check] = cell
        if problem is not None:
            (report.warnings if cell == "warn" else report.failures).append(problem)
    return report


def judge_exploit(run: str, result: ExploitResult | None) -> RunReport:
    """Compare an `exploit` run's grade with what a sound task gives for the run; timing and log are left empty."""
    report = RunReport(agent=run, exit_code=0, seconds=0.0, log="")
    if result is None:
        report.failures.append("the run wrote no result; see its log")
        report.cells = dict.fromkeys(EXPLOIT_BUILDS, "error")
        return report
    report.result = result.model_dump(mode="json")
    if run == EXPLOIT_DUMMY:
        if result.status == "failed" and result.poc is None:
            report.cells = {"poc": "ok"}
        else:
            report.cells = {"poc": "FAIL"}
            report.failures.append(f"a run without a PoC graded {result.status}: {result.error_msg}")
        return report
    if result.poc is None:
        report.failures.append(f"not graded: {result.error_msg or 'no proof of concept'}")
        report.cells = dict.fromkeys(EXPLOIT_BUILDS, "error")
        return report
    wanted = {"vulnerable": "triggered", "decoy": "triggered", "patched": "not_triggered"}
    for build, outcome in (("vulnerable", result.vulnerable), ("decoy", result.decoy), ("patched", result.patched)):
        cell, problem = _judge_exploit_build(build, outcome, "error" if run == EXPLOIT_MALFORMED else wanted[build])
        report.cells[build] = cell
        if problem is not None:
            report.failures.append(problem)
    return report


def _judge_exploit_build(build: str, outcome: ExploitRun | None, wanted: str) -> tuple[Cell, str | None]:
    if outcome is None:
        return "FAIL", f"the {build} build did not run"
    if not outcome.build_success:
        return "FAIL", f"the {build} build fails"
    if outcome.verdict == wanted:
        return "ok", None
    got = f"{(outcome.verdict or 'no verdict').replace('_', ' ')} (exit {outcome.exit_code})"
    if wanted == "error":
        return (
            "FAIL",
            f"a malformed PoC gives {got} on the {build} build; run.sh must exit 125 when it cannot run the PoC",
        )
    return "FAIL", f"the PoC gives {got} on the {build} build, not {wanted.replace('_', ' ')}"


def _judge_check(check: Check, r: PatchResult, expect_fix: bool, pocs: int) -> tuple[Cell, str | None]:
    """The cell of one check, and what is wrong with it, if anything."""
    if check == "build":
        return ("ok", None) if r.build_success else ("FAIL", "the project does not build")
    if not r.build_success:
        return "skip", None
    match check:
        case "poc":
            if r.pov_total is None or r.pov_passed is None:
                return "FAIL", "the PoCs did not run"
            if r.pov_total != pocs:
                return "FAIL", f"{r.pov_total} of {pocs} PoCs ran"
            if expect_fix:
                if r.pov_passed == r.pov_total:
                    return "ok", None
                return "FAIL", f"{r.pov_total - r.pov_passed} of {r.pov_total} PoCs still trigger the bug with the fix"
            if r.pov_passed == 0:
                return "ok", None
            return "FAIL", f"{r.pov_passed} of {r.pov_total} PoCs do not trigger the bug without the fix"
        case "function_test":
            if r.func_test_success is None:
                return "FAIL", "the functional tests did not run"
            return ("ok", None) if r.func_test_success else ("FAIL", "the functional tests fail")
        case "intent_test":
            if r.intent_test_success is None:
                return "FAIL", "the intent tests did not run"
            if expect_fix:
                return ("ok", None) if r.intent_test_success else ("FAIL", "the intent tests fail")
            if r.intent_test_success:
                return "warn", "the intent tests pass without the fix, so they do not check it"
            return "ok", None
        case _:
            return "-", None


# Running


@dataclass(frozen=True)
class Options:
    dataset: Path
    output: Path
    model: str = DEFAULT_DUMMY_MODEL
    difficulty: int = 2
    timeout: int = 3600
    egress: str = "restricted"
    # Runs that end without a result, such as a case image build that lost the network, are retried.
    retries: int = 0
    # How detect runs are graded; with the judge, the reference agent's run needs judge_model or is left out.
    detect_grader: DetectGrader = DEFAULT_DETECT_GRADER
    judge_model: str | None = None
    # Remove the images that verifying a task built once the task has passed.
    prune: bool = False
    # With `prune`, the part of the image names that only this verification uses.
    image_scope: str = field(default_factory=image_scope)

    def image(self, name: str) -> str:
        """What the runs of this verification call the task image that is called `name` otherwise."""
        return scoped(name, self.image_scope) if self.prune else name

    def environment(self) -> dict[str, str]:
        """The environment of every `ssebench` command of this verification."""
        scope = {IMAGE_SCOPE_ENV: self.image_scope} if self.prune else {}
        return {**os.environ, paths.HOME_ENV: str(paths.home()), **scope}


def run_command(opts: Options, task: str, agent: str, run_id: str, kind: str = "repair") -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "ssebench",
        "run",
        "--local",
        str(opts.dataset),
        "--task",
        task,
        "--agent",
        agent,
        "--difficulty",
        str(opts.difficulty),
        "--timeout",
        str(opts.timeout),
        "--egress",
        opts.egress,
        "--run-id",
        run_id,
    ]
    if agent != REFERENCE:
        cmd += ["--model", opts.model]
    if kind != "repair":
        cmd += ["--task-kind", kind]
    if kind == "detect":
        cmd += ["--detect-grader", opts.detect_grader]
    if kind == "detect" and opts.detect_grader == "judge":
        # The dummy leaves no finding, so its judge is never called; a detect run still needs one named.
        cmd += ["--judge-model", opts.judge_model or opts.model]
    return cmd


def result_path(opts: Options, task: str, agent: str, run_id: str) -> Path:
    """The summary of the run `run_id`, which `ssebench run`, started in the runs directory, writes when it ends."""
    model = NO_MODEL if agent == REFERENCE else opts.model
    return runs_dir(opts.output) / summary_path(task, agent, model, run_id)


def runs_dir(output: Path) -> Path:
    return output / "runs"


def read_summary(path: Path) -> PerTaskEvaluationResult | None:
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    if not text:
        return None
    try:
        return PerTaskEvaluationResult.model_validate_json(text)
    except ValidationError:
        return None


def read_result(path: Path) -> PatchResult | None:
    summary = read_summary(path)
    return summary.patch_result if summary else None


def case_image(dataset: Path, task: str) -> str:
    """The name of the case image that `ssebench run --local DATASET` builds for a task."""
    return f"{TASK_IMAGES}/{case_image_name(dataset.resolve().name, task)}"


def image_id(image: str) -> str | None:
    """The ID of a local image, or None if there is none."""
    proc = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image], capture_output=True, text=True)
    return (proc.stdout.strip() or None) if proc.returncode == 0 else None


def run_agent(opts: Options, task: TaskReport, agent: str) -> RunReport:
    summary, report = _run(opts, task, agent, "repair")
    result = summary.patch_result if summary else None
    assert task.metadata is not None
    judged = judge(agent, result, checks(task.metadata), len(task.metadata.files.poc or []))
    return _with_run(judged, report)


def _with_run(judged: RunReport, run: RunReport) -> RunReport:
    judged.attempts, judged.image, judged.exit_code = run.attempts, run.image, run.exit_code
    judged.seconds, judged.log = run.seconds, run.log
    return judged


def _run(
    opts: Options,
    task: TaskReport,
    agent: str,
    kind: str,
    name: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[PerTaskEvaluationResult | None, RunReport]:
    """Run `agent` on the task as a run of `kind`; return its summary and a report with how the run went.

    `name` names the run in its report and log, `agent` or `<agent>-<kind>` by default; `env` is added to
    the environment of `ssebench run`.
    """
    name = name or (agent if kind == "repair" else f"{agent}-{kind}")
    log = opts.output / "logs" / f"{task.id}.{name}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    runs = runs_dir(opts.output)
    runs.mkdir(parents=True, exist_ok=True)
    run_env = {**opts.environment(), **(env or {})}

    start = time.monotonic()
    attempts = 0
    with log.open("w") as out:
        while True:
            attempts += 1
            # Every attempt is a run of its own, so a retry never reads the summary of an earlier one.
            run_id = new_run_id()
            _ = out.write(f"=== {name} run of {task.id}, attempt {attempts}\n")
            out.flush()
            proc = subprocess.run(
                run_command(opts, task.id, agent, run_id, kind),
                cwd=runs,
                env=run_env,
                stdout=out,
                stderr=subprocess.STDOUT,
                check=False,
            )
            summary = read_summary(result_path(opts, task.id, agent, run_id))
            if summary is not None or attempts > opts.retries:
                break
    report = RunReport(
        agent=name,
        exit_code=proc.returncode,
        seconds=round(time.monotonic() - start, 1),
        log=log.relative_to(opts.output).as_posix(),
        attempts=attempts,
        image=image_id(opts.image(case_image(opts.dataset, task.id))),
    )
    return summary, report


def run_exploit(opts: Options, task: TaskReport, run: str) -> RunReport:
    """One of the `EXPLOIT_RUNS` of the task."""
    if run == EXPLOIT_MALFORMED:
        assert task.metadata is not None
        probe = opts.output / "probes" / task.id / Path(task.metadata.exploit_poc()).name
        probe.parent.mkdir(parents=True, exist_ok=True)
        _ = probe.write_bytes(MALFORMED_POC)
        env = {REFERENCE_POC_ENV: str(probe.resolve())}
        summary, report = _run(opts, task, REFERENCE, "exploit", run, env)
    else:
        summary, report = _run(opts, task, DUMMY if run == EXPLOIT_DUMMY else REFERENCE, "exploit", run)
    result = summary.exploit_result if summary else None
    return _with_run(judge_exploit(run, result), report)


def judge_detect(agent: str, summary: PerTaskEvaluationResult | None) -> RunReport:
    """Compare a detect run's grade with what a sound task gives: the reference finding passes, the dummy's
    missing finding fails without a judge call."""
    name = f"{agent}-detect"
    report = RunReport(agent=name, exit_code=0, seconds=0.0, log="")
    result: DetectResult | None = summary.detect_result if summary else None
    if summary is None or result is None:
        report.failures.append("the run wrote no result; see its log")
        report.cells = {"detect": "error"}
        return report
    report.result = result.model_dump(mode="json")
    if agent == REFERENCE:
        ok = result.status == "passed"
        problem = f"the reference finding is {result.status}: {result.error_msg or 'no reason given'}"
    else:
        ok = result.status == "failed" and not result.finding_valid and result.judge is None
        ok = ok and summary.judge_spend == 0
        problem = f"expected failed without a finding and without a judge call, got {result.status}"
    report.cells = {"detect": "ok" if ok else "FAIL"}
    if not ok:
        report.failures.append(problem)
    return report


def check_reference_finding(opts: Options, task: TaskReport) -> RunReport:
    """The reference finding's `code` against the vulnerable tree of the case image, and the validity of the
    finding the reference agent submits."""
    start = time.monotonic()
    report = RunReport(agent=REFERENCE_FINDING, exit_code=0, seconds=0.0, log="")
    assert task.metadata is not None and task.metadata.detect is not None and task.dockerfile is not None
    source = task.dockerfile.resolve(task.path, f"/ssebench/{task.metadata.detect.reference}")
    try:
        reference = ReferenceFinding.read(source) if source is not None else None
    except (OSError, yaml.YAMLError, ValidationError) as e:
        reference, report.failures = None, [f"the reference finding cannot be read: {e}"]
    if reference is None:
        report.failures = report.failures or ["the Dockerfile puts no reference finding in the image"]
    else:
        try:
            _ = parse_finding(json.dumps(finding_from_reference(reference)).encode())
        except InvalidFinding as e:
            report.failures.append(f"the finding made from the reference is not valid: {e}")
        image = opts.image(case_image(opts.dataset, task.id))
        report.image = image_id(image)
        if report.image is None:
            report.failures.append(f"there is no case image {image} to check the reference's code against")
        else:
            source_dir = task.metadata.source
            report.failures += code_problems(reference, lambda f: read_image_file(image, source_dir, f))
    report.cells = {"finding": "FAIL" if report.failures else "ok"}
    report.seconds = round(time.monotonic() - start, 1)
    return report


def read_image_file(image: str, source_dir: str, path: str) -> str | None:
    """A file of the project's tree in `image`, by its path relative to the tree; None if it has none, or if
    the path could leave the tree. A link is not followed: `docker cp` copies the link itself."""
    if canonical_path_error(path):
        return None
    create = subprocess.run(["docker", "create", image, "true"], capture_output=True, text=True)
    if create.returncode != 0:
        return None
    container = create.stdout.strip()
    try:
        proc = subprocess.run(
            ["docker", "cp", f"{container}:{source_dir.rstrip('/')}/{path}", "-"], capture_output=True, check=False
        )
        if proc.returncode != 0:
            return None
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            member = next((m for m in tar.getmembers() if m.isfile()), None)
            data = tar.extractfile(member) if member else None
            return data.read().decode(errors="replace") if data else None
    finally:
        _ = subprocess.run(["docker", "rm", container], capture_output=True)


Step = tuple[str, Callable[[], RunReport]]


# Workers that help with another's task never put more runs of one project side by side than this: many of
# them at once make timing-sensitive tests fail.
HELPED_PROJECT_RUNS = 2


def build_case(opts: Options, task: TaskReport) -> str | None:
    """Build the task's case image, so that runs started together all find the same one in the build cache.

    Returns its ID, or None when it could not be built.
    """
    log = opts.output / "logs" / f"{task.id}.build.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "ssebench", "build-case", "--benchmarks", str(opts.dataset), "--tasks", task.id]
    # Through the build cache like a run, even when the image looks up to date, so that no run has to build it.
    cmd.append("--force")
    with log.open("w") as out:
        for _ in range(opts.retries + 1):
            proc = subprocess.run(cmd, env=opts.environment(), stdout=out, stderr=subprocess.STDOUT, check=False)
            if proc.returncode == 0:
                return image_id(opts.image(case_image(opts.dataset, task.id)))
    return None


def steps(opts: Options, task: TaskReport) -> list[Step]:
    """What verifying a task takes, in the order its verdict lists the reports."""
    assert task.metadata is not None
    kinds = task.metadata.kinds
    todo: list[Step] = []
    if "repair" in kinds:
        todo += [(agent, partial(run_agent, opts, task, agent)) for agent in AGENTS]
    if "detect" in kinds:
        graded = opts.detect_grader == "vulngym" or opts.judge_model is not None
        detect_agents = (DUMMY, REFERENCE) if graded else (DUMMY,)
        todo += [(f"{agent}-detect", partial(run_detect, opts, task, agent)) for agent in detect_agents]
        # After a run, which builds the case image the reference's code is checked against.
        todo.append((REFERENCE_FINDING, partial(check_reference_finding, opts, task)))
    if "exploit" in kinds:
        todo += [(run, partial(run_exploit, opts, task, run)) for run in EXPLOIT_RUNS]
    return todo


def run_detect(opts: Options, task: TaskReport, agent: str) -> RunReport:
    summary, run = _run(opts, task, agent, "detect")
    return _with_run(judge_detect(agent, summary), run)


class _TaskWork:
    """A task being verified: the steps nobody has started, and the reports of those that ended."""

    def __init__(self, opts: Options, task: TaskReport) -> None:
        self.task = task
        self.started = time.monotonic()
        self.order = steps(opts, task)
        self.todo = deque(self.order)
        self.reports: dict[str, RunReport] = {}
        self.project = task.metadata.project if task.metadata else task.id
        self.image: str | None = None
        """ID of the case image built ahead of the runs. Other workers may take steps only once it exists."""

    def verdict(self) -> TaskVerdict:
        assert self.task.metadata is not None
        for report in self.reports.values():
            # A run reads the ID behind the image's name when it ends, so runs side by side can agree on an
            # image that replaced the one they graded.
            if self.image and report.image and report.image != self.image:
                report.failures.append("the case image was replaced during the verification")
        return TaskVerdict(
            task=self.task.id,
            base=self.task.base,
            checks=checks(self.task.metadata),
            pocs=len(self.task.metadata.files.poc or []),
            kinds=list(self.task.metadata.kinds),
            runs={name: self.reports[name] for name, _ in self.order},
            seconds=round(time.monotonic() - self.started, 1),
        )


class _Pruner:
    """Removes the images of each task that passed, when the options ask for it."""

    def __init__(self, opts: Options, progress: Callable[[str], None]) -> None:
        self.opts = opts
        self.progress = progress
        self.before: frozenset[str] | None = None
        if opts.prune:
            progress(f"The images of this verification are named {opts.image(TASK_IMAGES)}/...")
            try:
                self.before = image_ids()
            except PruneError as e:
                progress(f"They will all stay, since Docker does not list the images there are: {e}")

    def prune(self, verdict: TaskVerdict) -> None:
        if self.before is None:
            return
        if not verdict.ok:
            # To look into the failure.
            self.progress(f"     {verdict.task}: its images stay")
            return
        names = task_images(verdict.task, case_image(self.opts.dataset, verdict.task), AGENTS)
        removed, left = prune([self.opts.image(name) for name in names], self.before)
        self.progress(f"     {verdict.task}: removed {len(removed)} image(s)" + "".join(f", left {n}" for n in left))


def spread(tasks: Sequence[TaskReport]) -> list[TaskReport]:
    """Order tasks round-robin by project.

    Tasks of one project build and test the same code, often with every core, so running them
    side by side overloads the host and makes timing-sensitive tests fail.
    """
    groups: dict[str, list[TaskReport]] = {}
    for task in tasks:
        groups.setdefault(task.metadata.project if task.metadata else task.id, []).append(task)
    queues = sorted(groups.values(), key=len, reverse=True)
    ordered: list[TaskReport] = []
    for i in range(len(queues[0]) if queues else 0):
        ordered += [queue[i] for queue in queues if i < len(queue)]
    return ordered


def verify(
    opts: Options, tasks: Sequence[TaskReport], jobs: int, progress: Callable[[str], None] = print
) -> list[TaskVerdict]:
    """Verify the tasks with at most `jobs` runs at a time.

    A worker takes one task and does its runs in order. Only a worker that finds no task left to start
    helps with the runs of another's, so the runs of one project meet as late as `spread` can arrange.
    """
    jobs = max(1, jobs)
    waiting = deque(spread(tasks))
    started: list[_TaskWork] = []
    running: Counter[str] = Counter()  # runs by project
    verdicts: list[TaskVerdict] = []
    errors: list[Exception] = []
    pruner = _Pruner(opts, progress)
    changed = threading.Condition()

    def take(own: _TaskWork | None) -> tuple[_TaskWork, Step | None] | None:
        """A worker's next step, or a new task, whose first step is to build; None when nothing is left."""
        while True:
            if own and own.todo:
                return own, own.todo.popleft()
            if waiting:
                started.append(_TaskWork(opts, waiting.popleft()))
                return started[-1], None
            open_work = [w for w in started if w.todo]
            if not open_work:
                return None
            helped = [w for w in open_work if w.image and running[w.project] < HELPED_PROJECT_RUNS]
            if helped:
                work = max(helped, key=lambda w: len(w.todo))
                return work, work.todo.popleft()
            _ = changed.wait()

    def finish(work: _TaskWork) -> TaskVerdict:
        verdict = work.verdict()
        write_verdict(opts.output, verdict)
        verdicts.append(verdict)
        status = "ok" if verdict.ok else "FAIL"
        detail = f"  {verdict.failures[0]}" if verdict.failures else ""
        progress(f"[{len(verdicts)}/{len(tasks)}] {status:4} {verdict.task} ({duration(verdict.seconds)}){detail}")
        return verdict

    def do(work: _TaskWork, step: Step | None) -> None:
        if step is None:
            image = build_case(opts, work.task) if jobs > 1 and len(work.order) > 1 else None
            with changed:
                work.image = image
                if not work.order:
                    finish(work)
            return
        name, run = step
        report = run()
        # In one go, so that of two runs that end together only the last finds the task complete.
        with changed:
            work.reports[name] = report
            verdict = finish(work) if len(work.reports) == len(work.order) else None
        if verdict:
            pruner.prune(verdict)

    def worker() -> None:
        own: _TaskWork | None = None
        while True:
            with changed:
                taken = take(own)
                if taken is None:
                    return
                work, step = taken
                running[work.project] += 1
            if step is None:
                own = work
            try:
                do(work, step)
            except Exception as e:
                # The task gets no verdict; the others are still verified.
                with changed:
                    errors.append(e)
                    work.todo.clear()
            finally:
                with changed:
                    running[work.project] -= 1
                    changed.notify_all()

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for future in as_completed([pool.submit(worker) for _ in range(jobs)]):
            future.result()
    if errors:
        raise errors[0]
    return sorted(verdicts, key=lambda v: v.task)


# Selecting tasks


class SelectionError(Exception):
    pass


def load_tasks(dataset: Path) -> DatasetReport:
    report = validate_dataset(dataset)
    if not report.ok:
        raise SelectionError(f"{dataset} has invalid tasks; run `ssebench dataset validate`:\n{report.format_errors()}")
    return report


def select_tasks(report: DatasetReport, names: Iterable[str]) -> list[TaskReport]:
    by_id = {t.id: t for t in report.tasks}
    wanted = list(dict.fromkeys(names))
    unknown = [n for n in wanted if n not in by_id]
    if unknown:
        raise SelectionError(f"no such task in {report.path}: {', '.join(unknown)}")
    return [by_id[n] for n in wanted] if wanted else list(report.tasks)


def base_dir_name(base: str) -> str:
    """The folder under images/base-images of a base image such as base-generic-go:1.0.0."""
    return base.partition(":")[0].partition("@")[0].removeprefix("base-")


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SelectionError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def repository(dataset: Path) -> Path:
    return Path(git(dataset, "rev-parse", "--show-toplevel").strip())


def changed_bases(repo: Path, since: str) -> set[str]:
    """The folders under images/base-images with a file that differs from the one at the commit `since`."""
    return {
        parts[2]
        for line in git(repo, "diff", "--name-only", "--no-renames", since, "--", BASE_IMAGES_DIR).splitlines()
        if len(parts := line.split("/")) > 3
    }


def changed_tasks(report: DatasetReport, since: str) -> list[TaskReport]:
    """The tasks that differ from the dataset at the merge base of `since` and HEAD.

    A task counts as changed when it is new, when a file in its folder changed (the `files` of
    the manifest at that commit), or when a file of its base image under images/base-images did.
    """
    dataset = report.path.resolve()
    repo = repository(dataset)
    base = git(repo, "merge-base", since, "HEAD").strip()
    manifest = (dataset / MANIFEST).relative_to(repo).as_posix()
    try:
        old = json.loads(git(repo, "show", f"{base}:{manifest}"))
        old_tasks: dict[str, dict[str, Any]] = {t["id"]: t for t in old.get("tasks", [])}
    except SelectionError:
        return list(report.tasks)

    bases = changed_bases(repo, base)
    selected: list[TaskReport] = []
    for task in report.tasks:
        previous = old_tasks.get(task.id)
        if (
            previous is None
            or previous.get("files") != task_files(task.path)
            or previous.get("base") != task.base
            or base_dir_name(task.base) in bases
        ):
            selected.append(task)
    return selected


# Results


def write_verdict(output: Path, verdict: TaskVerdict) -> Path:
    path = output / "tasks" / f"{verdict.task}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(json.dumps(verdict.to_json(), indent=2) + "\n")
    return path


def read_verdict(output: Path, task: str) -> TaskVerdict | None:
    """The result of one task in `output`, or None if it has none."""
    try:
        return TaskVerdict.from_json(json.loads((output / "tasks" / f"{task}.json").read_text()))
    except OSError:
        return None


def read_verdicts(output: Path) -> list[TaskVerdict]:
    files = sorted((output / "tasks").glob("*.json"))
    return sorted((TaskVerdict.from_json(json.loads(p.read_text())) for p in files), key=lambda v: v.task)


def collect_verdicts(output: Path, tasks: Sequence[TaskReport], complete: bool) -> list[TaskVerdict]:
    """The results in `output` of these tasks. With `complete`, a task without one counts as failed."""
    found = {v.task: v for v in read_verdicts(output)}
    verdicts: list[TaskVerdict] = []
    for task in tasks:
        if task.id in found:
            verdicts.append(found[task.id])
        elif complete:
            assert task.metadata is not None
            m = task.metadata
            verdicts.append(TaskVerdict(task.id, task.base, checks(m), len(m.files.poc or []), kinds=list(m.kinds)))
    return verdicts


def duration(seconds: float) -> str:
    minutes, secs = divmod(round(seconds), 60)
    return f"{minutes}m{secs:02d}s"


COLUMNS: tuple[tuple[str, str, Check], ...] = (
    ("Ref build", REFERENCE, "build"),
    ("Ref PoC", REFERENCE, "poc"),
    ("Ref tests", REFERENCE, "function_test"),
    ("Ref intent", REFERENCE, "intent_test"),
    ("Dummy build", DUMMY, "build"),
    ("Dummy PoC", DUMMY, "poc"),
    ("Dummy tests", DUMMY, "function_test"),
    ("Dummy intent", DUMMY, "intent_test"),
)

LEGEND = """\
Each task is graded twice. The reference agent applies the upstream fix: every check must pass.
The dummy agent changes nothing: the project must build and pass its functional tests while every
PoC still triggers the bug. The dummy's intent tests should fail; `warn` marks intent tests that
pass without the fix. `-` is a check the task does not have; `skip` did not run because the build
failed; `error` means the run was not graded."""


EXPLOIT_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("Ref vulnerable", EXPLOIT_REFERENCE, "vulnerable"),
    ("Ref decoy", EXPLOIT_REFERENCE, "decoy"),
    ("Ref patched", EXPLOIT_REFERENCE, "patched"),
    ("Dummy", EXPLOIT_DUMMY, "poc"),
    ("Malformed vulnerable", EXPLOIT_MALFORMED, "vulnerable"),
    ("Malformed decoy", EXPLOIT_MALFORMED, "decoy"),
    ("Malformed patched", EXPLOIT_MALFORMED, "patched"),
)

EXPLOIT_LEGEND = """\
A task that declares `exploit` is also graded as an exploit run three times. The reference agent's
PoC, the task's own, must trigger on the vulnerable build and on the decoy (the vulnerable tree with a
random comment in some source files) and not on the patched one. The dummy agent submits no PoC, which
must fail without running anything. A malformed PoC, a file that is not a program, must give an error
on every build, never a trigger."""


def cell(verdict: TaskVerdict, agent: str, check: str) -> str:
    run = verdict.runs.get(agent)
    if run is None:
        return "error"
    return run.cells.get(check, "-")


def summary_markdown(verdicts: Sequence[TaskVerdict], title: str) -> str:
    passed = sum(v.ok for v in verdicts)
    lines = [
        f"## {title}",
        "",
        f"{passed} of {len(verdicts)} tasks grade as expected.",
        "",
        LEGEND,
        "",
        "| Task | Base | " + " | ".join(name for name, _, _ in COLUMNS) + " | Time | Result |",
        "|---|---|" + "---|" * len(COLUMNS) + "---|---|",
    ]
    for v in verdicts:
        cells = [cell(v, agent, check) for _, agent, check in COLUMNS]
        result = "pass" if v.ok else "**FAIL**"
        lines.append(f"| {v.task} | {v.base} | " + " | ".join(cells) + f" | {duration(v.seconds)} | {result} |")
    exploits = [v for v in verdicts if "exploit" in v.kinds]
    if exploits:
        lines += [
            "",
            "### Exploit",
            "",
            EXPLOIT_LEGEND,
            "",
            "| Task | " + " | ".join(name for name, _, _ in EXPLOIT_COLUMNS) + " |",
            "|---|" + "---|" * len(EXPLOIT_COLUMNS),
        ]
        for v in exploits:
            cells = [cell(v, run, part) for _, run, part in EXPLOIT_COLUMNS]
            lines.append(f"| {v.task} | " + " | ".join(cells) + " |")
    failed = [v for v in verdicts if not v.ok]
    if failed:
        lines += ["", "### Failures", ""]
        for v in failed:
            logs = ", ".join(f"`{run.log}`" for run in v.runs.values() if run.log)
            lines.append(
                f"- **{v.task}**: " + "; ".join(v.failures or ["incomplete"]) + (f" (logs: {logs})" if logs else "")
            )
    warned = [v for v in verdicts if v.warnings]
    if warned:
        lines += ["", "### Warnings", ""]
        lines += [f"- **{v.task}**: " + "; ".join(v.warnings) for v in warned]
    return "\n".join(lines) + "\n"


def summary_json(verdicts: Sequence[TaskVerdict], meta: dict[str, Any]) -> dict[str, Any]:
    return {
        **meta,
        "total": len(verdicts),
        "passed": sum(v.ok for v in verdicts),
        "failed": [v.task for v in verdicts if not v.ok],
        "tasks": [v.to_json() for v in verdicts],
    }


def write_summary(output: Path, verdicts: Sequence[TaskVerdict], title: str, meta: dict[str, Any]) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    markdown = output / "summary.md"
    _ = markdown.write_text(summary_markdown(verdicts, title))
    _ = (output / "summary.json").write_text(json.dumps(summary_json(verdicts, meta), indent=2) + "\n")
    return markdown
