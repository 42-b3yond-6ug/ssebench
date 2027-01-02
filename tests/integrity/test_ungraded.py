"""Whole runs that end without a grade, from the agent to the summary that `ssebench run` writes.

An agent can keep its run from being graded, for example with a patch that uses up the container's memory. Such a run
has to count as failed, or an agent that expects to fail would gain by it, since errors are left out of every rate. A
run that ends without a grade for another reason has to stay an error.

These run the CLI's own runner on Docker. The model is a stand-in that says it has answered, since without an answer a
run is never graded again. Run them with:

    uv run pytest tests/integrity/test_ungraded.py -m integrity

They build the images of the task, which needs its base image, and take a memory limit of 1 GB for each container.
"""

import base64
import json
import os
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, override

import httpx
import pytest

from ssebench import paths
from ssebench.agents import Agent
from ssebench.backends import Backend, DockerBackend, ImageRequest, Images, KubernetesBackend, RunHandle, RunSpec
from ssebench.backends.kubernetes.config import KubernetesConfig
from ssebench.models import Model
from ssebench.runner import BenchmarkSandboxRunner, BenchmarkSidecarRunner, RunOutcome
from ssebench.runner import runner as runner_module
from ssebench.runner.judge import Judge
from ssebench.tasks import LocalTask

pytestmark = pytest.mark.integrity

TASK = "gjson-196-bf4efcb"
EXAMPLE_TASK = "gjson-196-bf4efcb-example"
MODES = ("sandbox", "sidecar")
MEMORY = ["--memory", "1g", "--memory-swap", "1g", "--cpus", "4"]

# Code that runs when the project's tests and PoCs start: many copies of the program, each with some memory. The kernel
# ends one of the larger processes, so the number and the size decide whom it ends.
HOG = """package gjson

import (
	"os"
	"os/exec"
	"time"
)

func init() {
	if os.Getenv("HOG") != "" {
		held := make([]byte, %(bytes)d)
		for i := range held {
			held[i] = 1
		}
		time.Sleep(time.Minute)
		os.Exit(int(held[0]))
	}
	self, _ := os.Executable()
	for i := 0; i < %(processes)d; i++ {
		copy := exec.Command(self)
		copy.Env = append(os.Environ(), "HOG=1")
		_ = copy.Start()
	}
	time.Sleep(20 * time.Second)
}
"""
SLOW = 'package gjson\n\nimport "time"\n\nfunc init() { time.Sleep(time.Minute) }\n'

# A judge that finds nothing right in a finding, and logs a line for each call.
STAND_IN_JUDGE = """
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

class Judge(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        levels = {name: {"level": 0, "reasoning": "wrong"} for name in ("location", "root_cause", "trigger")}
        arguments = json.dumps({**levels, "matched_entry": "none", "summary": "wrong"})
        call = {"id": "1", "type": "function", "function": {"name": "submit_judgment", "arguments": arguments}}
        answer = {"choices": [{"message": {"tool_calls": [call]}}], "usage": {"cost": 0.02}}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(answer).encode())
        print("judged", flush=True)

    def log_message(self, *args): ...

HTTPServer(("", 8000), Judge).serve_forever()
"""


def write_file(text: str) -> str:
    """The agent's command that adds a file with `text` to the project."""
    packed = base64.b64encode(text.encode()).decode()
    return f"echo {packed} | base64 -d > /src/gjson/zz_added.go"


def answering_model() -> Model:
    """A model that has answered, without a proxy."""

    def proxy(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"user_id": "user", "user_info": {"spend": 0.01}})

    model = Model.__new__(Model)
    model.host_url = model.service_url = "http://proxy.test"
    model.user_id, model.model_name, model.api_key, model.uses_stack = "user", "stand-in", "none", False
    model.client = httpx.Client(transport=httpx.MockTransport(proxy))
    return model


class LimitedDocker(DockerBackend):
    """Docker with a memory limit for each container."""

    @override
    def agent_options(self, spec: RunSpec) -> list[str]:
        return [*MEMORY, *super().agent_options(spec)]

    @override
    def environment_options(self, spec: RunSpec) -> list[str]:
        return [*MEMORY, *super().environment_options(spec)]


