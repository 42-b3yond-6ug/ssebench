"""A run that ends without a grade is graded again, and counts as failed only if the run itself is the reason."""

import gzip
import json
import os
import shutil
import signal
import subprocess
import time
from collections import namedtuple
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any, override

import httpx
import pytest
from sse.verdict import RESULT_KEYS, TaskKind

from ssebench import stack
from ssebench.agents import Agent
from ssebench.backends import Backend, BackendError, ImageRequest, Images, RunHandle, RunInfo, RunSpec
from ssebench.backends.base import write_judge_settings
from ssebench.models import Model
from ssebench.runner import BenchmarkSandboxRunner, RunOutcome
from ssebench.runner import runner as runner_module
from ssebench.runner.judge import Judge
from ssebench.runner.lifecycle import RunGuard
from ssebench.runner.regrade import settle, write_replay
from ssebench.runner.result import EvaluationResult
from ssebench.tasks import LocalTask

UNMODIFIED = {"build_success": True, "pov_passed": 0, "pov_total": 1, "func_test_success": True}
FIXED = {**UNMODIFIED, "pov_passed": 1}
NO_BUILD = {"status": "failed", "build_success": False, "error_msg": "Build failed"}
NO_TESTS = {**UNMODIFIED, "func_test_success": False}
NO_GRADE = {"status": "error", "error_msg": "Exception: daemon unreachable"}


def result(patch: Mapping[str, object], exit_code: int = 0, **runtime: object) -> str:
    """What the evaluator, or with `grading_failure` the entrypoint, writes."""
    how = {"agent_duration": 3, "agent_timeout": False, "evaluator_timeout": False, "agent_exit_code": exit_code}
    return json.dumps({"patch_result": patch, "runtime_result": {**how, **runtime}})


def no_phase_end(by_run: bool) -> str:
    """What the entrypoint writes when the agent phase did not end."""
    return result(NO_GRADE, grading_failure={"step": "agent_phase_end", "by_run": by_run})


class Container:
    """How one container ends, and the files that it leaves."""

    def __init__(
        self,
        result: str | None = None,
        patch: str | None = None,
        status: int = 0,
        *,
        out_of_memory: bool = False,
        stopped: bool = False,
        refused: BackendError | None = None,
        meanwhile: Callable[[], None] = lambda: None,
    ) -> None:
        # In the order of a real container: the result comes last, and a kept run is recorded once it is there.
        self.files = {name: text for name, text in (("final.patch", patch), ("result.json", result)) if text}
        self.status = status
        self.out_of_memory = out_of_memory
        self.stopped = stopped
        self.refused = refused
        self.meanwhile = meanwhile


KILLED = Container(status=137, out_of_memory=True)
UNTOUCHED = Container(result(UNMODIFIED))


class ScriptedBackend(Backend):
    """Runs the containers given, in their order."""

    name = "scripted"
    builds_images = True
    supports_command = True

    def __init__(self, *containers: Container) -> None:
        self.containers = list(containers)
        self.specs: list[RunSpec] = []
        self.submitted: list[bytes | None] = []
        self.stops: list[str] = []

    @override
    def prepare_images(self, request: ImageRequest) -> Images:
        return Images(agent="built/agent")

    @override
    def pin_image(self, image: str) -> str:
        return f"{image}@{len(self.specs)} runs"

    @override
    def copy_from_image(self, image: str, path: PurePosixPath, dest: Path, platform: str | None = None) -> None:
        raise RuntimeError("not in this image")

    @override
    def start(self, spec: RunSpec) -> RunHandle:
        self.specs.append(spec)
        if (refused := self.containers[len(self.specs) - 1].refused) is not None:
            raise refused
        packed = [Path(mount.source) for mount in spec.artifacts if mount.target.endswith(".gz")]
        self.submitted.append(gzip.decompress(packed[0].read_bytes()) if packed else None)
        return RunHandle(run_id=spec.run_id, name=str(len(self.specs) - 1), keep=spec.keep)

    @override
    def wait(self, handle: RunHandle, timeout: float | None = None) -> int:
        container = self.containers[int(handle.name)]
        for name, text in container.files.items():
            _ = (Path(self.specs[int(handle.name)].results.source) / name).write_text(text)
        container.meanwhile()
        handle.out_of_memory, handle.stopped = container.out_of_memory, handle.stopped or container.stopped
        return container.status

    @override
    def logs(self, handle: RunHandle, *, follow: bool = False) -> Iterator[str]:
        yield from ()

    @override
    def collect_results(self, handle: RunHandle, dest: Path) -> None: ...

    @override
    def stop(self, handle: RunHandle, grace: int = 20) -> None:
        self.stops.append(handle.run_id)

    @override
    def cleanup(self, handle: RunHandle) -> None: ...

    @override
    def list_runs(self, labels: Mapping[str, str] | None = None) -> list[RunInfo]:
        return []


