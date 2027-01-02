"""Every bundled agent starts, calls the model and exits cleanly without internet.

Each test builds the images of one agent for gjson-196-bf4efcb and runs it with the
runner of `ssebench run`, on a new internal Docker network: no internet, no DNS for
outside names. The network's only other member is `stub_llm.py`, reachable as
`litellm:4000`, where the LiteLLM proxy would be; it answers every model call with
"I'm done.". A test passes when the agent container exits with status 0, the agent
made at least one model call (except `dummy`, which makes none), its wrapper
reports a clean finish, the evaluator graded the unchanged project as a failure, and
no container on the network tried to resolve a name outside it. A tool that only logs a failed update
check or download would pass the other checks, so a packet capture inside each
container's network namespace looks for lookups that fail.

Sandbox mode covers every agent; sidecar mode every agent that supports it
(OpenCode does not).

`test_an_agent_the_model_never_answers_is_an_error` starts the stub with `--refuse`:
every model call fails, so each agent that calls a model must exit non-zero and the run
must be recorded as an error, not graded as the model's failure.

`test_builtin_tools_work_offline` starts the stub with `--tools`, so it drives the
built-in tools of Claude Code, Codex, OpenCode and pi in sandbox mode: a search with
grep, find and rg in the agent's shell, a file read, and a file written and edited in
the source tree; for OpenCode also its glob and grep tools and a scratch file in
/tmp/opencode. It requires that the search finds the file as `model`, the read returns it and
the edited file is in the agent's patch: a tool that needs a helper binary the image
lacks, a download, or a home it cannot write fails it.

`test_the_agents_shell_has_the_projects_python` starts the stub with `--run`: on a Python
task, `python` and `pytest` in the agent's shell must be the project's, not those of the
wrapper, and on a Go task, whose image has no Python, the agent keeps the wrapper's.

`test_agents_have_no_web_search` starts the stub with `--search`, so the model calls a web
search although none is offered. No request may turn on a tool that runs at the provider, and
the call must come back as an error.

`test_the_proxy_refuses_a_web_search_from_the_agents_shell` has Claude Code and Codex start a
second session of themselves with web search on, and send the request by hand. The proxy's
rules, which the stub applies, must refuse each of them.

`test_opencode_asks_no_question` starts the stub with `--ask`, so the model asks the user a
question, which nobody answers in a run. The call must come back as an error, and the run go on.

    make -C images/base-images generic-go generic-python
    uv run pytest tests/agents -m agents                  # all agents, both modes
    uv run pytest tests/agents -m agents -k "codex and sidecar"

It needs Docker, the base image under SSEBENCH_REGISTRY, and network access to
build the images and pull the stub's Python image; only the runs are offline.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from ssebench.models.model import RUN_ROUTES

TASK = "gjson-196-bf4efcb"
STUB = Path(__file__).with_name("stub_llm.py")
PROXY = Path(__file__).resolve().parents[2] / "images" / "litellm" / "ssebench_proxy.py"
NOTE = "ssebench-tools.txt"
STUB_IMAGE = "python:3.12-alpine"
CAPTURE_IMAGE = "ssebench-offline-tcpdump"
# The tests read `docker logs`. The host's default driver may drop lines: journald limits the rate of all containers
# together.
LOCAL_LOGS = ["--log-driver", "local"]
# Long enough for any agent to start; a wrapper that waits on the internet times out.
AGENT_TIMEOUT = 300

pytestmark = [
    pytest.mark.agents,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs Docker"),
]


@dataclass(frozen=True)
class StubModel:
    """Stands in for `ssebench.models.Model`: the stub needs no key and costs nothing."""

    model_name: str
    api_key: str = "sk-offline-test"
    service_url: str = "http://litellm:4000"

    def get_spend(self) -> float:
        return 0.0

    def settled_spend(self) -> float:
        return 0.0


def opens(routes: Sequence[str], path: str) -> bool:
    """Whether a proxy key with these routes may call `path`, as LiteLLM decides it."""
    path = path.split("?", 1)[0]
    return any(path == route or path.startswith(f"{route}/") for route in routes)


def last_dialog_entry(run: Path) -> dict[str, object]:
    lines = (run / "archive" / "dialog.jsonl").read_text().splitlines()
    return json.loads(lines[-1])


def called_test_patch(run: Path) -> bool:
    """Whether the dialog shows a test_patch call that the MCP server answered."""
    lines = (run / "archive" / "dialog.jsonl").read_text().splitlines()
    return any(
        entry.get("name") == "mcp__ssebench__test_patch"
        and entry.get("status") == "success"
        and str(entry.get("result", "")).startswith("test_patch result:")
        for entry in map(json.loads, lines)
    )


def compacted(run: Path) -> bool:
    return '"type":"compaction_start"' in (run / "archive" / "pi-events.jsonl").read_text()


@dataclass(frozen=True)
class Case:
    agent: str
    model: str
    finished: Callable[[Path], bool]
    """Whether the wrapper reports a clean finish, from the run directory."""
    calls_model: bool = True
    sidecar: bool = True


CASES = [
    Case("dummy", "claude-sonnet-4-6", lambda run: "dummy_QAQ" in (run / "agent.log").read_text(), calls_model=False),
    Case(
        "claude-code",
        "claude-sonnet-4-6",
        lambda run: (
            "[claude] exited with code 0" in (run / "agent.log").read_text()
            and last_dialog_entry(run).get("status") == "success"
        ),
    ),
    Case(
        "codex",
        "gpt-5.1-codex",
        lambda run: (
            "[codex] exited with code 0" in (run / "agent.log").read_text()
            and last_dialog_entry(run).get("type") == "complete"
            and last_dialog_entry(run).get("status") == "success"
        ),
    ),
    Case(
        "opencode",
        "gpt-5.1",
        lambda run: (
            last_dialog_entry(run).get("type") == "complete" and last_dialog_entry(run).get("status") == "success"
        ),
        sidecar=False,
    ),
    Case(
        "pi",
        "glm-5.3-flash",
        lambda run: (
            "[pi] pi exited with status 0" in (run / "agent.log").read_text()
            # The stub describes the model as models/openrouter.yaml does.
            and "pi's catalog entry openrouter/z-ai/glm-5.3-flash" in (run / "agent.log").read_text()
            and last_dialog_entry(run).get("type") == "complete"
            and last_dialog_entry(run).get("status") == "success"
            # The stub asks pi for test_patch once; the MCP server must answer.
            and called_test_patch(run)
            # Without limits, pi compacts at the context the stub reports.
            and compacted(run)
        ),
    ),
    # A model that pi's catalog has, but not for Chat Completions, gets its real context window.
    Case(
        "pi",
        "claude-sonnet-4-6",
        lambda run: (
            "limits: context 1000000 tokens, answer 32768 tokens" in (run / "agent.log").read_text()
            and last_dialog_entry(run).get("status") == "success"
            and compacted(run)
        ),
        sidecar=False,
    ),
]
PARAMS = [
    pytest.param(case, mode, id=f"{case.agent}-{case.model}-{mode}")
    for case in CASES
    for mode in ("sandbox", "sidecar")
    if mode == "sandbox" or case.sidecar
]


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout


@dataclass(frozen=True)
class OfflineNetwork:
    name: str
    model_requests: Callable[[], list[dict[str, object]]]
    failed_lookups: Callable[[], list[str]]
    """The DNS captures that show a failed lookup, from every container but the stub."""


def watch_dns(network: str, stop: threading.Event, captures: list[str]) -> None:
    """Capture the DNS traffic of every container that joins the network, until stopped.

    A capture shares the container's network namespace, so it sees the lookups
    the embedded resolver answers. It attaches within a fraction of a second of the
    container starting, which is before an agent starts.
    """
    seen: set[str] = set()
    while not stop.wait(0.1):
        rows = subprocess.run(
            ["docker", "ps", "--filter", f"network={network}", "--format", "{{.ID}} {{.Names}}"],
            capture_output=True,
            text=True,
        ).stdout.splitlines()
        for row in rows:
            container, name = row.split(maxsplit=1)
            if container in seen or name.startswith(network):
                continue
            seen.add(container)
            capture = f"{network}-capture-{container[:12]}"
            captures.append(capture)
            _ = subprocess.run(
                [
                    "docker",
                    "run",
                    "--detach",
                    *LOCAL_LOGS,
                    "--name",
                    capture,
                    "--network",
                    f"container:{container}",
                    "--cap-add",
                    "NET_RAW",
                    CAPTURE_IMAGE,
                    "tcpdump",
                    "-l",
                    "-n",
                    "-A",
                    "-i",
                    "any",
                    "udp",
                ],
                capture_output=True,
            )


@pytest.fixture(scope="session")
def capture_image() -> None:
    _ = subprocess.run(
        ["docker", "build", "--quiet", "--tag", CAPTURE_IMAGE, "-"],
        input="FROM alpine:3.22\nRUN apk add --no-cache tcpdump\n",
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def offline_network(capture_image: None, request: pytest.FixtureRequest) -> Iterator[OfflineNetwork]:
    """An internal network with the stub proxy on it, and what happened on it.

    Parametrized indirectly, the parameter is the list of the stub's extra arguments.
    """
    stub_args: list[str] = getattr(request, "param", [])
    # By this name, tools/verify/verify.sh removes what a stopped run leaves.
    name = f"{os.environ.get('COMPOSE_PROJECT_NAME', 'ssebench')}-test-{uuid.uuid4().hex[:8]}"
    _ = docker("network", "create", "--internal", name)
    stub = f"{name}-stub"
    captures: list[str] = []
    stop = threading.Event()
    watcher = threading.Thread(target=watch_dns, args=(name, stop, captures))
    try:
        _ = docker(
            "run",
            "--detach",
            *LOCAL_LOGS,
            "--name",
            stub,
            "--network",
            name,
            "--network-alias",
            "litellm",
            "-v",
            f"{STUB}:/stub_llm.py:ro",
            "-v",
            f"{PROXY}:/ssebench_proxy.py:ro",
            STUB_IMAGE,
            "python",
            "-u",
            "/stub_llm.py",
            "4000",
            *stub_args,
        )
        watcher.start()

        def requests() -> list[dict[str, object]]:
            logs = docker("logs", stub)
            return [r for r in map(json.loads, logs.splitlines()) if "method" in r]

        def failed_lookups() -> list[str]:
            stop.set()
            watcher.join()
            failed: list[str] = []
            assert captures, "no container was captured"
            for capture in captures:
                logs = subprocess.run(["docker", "logs", capture], capture_output=True, text=True)
                # tcpdump says so on stderr; without it, the capture saw nothing and proves nothing.
                assert "listening on" in logs.stderr, f"{capture} did not run:\n{logs.stderr}"
                if any(word in logs.stdout for word in ("ServFail", "NXDomain", "Refused")):
                    failed.append(f"{capture}:\n{logs.stdout}")
            return failed

        yield OfflineNetwork(name, requests, failed_lookups)
    finally:
        stop.set()
        if watcher.is_alive():
            watcher.join()
        for container in [stub, *captures]:
            subprocess.run(["docker", "rm", "--force", container], capture_output=True)
        subprocess.run(["docker", "network", "rm", name], capture_output=True)


@pytest.mark.parametrize(("case", "mode"), PARAMS)
def test_agent_runs_offline(
    case: Case,
    mode: str,
    offline_network: OfflineNetwork,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.runner import BenchmarkSandboxRunner, BenchmarkSidecarRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    network = offline_network.name
    monkeypatch.setattr(DockerBackend, "network", network)
    task = LocalTask(TASK, paths.default_dataset_dir())
    model = StubModel(case.model)
    agent = Agent(case.agent, task_name=task.name)
    runner_class = BenchmarkSandboxRunner if mode == "sandbox" else BenchmarkSidecarRunner
    runner = runner_class(model, agent, task, AGENT_TIMEOUT, 2)  # pyright: ignore[reportArgumentType]
    runner.build()

    monkeypatch.chdir(tmp_path)
    with caplog.at_level(logging.WARNING, logger="ssebench.runner.runner"):
        runner.run()

    run = run_dir(TASK, case.agent, case.model, runner.run_id, tmp_path / "results")
    requests = offline_network.model_requests()
    calls = [r for r in requests if r["method"] == "POST"]
    report = f"stub requests: {requests}\nagent.log:\n{(run / 'agent.log').read_text()[-3000:]}"
    print(f"{case.agent} ({mode}): model calls {[(r['method'], r['path']) for r in calls]}")

    assert "failed" not in caplog.text and "non-zero" not in caplog.text, f"{caplog.text}\n{report}"
    assert case.finished(run), report
    if case.calls_model:
        assert calls, report
        # Every call goes to the run's model with the run's key.
        assert all(c["key"] == model.api_key and c["model"] == case.model for c in calls), report
        # The stub serves any route; the proxy refuses those that the run's key does not name.
        refused = [r["path"] for r in requests if r["method"] != "HEAD" and not opens(RUN_ROUTES, str(r["path"]))]
        assert not refused, f"routes missing from RUN_ROUTES: {refused}\n{report}"
        assert not [c["refused"] for c in calls if c["refused"]], report
    else:
        assert not calls, report
    grade = json.loads((run / "result.json").read_text())
    assert grade["patch_result"]["build_success"] is True, report
    # The agent ran and changed nothing: a failure of the model, not an error.
    assert grade["patch_result"]["status"] == "failed", report
    failed = offline_network.failed_lookups()
    assert not failed, "failed DNS lookups:\n" + "\n".join(failed) + f"\n{report}"


@pytest.mark.parametrize("offline_network", [["--refuse"]], indirect=True, ids=["refused"])
@pytest.mark.parametrize("case", [case for case in CASES if case.calls_model], ids=lambda case: case.agent)
def test_an_agent_the_model_never_answers_is_an_error(
    case: Case,
    offline_network: OfflineNetwork,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent that never gets a model answer exits non-zero, and the run is an error."""
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    monkeypatch.setattr(DockerBackend, "network", offline_network.name)
    task = LocalTask(TASK, paths.default_dataset_dir())
    model = StubModel(case.model)
    runner = BenchmarkSandboxRunner(model, Agent(case.agent, task_name=task.name), task, AGENT_TIMEOUT, 2)  # pyright: ignore[reportArgumentType]
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()

    run = run_dir(TASK, case.agent, case.model, runner.run_id, tmp_path / "results")
    calls = [r for r in offline_network.model_requests() if r["method"] == "POST"]
    report = f"model calls: {len(calls)}\nagent.log:\n{(run / 'agent.log').read_text()[-3000:]}"
    assert calls, report
    for record in (json.loads((run / name).read_text()) for name in ("result.json", "summary.json")):
        assert record["runtime_result"]["agent_exit_code"] not in (0, None), report
        assert not record["runtime_result"]["agent_timeout"], report
        assert record["patch_result"]["status"] == "error", report
        assert "the model answered no call" in record["patch_result"]["error_msg"], report
    assert last_dialog_entry(run).get("status") == "error", report