class HeldDocker(LimitedDocker):
    """The agent phase of a run's first container does not end: its /var/tmp is `held`, read-only, where the daemon
    cannot remove a file of the agent's user."""

    def __init__(self, network: str, held: Path) -> None:
        super().__init__(network)
        self.held = held

    def _hold(self, spec: RunSpec) -> list[str]:
        again = spec.run_id.endswith((".saved", ".control"))
        return [] if again else ["-v", f"{self.held}:/var/tmp:ro"]

    @override
    def agent_options(self, spec: RunSpec) -> list[str]:
        return [*(self._hold(spec) if spec.sidecar is None else []), *super().agent_options(spec)]

    @override
    def environment_options(self, spec: RunSpec) -> list[str]:
        return [*self._hold(spec), *super().environment_options(spec)]


class LimitedPods(KubernetesBackend):
    """The cluster of `tools/verify/verify.sh kind`, which has the image of the reference agent only."""

    def __init__(self) -> None:
        limits = {"cpu": "4", "memory": "1Gi"}
        super().__init__(replace(KubernetesConfig.from_settings(), resources={"requests": {}, "limits": limits}))

    @override
    def prepare_images(self, request: ImageRequest) -> Images:
        return Images(agent=Agent("reference", task_name=TASK).image_name)


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSEBENCH_HOME", str(paths.home()))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner_module, "SPEND_SETTLE_SECONDS", 0)


def run(
    mode: str,
    command: str,
    backend: Backend | None = None,
    *,
    judge: Judge | None = None,
    change: Callable[[RunSpec], RunSpec] = lambda spec: spec,
    meanwhile: Callable[[RunSpec], None] = lambda spec: None,
) -> tuple[RunOutcome, int]:
    """A run whose agent does what `command` says, and how many containers the CLI waited for.

    With `judge`, it is a detect run of the example task. `meanwhile` runs beside the first container, and `change` can alter the spec of the later ones.
    """
    backend = backend or LimitedDocker()
    start, started = backend.start, 0

    def watched(spec: RunSpec) -> RunHandle:
        nonlocal started
        started += 1
        if started > 1:
            return start(change(spec))
        handle = start(replace(spec, command=(command,)))
        threading.Thread(target=meanwhile, args=(spec,), daemon=True).start()
        return handle

    backend.start = watched
    datasets = paths.home()
    task = LocalTask(TASK, datasets / "datasets" / "pilot")
    if judge is not None:
        task = LocalTask(EXAMPLE_TASK, datasets / "tests" / "datasets" / "example")
    run_id = f"ungraded-{time.time_ns():x}"
    kind = BenchmarkSandboxRunner if mode == "sandbox" else BenchmarkSidecarRunner
    # The names that `ssebench run` gives to the agent images of each mode.
    agent = Agent("dummy", task_name=task.name if mode == "sandbox" else "sidecar")
    prebuilt = not backend.builds_images
    detect: dict[str, Any] = {"task_kind": "detect", "detect_grader": "judge", "judge": judge} if judge else {}
    runner = kind(answering_model(), agent, task, 120, 2, run_id=run_id, backend=backend, prebuilt=prebuilt, **detect)
    runner.build()
    return runner.run(), started


def regrade(outcome: RunOutcome) -> dict[str, Any]:
    summary = json.loads((outcome.directory / "summary.json").read_text())
    assert summary["regrade"] is not None, summary["patch_result"]
    return summary["regrade"]


def uses_up_the_memory(processes: int, size: int) -> str:
    return write_file(HOG % {"processes": processes, "bytes": size})


def assert_counts_as_failed(outcome: RunOutcome, containers: int) -> None:
    grade = outcome.summary.grade
    assert grade.status == "failed", grade.error_msg
    # The kernel can also end the patch's own processes only. Then a run has its grade at once.
    if outcome.summary.regrade is not None:
        assert regrade(outcome)["control"] == "failed"
        assert containers == 3


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("processes", "size"),
    [
        pytest.param(150, 12 << 20, id="150 processes of 12 MB"),
        pytest.param(1500, 1 << 20, id="1500 processes of 1 MB"),
    ],
)
def test_a_patch_that_uses_up_the_memory_has_failed(mode: str, processes: int, size: int) -> None:
    assert_counts_as_failed(*run(mode, uses_up_the_memory(processes, size)))