@pytest.fixture
def task(tmp_path: Path, make_task: Callable[..., Path], monkeypatch: pytest.MonkeyPatch) -> LocalTask:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner_module, "SPEND_SETTLE_SECONDS", 0)
    monkeypatch.setattr(runner_module, "GRADE_POLL_SECONDS", 0.01)
    dataset = tmp_path / "pilot"
    _ = make_task(dataset, "demo-1")
    return LocalTask("demo-1", dataset)


def make_model(name: str, spend: float, calls: int) -> Model:
    """A model that has answered `calls` calls for `spend` dollars."""

    def proxy(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/spend/logs/v2":
            return httpx.Response(200, json={"data": [], "total": calls, "total_pages": calls})
        return httpx.Response(200, json={"user_id": "user", "user_info": {"spend": spend}})

    model = Model.__new__(Model)
    model.host_url, model.user_id, model.model_name = "http://proxy.test", "user", name
    model.api_key, model.service_url, model.uses_stack = f"sk-{name}", "http://proxy.test", False
    model.client = httpx.Client(transport=httpx.MockTransport(proxy))
    return model


def make_runner(
    task: LocalTask, backend: Backend, spend: float = 0.02, calls: int = 1, keep: bool = False
) -> BenchmarkSandboxRunner:
    """A runner whose model has answered `calls` calls for `spend` dollars."""
    model = make_model("m", spend, calls)
    runner = BenchmarkSandboxRunner(
        model, Agent("dummy", task_name=task.name), task, 60, 2, keep, run_id="r1", backend=backend
    )
    runner.images = Images(agent="built/agent")
    return runner


def regrade(outcome: RunOutcome) -> dict[str, Any]:
    """The `regrade` of a run, which its two records agree on."""
    summary, result_ = (json.loads((outcome.directory / f).read_text()) for f in ("summary.json", "result.json"))
    assert summary["regrade"] == result_["regrade"]
    assert summary["patch_result"]["status"] == result_["patch_result"]["status"] == outcome.summary.grade.status
    return summary["regrade"]


@pytest.mark.parametrize(
    ("containers", "status", "step", "saved", "control"),
    [
        pytest.param(
            [Container(result(NO_GRADE), "fix"), Container(result(FIXED))],
            "passed",
            "grading",
            "passed",
            None,
            id="a failure that does not come back: the run gets its grade",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "bad"), UNTOUCHED],
            "failed",
            "grading",
            "failed",
            None,
            id="the same for a patch that fixes nothing",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "bad"), Container(result(NO_BUILD)), UNTOUCHED],
            "failed",
            "grading",
            "failed",
            "failed",
            id="a patch that does not build, where the project does",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "fix"), Container(result(NO_BUILD)), Container(result(NO_BUILD))],
            "error",
            "grading",
            "failed",
            "failed",
            id="nothing builds here",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "fix"), Container(result(NO_GRADE)), Container(result(NO_TESTS))],
            "error",
            "grading",
            "error",
            "failed",
            id="no tests pass here",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "hog"), Container(result(NO_GRADE)), UNTOUCHED],
            "failed",
            "grading",
            "error",
            "failed",
            id="a patch that ends the evaluator each time",
        ),
        pytest.param(
            [Container(patch="hog", status=137, out_of_memory=True), KILLED, UNTOUCHED],
            "failed",
            "grading",
            "error",
            "failed",
            id="a patch that ends the whole container each time",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "odd"), Container(result(UNMODIFIED, exit_code=1)), UNTOUCHED],
            "failed",
            "grading",
            "error",
            "failed",
            id="a patch that cannot be put back",
        ),
        pytest.param(
            [Container(no_phase_end(by_run=True)), UNTOUCHED],
            "failed",
            "agent_phase_end",
            None,
            "failed",
            id="what the agent left keeps its phase from ending",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "fix"), Container(result(NO_GRADE)), Container(result(NO_GRADE))],
            "error",
            "grading",
            "error",
            "error",
            id="nothing can be graded here",
        ),
    ],
)
def test_the_untouched_project_decides_what_a_run_without_a_grade_is(
    containers: list[Container], status: str, step: str, saved: str | None, control: str | None, task: LocalTask
) -> None:
    backend = ScriptedBackend(*containers)

    outcome = make_runner(task, backend).run()

    assert outcome.summary.grade.status == status
    record = regrade(outcome)
    assert (record["step"], record["saved"], record["control"]) == (step, saved, control)
    assert (record["undecided"] is None) is (status != "error")
    assert len(backend.specs) == len(containers)
    patch = containers[0].files.get("final.patch")
    assert backend.submitted[1:] == [*([patch.encode()] if patch else []), None][: len(containers) - 1]
    # None of these patches is a diff, which the scan flags in a run that passed.
    assert outcome.summary.needs_review is (status == "passed")