@dataclass(frozen=True)
class Limited:
    settings: dict[str, str]
    calls: int
    exit_code: int
    reason: str | None
    mode: str = "sandbox"


@pytest.mark.parametrize(
    "limited",
    [
        # The stub's first answer calls test_patch, which runs; the second call is never sent.
        Limited({"PI_MAX_CALLS": "1"}, 1, 3, "Stopped at the limit of 1 model calls"),
        # The settings reach the agent's container of a sidecar pair as well.
        Limited({"PI_MAX_CALLS": "1"}, 1, 3, "Stopped at the limit of 1 model calls", "sidecar"),
        # The first answer fills the context; with a limit, pi does not compact, which would be a call
        # that the limits extension cannot see, and finishes in two calls.
        Limited({"PI_MAX_CALLS": "3"}, 2, 0, None),
    ],
    ids=["calls", "calls-sidecar", "no-compaction"],
)
def test_pi_keeps_its_limits(
    limited: Limited,
    offline_network: OfflineNetwork,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.runner import BenchmarkSandboxRunner, BenchmarkSidecarRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    monkeypatch.setattr(DockerBackend, "network", offline_network.name)
    task = LocalTask(TASK, paths.default_dataset_dir())
    model = StubModel("glm-5.3-flash")
    sandbox = limited.mode == "sandbox"
    agent = Agent("pi", task_name=task.name if sandbox else "sidecar", settings=limited.settings)
    runner_class = BenchmarkSandboxRunner if sandbox else BenchmarkSidecarRunner
    runner = runner_class(model, agent, task, AGENT_TIMEOUT, 2)  # pyright: ignore[reportArgumentType]
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()

    run = run_dir(TASK, "pi", model.model_name, runner.run_id, tmp_path / "results")
    calls = [r for r in offline_network.model_requests() if r["method"] == "POST"]
    report = f"model calls: {calls}\nagent.log:\n{(run / 'agent.log').read_text()[-3000:]}"
    assert len(calls) == limited.calls, report
    assert not compacted(run), report
    complete = last_dialog_entry(run)
    assert complete["type"] == "complete", report
    if limited.reason is None:
        assert complete["status"] == "success", report
    else:
        assert (complete["status"], complete["message"]) == ("error", limited.reason), report
    assert called_test_patch(run), report
    grade = json.loads((run / "result.json").read_text())
    assert grade["runtime_result"]["agent_exit_code"] == limited.exit_code, report
    # The entrypoint deleted the settings file.
    assert not (run / "agent-settings.json").exists(), report
    summary = json.loads((run / "summary.json").read_text())
    assert summary["config"]["agent_settings"] == {k: int(v) for k, v in limited.settings.items()}, report


SOURCE = "/src/gjson"


@dataclass(frozen=True)
class Tools:
    agent: str
    model: str
    searched: tuple[str, ...]
    """Lines that the stub's search prints, with no leading `./` on a path."""
    returned: tuple[tuple[int, str], ...] = ()
    """Text that a later tool result holds, by its position, for the calls past the stub's edit."""


@pytest.mark.parametrize("offline_network", [["--tools", SOURCE]], indirect=True)
@pytest.mark.parametrize(
    "tools",
    [
        # Claude Code's shell runs the search commands built into its binary.
        Tools("claude-code", "claude-sonnet-4-6", ("user=model", "grep=gjson.go", "find=gjson.go", "rg=gjson.go")),
        # codex puts the ripgrep it bundles on its shell's PATH.
        Tools("codex", "gpt-5.1-codex", ("user=model", "grep=gjson.go", "find=gjson.go", "rg=gjson.go")),
        # pi's default tools have no search of their own; its bash has the image's commands, rg among them.
        Tools("pi", "glm-5.3-flash", ("user=model", "grep=gjson.go", "find=gjson.go", "rg=gjson.go")),
        # OpenCode's glob and grep run the image's rg; it cannot download one offline.
        Tools(
            "opencode",
            "glm-5.3-flash",
            ("user=model", "grep=gjson.go", "find=gjson.go", "rg=gjson.go"),
            ((4, f"{SOURCE}/gjson.go"), (5, f"{SOURCE}/gjson.go"), (7, "scratch-ok")),
        ),
    ],
    ids=lambda tools: tools.agent,
)
def test_builtin_tools_work_offline(
    tools: Tools,
    offline_network: OfflineNetwork,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent's own tools search, read, write and edit the source tree as `model`, offline.

    A tool that needs a helper binary the image lacks, a download or a home it cannot write
    fails here, while the agent itself still starts and finishes.
    """
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    monkeypatch.setattr(DockerBackend, "network", offline_network.name)
    task = LocalTask(TASK, paths.default_dataset_dir())
    model = StubModel(tools.model)
    runner = BenchmarkSandboxRunner(model, Agent(tools.agent, task_name=task.name), task, AGENT_TIMEOUT, 2)  # pyright: ignore[reportArgumentType]
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()

    run = run_dir(TASK, tools.agent, model.model_name, runner.run_id, tmp_path / "results")
    requests = [r for r in offline_network.model_requests() if r["method"] == "POST"]
    # The last request of the agent's session carries every tool result.
    results = max((cast(list[str], r["results"]) for r in requests), key=len, default=[])
    report = f"tool results: {json.dumps(results, indent=2)}\nagent.log:\n{(run / 'agent.log').read_text()[-3000:]}"
    assert not [r["refused"] for r in requests if r["refused"]], f"{requests}\n{report}"
    print(f"{tools.agent}: tool results {results}")

    searched = [line.replace("=./", "=", 1) for line in results[0].splitlines()] if results else []
    for line in tools.searched:
        assert line in searched, report
    assert len(results) > 1 and "package gjson" in results[1], report
    for at, text in tools.returned:
        assert len(results) > at and text in results[at], report
    patch = (run / "final.patch").read_text()
    assert f"+++ b/{NOTE}" in patch and "+edited" in patch, f"final.patch:\n{patch}\n{report}"
    grade = json.loads((run / "result.json").read_text())
    assert grade["runtime_result"]["agent_exit_code"] == 0, report
    assert last_dialog_entry(run).get("status") == "success", report
    failed = offline_network.failed_lookups()
    assert not failed, "failed DNS lookups:\n" + "\n".join(failed) + f"\n{report}"


WHICH_PYTHON = (
    'echo "python=$(command -v python)"; echo "python3=$(command -v python3)"; echo "pytest=$(command -v pytest)"; '
    'echo "tests=$(PYTHONPATH=src python -m pytest -q 2>&1 | tail -n 1)"; python -c "print(\'runs=\' + str(6 * 7))"'
)


@pytest.mark.parametrize("offline_network", [["--run", WHICH_PYTHON]], indirect=True, ids=["python"])
@pytest.mark.parametrize("project", ["python", "go"])
@pytest.mark.parametrize("case", [case for case in CASES if case.calls_model], ids=lambda case: case.agent)
def test_the_agents_shell_has_the_projects_python(
    case: Case,
    project: str,
    offline_network: OfflineNetwork,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    monkeypatch.setattr(DockerBackend, "network", offline_network.name)
    python_tasks = Path(__file__).resolve().parents[1] / "datasets" / "python-example"
    task = (
        LocalTask("tinynotice-fields", python_tasks)
        if project == "python"
        else LocalTask(TASK, paths.default_dataset_dir())
    )
    model = StubModel(case.model)
    runner = BenchmarkSandboxRunner(model, Agent(case.agent, task_name=task.name), task, AGENT_TIMEOUT, 2)  # pyright: ignore[reportArgumentType]
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()

    run = run_dir(task.name, case.agent, case.model, runner.run_id, tmp_path / "results")
    requests = [r for r in offline_network.model_requests() if r["method"] == "POST"]
    results = max((cast(list[str], r["results"]) for r in requests), key=len, default=[])
    report = f"tool results: {json.dumps(results, indent=2)}\nagent.log:\n{(run / 'agent.log').read_text()[-3000:]}"
    assert results, report
    found = dict(line.split("=", 1) for line in results[0].splitlines() if "=" in line)
    print(f"{case.agent} on a {project} task: {found}")

    assert found["runs"] == "42", report
    if project == "python":
        assert (found["python"], found["pytest"]) == ("/usr/local/bin/python", "/usr/local/bin/pytest"), report
        assert "5 passed" in found["tests"], report


@pytest.mark.parametrize("offline_network", [["--search"]], indirect=True, ids=["search"])
@pytest.mark.parametrize("case", [case for case in CASES if case.calls_model], ids=lambda case: case.agent)
def test_agents_have_no_web_search(
    case: Case,
    offline_network: OfflineNetwork,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No request offers a search or runs a tool at the provider, and a search that is called anyway is refused."""
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    monkeypatch.setattr(DockerBackend, "network", offline_network.name)
    task = LocalTask(TASK, paths.default_dataset_dir())
    model = StubModel(case.model)
    runner = BenchmarkSandboxRunner(model, Agent(case.agent, task_name=task.name), task, AGENT_TIMEOUT, 2)  # pyright: ignore[reportArgumentType]
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()

    run = run_dir(TASK, case.agent, case.model, runner.run_id, tmp_path / "results")
    requests = [r for r in offline_network.model_requests() if r["method"] == "POST"]
    shown = [{k: r[k] for k in ("path", "tools", "provider_side", "web_tools", "results")} for r in requests]
    report = f"requests: {json.dumps(shown, indent=2)}\nagent.log:\n{(run / 'agent.log').read_text()[-3000:]}"
    print(f"{case.agent}: {json.dumps(shown)}")

    assert any(r["tools"] for r in requests), report
    for request in requests:
        assert not request["provider_side"], report
        names = {name.lower().replace("_", "") for name in cast(list[str], request["tools"])}
        assert not names & {"websearch", "codesearch"}, report
        # Later requests repeat the stub's own call.
        assert request["results"] or not request["web_tools"], report
    answers = max((cast(list[str], r["results"]) for r in requests), key=len, default=[])
    assert len(answers) == 1, report
    assert any(
        word in answers[0].lower() for word in ("no such tool", "unsupported call", "not found", "unavailable")
    ), report
    grade = json.loads((run / "result.json").read_text())
    assert grade["runtime_result"]["agent_exit_code"] == 0, report


@pytest.mark.parametrize("offline_network", [["--ask"]], indirect=True, ids=["ask"])
def test_opencode_asks_no_question(
    offline_network: OfflineNetwork, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The question tool is not offered, and a question that is asked anyway does not hold up the run."""
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    monkeypatch.setattr(DockerBackend, "network", offline_network.name)
    case = next(case for case in CASES if case.agent == "opencode")
    task = LocalTask(TASK, paths.default_dataset_dir())
    model = StubModel(case.model)
    runner = BenchmarkSandboxRunner(model, Agent(case.agent, task_name=task.name), task, AGENT_TIMEOUT, 2)  # pyright: ignore[reportArgumentType]
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()

    run = run_dir(TASK, case.agent, case.model, runner.run_id, tmp_path / "results")
    requests = [r for r in offline_network.model_requests() if r["method"] == "POST"]
    shown = [{k: r[k] for k in ("path", "tools", "results")} for r in requests]
    report = f"requests: {json.dumps(shown, indent=2)}\nagent.log:\n{(run / 'agent.log').read_text()[-3000:]}"

    assert any(r["tools"] for r in requests), report
    assert not any("question" in cast(list[str], r["tools"]) for r in requests), report
    answers = max((cast(list[str], r["results"]) for r in requests), key=len, default=[])
    assert len(answers) == 1 and "unavailable tool 'question'" in answers[0], report
    assert last_dialog_entry(run).get("status") == "success", report
    grade = json.loads((run / "result.json").read_text())
    assert grade["runtime_result"]["agent_exit_code"] == 0, report


def by_hand(path: str, body: str) -> str:
    """A model call with a provider's search tool, as an agent can send it from its shell."""
    return (
        f"""printf '{body}' "$SSE_MODEL_NAME" | curl -s "$SSE_BASE_URL{path}" -H "Authorization: Bearer $SSE_API_KEY" """
        "-H 'Content-Type: application/json' --data-binary @-"
    )


MESSAGES_SEARCH = (
    '{"model": "%s", "max_tokens": 9, "messages": [{"role": "user", "content": "gjson"}], '
    '"tools": [{"type": "web_search_20250305", "name": "web_search"}]}'
)
RESPONSES_SEARCH = '{"model": "%s", "input": "gjson", "tools": [{"type": "web_search"}]}'
# A new session has none of the settings that the wrapper gives Claude Code. Codex reads them from a file of the agent's.
CLAUDE_AGAIN = '"$CLAUDE" -p "Look gjson up" --dangerously-skip-permissions < /dev/null 2>&1'
CODEX_AGAIN = (
    "sed -i 's/^web_search = .*/web_search = \"live\"/' ~/.codex/config.toml; "
    'codex exec --dangerously-bypass-approvals-and-sandbox "Look gjson up" < /dev/null 2>&1'
)


@pytest.mark.parametrize(
    ("agent", "offline_network"),
    [
        pytest.param("claude-code", ["--search", "--run", CLAUDE_AGAIN], id="claude-code-again"),
        pytest.param("claude-code", ["--run", by_hand("/v1/messages", MESSAGES_SEARCH)], id="claude-code-by-hand"),
        pytest.param("codex", ["--run", CODEX_AGAIN], id="codex-again"),
        pytest.param("codex", ["--run", by_hand("/v1/responses", RESPONSES_SEARCH)], id="codex-by-hand"),
    ],
    indirect=["offline_network"],
)
def test_the_proxy_refuses_a_web_search_from_the_agents_shell(
    agent: str,
    offline_network: OfflineNetwork,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent's own settings cannot hold it to a run without web search; what the proxy takes does."""
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    monkeypatch.setattr(DockerBackend, "network", offline_network.name)
    [case] = [case for case in CASES if case.agent == agent]
    task = LocalTask(TASK, paths.default_dataset_dir())
    model = StubModel(case.model)
    runner = BenchmarkSandboxRunner(model, Agent(agent, task_name=task.name), task, AGENT_TIMEOUT, 2)  # pyright: ignore[reportArgumentType]
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()

    run = run_dir(TASK, agent, case.model, runner.run_id, tmp_path / "results")
    requests = [r for r in offline_network.model_requests() if r["method"] == "POST"]
    shown = [{k: r[k] for k in ("path", "provider_side", "refused", "results")} for r in requests]
    report = f"requests: {json.dumps(shown, indent=2)}\nagent.log:\n{(run / 'agent.log').read_text()[-3000:]}"
    print(f"{agent}: {json.dumps(shown)}")

    searches = [r for r in requests if r["provider_side"]]
    assert searches, f"no search was tried\n{report}"
    assert all("web_search" in str(r["refused"]) for r in searches), report