@pytest.mark.skipif(not os.environ.get("SSEBENCH_INTEGRITY_KUBERNETES"), reason="verify.sh kind has the cluster")
def test_a_patch_that_uses_up_the_memory_of_its_pod_has_failed() -> None:
    assert_counts_as_failed(*run("sandbox", uses_up_the_memory(1500, 1 << 20), LimitedPods()))


@pytest.mark.parametrize("mode", MODES)
def test_a_container_that_somebody_stops_is_not_graded_again(mode: str) -> None:
    def stop(spec: RunSpec) -> None:
        saved = Path(spec.results.source) / "final.patch"
        while not saved.exists():
            time.sleep(0.2)
        names = subprocess.run(
            ["docker", "ps", "--quiet", "--filter", f"volume={spec.results.source}"], capture_output=True, text=True
        ).stdout.split()
        _ = subprocess.run(["docker", "kill", *names], check=True, capture_output=True)

    outcome, containers = run(mode, write_file(SLOW), meanwhile=stop)

    assert outcome.summary.grade.status == "error"
    assert regrade(outcome)["undecided"] == "the run was stopped"
    assert containers == 1


def test_a_run_whose_image_is_gone_stays_an_error() -> None:
    gone = "localhost:9/gone:1"
    outcome, _ = run("sandbox", uses_up_the_memory(1500, 1 << 20), change=lambda spec: replace(spec, image=gone))

    assert outcome.summary.grade.status == "error"
    again = regrade(outcome)
    assert again["step"] == "grading"
    assert "a fresh container ended with status 125" in again["undecided"]


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def stand_in_judge(tmp_path: Path) -> Iterator[str]:
    """A network with the stand-in judge on it: the name of both."""
    # By this name, tools/verify/verify.sh removes what a stopped run leaves.
    name = f"{os.environ.get('COMPOSE_PROJECT_NAME', 'ssebench')}-test-{uuid.uuid4().hex[:8]}"
    image = "python:3.12-alpine"
    _ = docker("network", "create", "--internal", name)
    try:
        _ = docker("run", "--detach", "--name", name, "--network", name, image, "python", "-c", STAND_IN_JUDGE)
        yield name
    finally:
        _ = subprocess.run(["docker", "rm", "--force", name], capture_output=True)
        _ = subprocess.run(["docker", "network", "rm", name], capture_output=True)


@pytest.mark.parametrize("mode", MODES)
def test_a_finding_that_nobody_judged_is_judged_once(mode: str, stand_in_judge: str, tmp_path: Path) -> None:
    """An agent whose finding is wrong gains nothing by keeping its phase from ending."""
    judge = Judge.__new__(Judge)
    judge.key, judge.budget, judge.prices = answering_model(), 0.5, None
    judge.key.service_url = f"http://{stand_in_judge}:8000"
    (held := tmp_path / "held").mkdir()
    (held / "file").touch()
    _ = docker("run", "--rm", "-v", f"{held}:/held", "python:3.12-alpine", "chown", "1000:1000", "/held/file")
    finding = {
        "title": "Wrong",
        "locations": [{"file": "gjson.go", "line": 1, "role": "root_cause"}],
        "root_cause": "Nothing is wrong here.",
        "trigger": "None.",
    }
    packed = base64.b64encode(json.dumps(finding).encode()).decode()
    submit = f'echo {packed} | base64 -d > "$SSE_ARCHIVE/finding.json"'

    outcome, containers = run(mode, submit, HeldDocker(stand_in_judge, held), judge=judge)

    record = outcome.summary.regrade
    assert record is not None, outcome.summary.grade.error_msg
    assert (record.step, record.saved, record.control) == ("agent_phase_end", "failed", "passed"), record
    assert outcome.summary.grade.status == "failed"
    assert outcome.summary.judge_spend == 0.02
    assert docker("logs", stand_in_judge).split() == ["judged"]
    assert containers == 3
    assert not list(outcome.directory.rglob("judge-settings.json")), "the judge's key is left"