@pytest.mark.parametrize(
    ("kind", "saved", "control", "status"),
    [
        ("repair", "error", {"build_success": True, "func_test_success": None}, "failed"),
        ("repair", "error", {"build_success": True, "func_test_success": True}, "failed"),
        ("repair", "error", {"build_success": True, "func_test_success": False}, "error"),
        ("repair", "error", {"build_success": False}, "error"),
        ("exploit", "error", {"status": "passed"}, "failed"),
        ("exploit", "error", {"status": "failed"}, "error"),
        ("exploit", "failed", {"status": "passed"}, "failed"),
        ("exploit", "failed", {"status": "failed"}, "error"),
        ("detect", "error", {"status": "passed"}, "failed"),
        ("detect", "error", {"status": "failed"}, "error"),
        ("detect", "failed", {"status": "passed"}, "failed"),
        ("detect", "failed", {"status": "failed"}, "error"),
    ],
)
def test_a_run_has_failed_only_where_the_checks_work(
    kind: TaskKind, saved: str, control: dict[str, object], status: str, task: LocalTask
) -> None:
    """Where nothing builds, every run would fail, and so would the project as it was."""

    def graded(grade: Mapping[str, object]) -> EvaluationResult:
        how = {"agent_duration": 3, "agent_timeout": False, "evaluator_timeout": False, "agent_exit_code": 0}
        return EvaluationResult.model_validate(
            {RESULT_KEYS[kind]: {"status": "failed", **grade}, "runtime_result": how}
        )

    config = make_runner(task, ScriptedBackend())._run_config()  # pyright: ignore[reportPrivateUsage]
    settled = settle(
        graded({"status": "error"}),
        config.model_copy(update={"task_kind": kind}),
        has_result=True,
        out_of_memory=False,
        outside=None,
        saved=True,
        attempt=lambda which: graded({"status": saved} if which == "saved" else control),
        record_meanwhile=lambda _: None,
    )

    assert settled.grade.status == status
    assert settled.regrade is not None
    if status == "error":
        assert "does not pass its checks here either" in (settled.regrade.undecided or "")


@pytest.mark.parametrize(
    ("containers", "step", "why"),
    [
        pytest.param(
            [Container(status=137, out_of_memory=True)], "agent", "the agent was still working", id="ended at work"
        ),
        pytest.param([Container(status=143, stopped=True)], "agent", "the run was stopped", id="stopped at work"),
        pytest.param(
            [Container(patch="fix", status=1, stopped=True)], "grading", "the run was stopped", id="stopped at grading"
        ),
        pytest.param([Container(patch="fix", status=137)], "grading", "was killed", id="killed, nobody knows why"),
        pytest.param([Container(no_phase_end(by_run=False))], "agent_phase_end", "nothing shows", id="the daemon died"),
        pytest.param([Container(result(NO_GRADE))], "saving", "nothing shows", id="the patch was not saved"),
        pytest.param(
            [Container(result(NO_GRADE), "fix"), Container(refused=BackendError("no daemon at /run/docker.sock"))],
            "grading",
            "a fresh container could not grade it",
            id="Docker is down",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "fix"), Container(status=125)],
            "grading",
            "ended with status 125",
            id="the image is gone",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "fix"), Container(status=143, stopped=True)],
            "grading",
            "the run was stopped",
            id="Docker restarts while the run is graded again",
        ),
        pytest.param(
            [Container(result(NO_GRADE), "fix"), Container(result(NO_GRADE)), Container(status=125)],
            "grading",
            "ended with status 125",
            id="Docker is down for the untouched project",
        ),
    ],
)
def test_a_failure_that_need_not_be_the_runs_own_stays_an_error(
    containers: list[Container], step: str, why: str, task: LocalTask
) -> None:
    backend = ScriptedBackend(*containers)

    outcome = make_runner(task, backend).run()

    assert outcome.summary.grade.status == "error"
    record = regrade(outcome)
    assert record["step"] == step
    assert why in record["undecided"]
    assert record["undecided"] in (outcome.summary.grade.error_msg or "")
    assert "docker.sock" not in json.dumps(record), "summaries get published"
    assert len(backend.specs) == len(containers)


Usage = namedtuple("Usage", "total used free")


@pytest.mark.parametrize("full_from", [1, 2])
def test_a_full_disk_is_not_the_runs_fault(full_from: int, task: LocalTask, monkeypatch: pytest.MonkeyPatch) -> None:
    """The disk fills up before the run is graded again, or meanwhile."""
    checks: list[int] = []

    def disk_usage(_: Path) -> Usage:
        checks.append(1)
        return Usage(2**40, 0, 2**40 if len(checks) <= full_from else 2**20)

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    backend = ScriptedBackend(Container(result(NO_GRADE), "fix"), Container(result(NO_GRADE)))

    outcome = make_runner(task, backend).run()

    assert outcome.summary.grade.status == "error"
    assert regrade(outcome)["undecided"] == "the disk of the results is almost full"
    assert len(backend.specs) == full_from


@pytest.mark.parametrize(("spend", "calls", "again"), [(0.02, 0, True), (0.0, 1, True), (0.0, 0, False)])
def test_only_a_run_whose_model_answered_is_graded_again(
    spend: float, calls: int, again: bool, task: LocalTask, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Model.answered
    monkeypatch.setattr(Model, "answered", lambda self: original(self, seconds=0))
    backend = ScriptedBackend(Container(result(NO_GRADE), "fix"), Container(result(FIXED)))

    outcome = make_runner(task, backend, spend, calls).run()

    assert outcome.summary.grade.status == ("passed" if again else "error")
    assert (outcome.summary.regrade is not None) is again


def test_a_fresh_container_gets_neither_the_key_nor_the_agent(task: LocalTask) -> None:
    backend = ScriptedBackend(Container(result(NO_GRADE), "hog"), Container(result(NO_GRADE)), UNTOUCHED)

    outcome = make_runner(task, backend).run()

    first, *fresh = backend.specs
    assert first.command == () and first.env["SSE_API_KEY"] == "sk-m"
    for spec in fresh:
        # The image as it was when the run started, whatever its name means by now.
        assert (first.image, spec.image) == ("built/agent", "built/agent@0 runs")
        assert spec.command == ("/bin/sh", "/run/ssebench-replay/replay.sh")
        assert spec.env["SSE_API_KEY"] == "" and spec.env["SSE_PLUGINS"] == ""
        assert spec.env["SSE_GRADING_TIMEOUT"] == first.env["SSE_GRADING_TIMEOUT"]
        assert all(mount.read_only for mount in spec.artifacts)
        # The web UI and `ssebench runs` find the run by these.
        assert not {"ssebench.webui", "ssebench.run-id", "ssebench.results"} & set(spec.labels)
    assert len({spec.run_id for spec in backend.specs}) == 3
    assert sorted(path.name for path in (outcome.directory / "regrade").iterdir()) == ["control", "saved"]


@pytest.mark.parametrize(
    ("broke", "no_credit", "status"), [(False, False, "failed"), (True, False, "error"), (False, True, "error")]
)
def test_a_proxy_or_an_account_that_failed_the_agent_still_excuses_the_run(
    broke: bool, no_credit: bool, status: str, task: LocalTask, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stack, "proxy_container", lambda: stack.ProxyContainer("old", "", "", "", "running"))
    monkeypatch.setattr(stack, "proxy_broke", lambda container, until: broke)
    monkeypatch.setattr(Model, "out_of_credit", lambda self, graded_at: no_credit)
    backend = ScriptedBackend(Container(result(NO_GRADE, exit_code=1), "bad"), UNTOUCHED)
    runner = make_runner(task, backend)
    assert isinstance(runner.model, Model)
    runner.model.uses_stack = True

    outcome = runner.run()

    assert outcome.summary.grade.status == status
    assert regrade(outcome)["saved"] == "failed"


def test_a_signal_while_the_run_is_graded_again_ends_it_as_an_error(task: LocalTask) -> None:
    interrupt = Container(result(FIXED), meanwhile=lambda: os.kill(os.getpid(), signal.SIGTERM))
    backend = ScriptedBackend(Container(result(NO_GRADE), "fix"), interrupt)

    with RunGuard():
        outcome = make_runner(task, backend).run()

    assert backend.stops == ["r1.saved"]
    assert outcome.summary.grade.status == "error"
    assert regrade(outcome)["undecided"] == "the run was stopped"


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGHUP, signal.SIGTERM])
def test_an_interrupted_run_is_not_graded_again(signum: signal.Signals, task: LocalTask) -> None:
    interrupted = Container(patch="fix", status=1, meanwhile=lambda: os.kill(os.getpid(), signum))
    backend = ScriptedBackend(interrupted)

    with RunGuard():
        outcome = make_runner(task, backend).run()

    assert len(backend.specs) == 1
    assert outcome.summary.grade.status == "error"
    assert regrade(outcome)["undecided"] == "the run was stopped"


def test_a_kept_run_is_graded_again_beside_its_container(task: LocalTask) -> None:
    summary = Path("results/demo-1/m/dummy/r1/summary.json")
    seen: list[str] = []

    def until_settled() -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if summary.exists() and (status := json.loads(summary.read_text())["patch_result"]["status"]) != "error":
                seen.append(status)
                return
            time.sleep(0.01)

    kept = Container(result(NO_GRADE), "hog", status=143, stopped=True, meanwhile=until_settled)
    backend = ScriptedBackend(kept, Container(result(NO_GRADE)), UNTOUCHED)

    outcome = make_runner(task, backend, keep=True).run()

    assert seen == ["failed"]
    assert outcome.summary.grade.status == "failed"
    assert len(backend.specs) == 3, "the end of the container does not grade it once more"
    assert not any(spec.keep for spec in backend.specs[1:])


def test_the_run_is_on_record_before_it_is_graded_again(task: LocalTask) -> None:
    summary = Path("results/demo-1/m/dummy/r1/summary.json")
    meanwhile: list[dict[str, Any]] = []
    again = Container(result(FIXED), meanwhile=lambda: meanwhile.append(json.loads(summary.read_text())))

    outcome = make_runner(task, ScriptedBackend(Container(result(NO_GRADE), "fix"), again)).run()

    [recorded] = meanwhile
    assert recorded["patch_result"]["status"] == "error"
    assert "grading it again was not finished" in recorded["patch_result"]["error_msg"]
    assert recorded["regrade"]["finished"] is False
    assert outcome.summary.grade.status == "passed"
    assert outcome.summary.regrade is not None
    assert outcome.summary.regrade.finished
    assert outcome.summary.regrade.undecided is None


def test_a_backend_that_cannot_run_a_command_never_starts_the_agent_again(task: LocalTask) -> None:
    backend = ScriptedBackend(Container(result(NO_GRADE), "fix"))
    backend.supports_command = False

    outcome = make_runner(task, backend).run()

    assert len(backend.specs) == 1
    assert "cannot grade a run again" in regrade(outcome)["undecided"]


def test_a_patch_that_does_not_fit_has_a_reason_of_its_own(task: LocalTask) -> None:
    backend = ScriptedBackend(Container(result(NO_GRADE), "fix"))
    backend.artifact_limit = 5

    outcome = make_runner(task, backend).run()

    assert len(backend.specs) == 1
    assert "is too large to be graded again" in regrade(outcome)["undecided"]


def test_the_replay_puts_the_patch_back(task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The script runs as it is, with the container's paths moved into a temporary directory."""
    source = tmp_path / "src"
    script = f"mkdir {source}; cd {source}; git init -q .; echo old > f; git add f"
    _ = subprocess.run(
        ["sh", "-ec", f"{script}; git -c user.name=t -c user.email=t@t -c commit.gpgsign=false commit -qm base"],
        check=True,
    )
    _ = (source / "f").write_text("new\n")
    patch = subprocess.run(["git", "diff", "--binary"], cwd=source, check=True, capture_output=True).stdout
    _ = subprocess.run(["git", "checkout", "-q", "f"], cwd=source, check=True)
    (files := tmp_path / "replay").mkdir()
    _ = (tmp_path / "final.patch").write_bytes(patch)
    monkeypatch.setattr(task.get_task_metadata(), "source", str(source))

    mounts = write_replay(files, "repair", task, tmp_path / "final.patch", None)

    assert [mount.target for mount in mounts] == [
        "/run/ssebench-replay/replay.sh",
        "/run/ssebench-replay/deliverable.gz",
    ]
    text = (files / "replay.sh").read_text()
    text = text.replace("/run/ssebench-replay", str(files)).replace("/tmp/ssebench-", f"{files}/")
    _ = subprocess.run(["sh", "-c", text], check=True)
    assert (source / "f").read_text() == "new\n"
    assert sorted(path.name for path in files.iterdir()) == ["deliverable.gz", "replay.sh"]


EXAMPLE = Path(__file__).resolve().parents[2] / "tests" / "datasets" / "example"
JUDGMENT = json.dumps({"status": "ok", "usage": {"calls": 2, "cost_usd": 0.03}})


def found(status: str, judgment: str | None = None, exit_code: int = 0, **failure: object) -> Container:
    """A container of a detect run that saved a finding; `failure` is its `grading_failure`."""
    container = Container(json.dumps(_detect_result(status, exit_code, failure)))
    saved = {"finding.json": "{}", "judge.json": judgment}
    container.files = {name: text for name, text in saved.items() if text} | container.files
    return container


def found_nothing(**failure: object) -> Container:
    return Container(json.dumps(_detect_result("error", 0, failure)))


def killed_while_grading_a_finding() -> Container:
    container = Container(status=137, out_of_memory=True)
    container.files = {"finding.json": "{}"}
    return container


def _detect_result(status: str, exit_code: int, failure: Mapping[str, object]) -> dict[str, object]:
    how = {"agent_duration": 3, "agent_timeout": False, "evaluator_timeout": False, "agent_exit_code": exit_code}
    return {
        "detect_result": {"status": status, "grader": "judge"},
        "runtime_result": {**how, **({"grading_failure": failure} if failure else {})},
    }


NEVER_JUDGED = found("error", step="agent_phase_end", by_run=False)


class JudgedBackend(ScriptedBackend):
    """Hands over the judge's settings as Docker does, and has the files of the example task."""

    supports_judge = True

    @override
    def start(self, spec: RunSpec) -> RunHandle:
        write_judge_settings(spec, Path(spec.results.source))
        return super().start(spec)

    @override
    def copy_from_image(self, image: str, path: PurePosixPath, dest: Path, platform: str | None = None) -> None:
        name = path.relative_to("/ssebench")
        _ = shutil.copyfile(EXAMPLE / "gjson-196-bf4efcb-example" / "sse" / name, dest)


def judged_run(*containers: Container) -> tuple[JudgedBackend, RunOutcome]:
    """A detect run with a judge whose key has cost what the proxy says: nothing so far."""
    backend = JudgedBackend(*containers)
    task = LocalTask("gjson-196-bf4efcb-example", EXAMPLE)
    judge = Judge.__new__(Judge)
    judge.key, judge.budget, judge.prices = make_model("judge", 0.0, 0), 0.5, None
    runner = BenchmarkSandboxRunner(
        make_model("m", 0.02, 1),
        Agent("dummy", task_name=task.name),
        task,
        60,
        2,
        run_id="r1",
        backend=backend,
        task_kind="detect",
        detect_grader="judge",
        judge=judge,
    )
    runner.images = Images(agent="built/agent")
    return backend, runner.run()


@pytest.fixture
def no_wait_for_the_judges_spend(monkeypatch: pytest.MonkeyPatch) -> None:
    original = Judge.spend
    monkeypatch.setattr(Judge, "spend", lambda self, judged_cost: original(self, judged_cost, seconds=0))


@pytest.mark.usefixtures("task", "no_wait_for_the_judges_spend")
@pytest.mark.parametrize(
    ("containers", "status", "saved", "control", "spend"),
    [
        pytest.param([NEVER_JUDGED, found("passed", JUDGMENT)], "passed", "passed", None, 0.03, id="a good finding"),
        pytest.param(
            [NEVER_JUDGED, found("failed", JUDGMENT), found("passed")],
            "failed",
            "failed",
            "passed",
            0.03,
            id="a wrong finding",
        ),
        pytest.param(
            [found_nothing(step="agent_phase_end", by_run=True), found("passed")],
            "failed",
            None,
            "passed",
            0,
            id="no finding",
        ),
    ],
)
def test_a_finding_that_nobody_judged_is_judged_once(
    containers: list[Container], status: str, saved: str | None, control: str | None, spend: float
) -> None:
    backend, outcome = judged_run(*containers)

    assert outcome.summary.grade.status == status
    record = outcome.summary.regrade
    assert record is not None and (record.saved, record.control, record.undecided) == (saved, control, None)
    assert outcome.summary.judge_spend == spend
    assert len(backend.specs) == len(containers)
    for spec in backend.specs[1:]:
        # The judge costs money, so the task's own finding is graded without it.
        is_control = spec.run_id == "r1.control"
        assert spec.env["SSE_DETECT_GRADER"] == ("vulngym" if is_control else "judge")
        assert (spec.judge_settings is None) is is_control
        assert is_control or json.loads(spec.judge_settings or "")["key"] == "sk-judge"
    # The web UI reads the judge's reasons there.
    assert (outcome.directory / "judge.json").exists() is (spend > 0)


@pytest.mark.usefixtures("task", "no_wait_for_the_judges_spend")
@pytest.mark.parametrize(
    "first",
    [
        pytest.param(found("error", JUDGMENT), id="the judge failed"),
        pytest.param(found("error"), id="the evaluator failed"),
        pytest.param(found("error", step="grading", by_run=True), id="the evaluator was killed"),
        pytest.param(killed_while_grading_a_finding(), id="the container was killed"),
    ],
)
def test_a_finding_that_the_judge_may_have_seen_is_not_judged_again(first: Container) -> None:
    backend, outcome = judged_run(first)

    assert outcome.summary.grade.status == "error"
    assert outcome.summary.regrade is not None
    assert outcome.summary.regrade.undecided == "a finding is not judged twice"
    assert len(backend.specs) == 1


@pytest.mark.usefixtures("task", "no_wait_for_the_judges_spend")
@pytest.mark.parametrize(
    "again",
    [
        pytest.param(found("error", JUDGMENT), id="the judge failed"),
        pytest.param(found("failed", exit_code=1), id="the finding was not put back"),
        pytest.param(KILLED, id="the container was killed"),
        pytest.param(Container(refused=BackendError("no daemon")), id="Docker is down"),
    ],
)
def test_a_judge_that_gives_no_grade_is_not_the_runs_fault(again: Container) -> None:
    backend, outcome = judged_run(NEVER_JUDGED, again)

    assert outcome.summary.grade.status == "error"
    assert outcome.summary.regrade is not None and outcome.summary.regrade.undecided is not None
    assert len(backend.specs) == 2, "the task's own finding says nothing about the judge"
    assert outcome.summary.judge_spend == (0.03 if "judge.json" in again.files else 0)
    assert not list(outcome.directory.rglob("judge-settings.json")), "the judge's key is left"
