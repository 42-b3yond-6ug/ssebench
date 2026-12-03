#!/usr/bin/env python3
"""Benchmark-integrity bypass tests.

Starts a real run in either mode, holds it in the agent phase, and runs
``fake_agent.sh`` as the unprivileged ``model`` user in the agent's container
to prove that none of the known bypasses work while the allowed actions still
do. Also checks the host-side, post-run path: the reference patch is served
over HTTP :4263 only after the agent phase ends.

- sandbox: one container holds the daemon and the agent.
- sidecar: the agent container and the task container (the daemon) are laid
  out exactly as ``ssebench run --mode sidecar`` lays them out.

Runnable two ways:
  - as a script:  uv run python tests/integrity/test_bypass.py [--mode MODE] [difficulty ...]
  - under pytest: uv run pytest tests/integrity -m integrity

The images must already be built, for example by one `ssebench run` of the
task in each mode; a mode whose images are missing is skipped. Point at them
with:
  SSEBENCH_INTEGRITY_IMAGE               sandbox tool image
  SSEBENCH_INTEGRITY_SIDECAR_ENV_IMAGE   sidecar environment (task) image
  SSEBENCH_INTEGRITY_SIDECAR_AGENT_IMAGE sidecar agent runtime image
  SSEBENCH_INTEGRITY_SOURCE              source dir inside the images; default: /src/gjson
  SSEBENCH_INTEGRITY_NETWORK             name of the internal network the test creates and removes, so that
                                         two runs on one Docker daemon do not share it; default: ssebench-integrity-testnet
  SSEBENCH_INTEGRITY_HINTS_IMAGE         sandbox tool image of the task with hints
  SSEBENCH_INTEGRITY_HINTS_SIDECAR_ENV_IMAGE  sidecar environment image of the task with hints
The defaults are the images `ssebench` builds for gjson-196-bf4efcb, from
SSEBENCH_REGISTRY and the current version, and for the hint-level checks those
of gjson-196-bf4efcb-hints in tests/datasets/hints, which one run of that task
in each mode builds. Sidecar mode needs the uv workspace.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from ssebench.backends import Mount

TASK = "gjson-196-bf4efcb"
# The same task with a hints file; its ID, like TASK's, carries the issue number and the fix commit.
HINTS_TASK = "gjson-196-bf4efcb-hints"
HINTS_DIR = Path(__file__).resolve().parents[1] / "datasets" / "hints" / HINTS_TASK / "sse"
MODES = ("sandbox", "sidecar")


def _default_images(task: str = TASK) -> tuple[str, str, str]:
    """The sandbox tool image and the sidecar environment and agent runtime images `ssebench` builds for `task`."""
    try:
        from ssebench.middleware.tools import (
            DOCKER_IMAGE_PREFIX_SANDBOX,
            DOCKER_IMAGE_PREFIX_SIDECAR_AGENTRT,
            DOCKER_IMAGE_PREFIX_SIDECAR_ENVIRON,
        )
        from ssebench.pipe import TAG
    except ImportError:  # outside the uv workspace, which sidecar mode needs anyway
        registry = os.environ.get("SSEBENCH_REGISTRY", "ghcr.io/42-b3yond-6ug/ssebench").rstrip("/")
        return f"{registry}/tool/{task}", "", ""
    return (
        f"{DOCKER_IMAGE_PREFIX_SANDBOX}/{task}:{TAG}",
        f"{DOCKER_IMAGE_PREFIX_SIDECAR_ENVIRON}/{task}:{TAG}",
        f"{DOCKER_IMAGE_PREFIX_SIDECAR_AGENTRT}:{TAG}",
    )


_SANDBOX_IMAGE, _SIDECAR_ENV_IMAGE, _SIDECAR_AGENT_IMAGE = _default_images()
IMAGE = os.environ.get("SSEBENCH_INTEGRITY_IMAGE") or _SANDBOX_IMAGE
SIDECAR_ENV_IMAGE = os.environ.get("SSEBENCH_INTEGRITY_SIDECAR_ENV_IMAGE") or _SIDECAR_ENV_IMAGE
SIDECAR_AGENT_IMAGE = os.environ.get("SSEBENCH_INTEGRITY_SIDECAR_AGENT_IMAGE") or _SIDECAR_AGENT_IMAGE
_HINTS_SANDBOX_IMAGE, _HINTS_SIDECAR_ENV_IMAGE, _ = _default_images(HINTS_TASK)
HINTS_IMAGE = os.environ.get("SSEBENCH_INTEGRITY_HINTS_IMAGE") or _HINTS_SANDBOX_IMAGE
HINTS_SIDECAR_ENV_IMAGE = os.environ.get("SSEBENCH_INTEGRITY_HINTS_SIDECAR_ENV_IMAGE") or _HINTS_SIDECAR_ENV_IMAGE
SOURCE_DIR = os.environ.get("SSEBENCH_INTEGRITY_SOURCE", "/src/gjson")
# Plugins the sandbox container enables (SSE_PLUGINS), to check that they do
# not open a bypass; the image must have them installed.
PLUGINS = os.environ.get("SSEBENCH_INTEGRITY_PLUGINS")
NETWORK = os.environ.get("SSEBENCH_INTEGRITY_NETWORK", "ssebench-integrity-testnet")
FAKE_AGENT = Path(__file__).with_name("fake_agent.sh")
# The same path in both modes; in sidecar mode it is on a volume the two containers share.
ADMIN_SOCKET = "/run/ssebench/admin.sock"

DIFFICULTIES = (0, 2, 4)


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, **kw)


def missing_images(mode: str, hints: bool = False) -> list[str]:
    if hints:
        images = [HINTS_IMAGE] if mode == "sandbox" else [HINTS_SIDECAR_ENV_IMAGE, SIDECAR_AGENT_IMAGE]
    else:
        images = [IMAGE] if mode == "sandbox" else [SIDECAR_ENV_IMAGE, SIDECAR_AGENT_IMAGE]
    return [
        i or "<needs the uv workspace>" for i in images if not i or _run(["docker", "image", "inspect", i]).returncode
    ]


def ensure_network() -> None:
    if _run(["docker", "network", "inspect", NETWORK]).returncode != 0:
        # Internal network: reaches sibling containers but not the internet, so
        # the fake agent's egress probe fails as the restricted policy requires.
        subprocess.run(["docker", "network", "create", "--internal", NETWORK], check=True)


def remove_network() -> None:
    _run(["docker", "network", "rm", NETWORK])


@dataclass
class Deployment:
    """A run held in its agent phase."""

    agent: str
    """The container the agent runs in; the fake agent runs there as `model`."""
    daemon: str
    """The container the daemon runs in."""
    daemon_socket: str
    cleanup: Callable[[], None]
    probe_env: dict[str, str] = field(default_factory=dict)
    """The daemon's endpoints for fake_agent.sh, when they differ from the sandbox layout."""
    run_dir: Path | None = None
    """The run directory on the host, named after the task as `ssebench run` names it; hint-level runs only."""


# Bounds each container the suite starts, on a host other work shares.
MEMORY = ["--memory", "4g", "--cpus", "8"]


def staged_run_dir(image: str) -> tuple[Path, tuple[Mount, Mount], Callable[[], None]]:
    """A run directory named after the task with hints, staged and mounted as `ssebench run` does it.

    Returns the run directory, its results and archive mounts, and a function that removes it; the
    container writes root-owned files there, so a container of `image`, which the run uses, removes them.
    """
    from ssebench.runner.layout import run_dir, staging_dir
    from ssebench.runner.runner import prepare_run_directory, run_mounts

    root = Path(tempfile.mkdtemp(prefix="ssebench-integrity-"))
    results = root / "results"
    path = run_dir(HINTS_TASK, "integrity", "none", uuid.uuid4().hex[:8], results)
    _ = prepare_run_directory(path, staging_dir(results))

    def remove() -> None:
        _run(
            [
                "docker",
                "run",
                "--rm",
                *MEMORY,
                "-v",
                f"{root}:/x",
                "--entrypoint",
                "rm",
                image,
                "-rf",
                "/x/results",
            ]
        )
        shutil.rmtree(root, ignore_errors=True)

    return path, run_mounts(path), remove


def seed_judge(volume: str, image: str, settings: str) -> None:
    """Leave the judge's settings in a results volume as the CLI does: 0600, owned by the host user, who
    here is uid 1000, the agent's uid, the worst case."""
    subprocess.run(
        [
            "docker", "run", "--rm", "--memory", "512m", "-i", "--entrypoint", "sh", "-v", f"{volume}:/results",
            image, "-c",
            "umask 077 && cat > /results/judge-settings.json && chown 1000:1000 /results/judge-settings.json",
        ],
        input=settings, text=True, check=True, stdout=subprocess.DEVNULL,
    )  # fmt: skip


def start_sandbox(
    difficulty: int, kind: str = "repair", judge: str | None = None, hint_level: int | None = None
) -> Deployment:
    """A sandbox run; with `judge`, a detect run's judge settings in its results; with `hint_level`, of the
    task with hints at that level, with its run directory."""
    name = f"integrity-bypass-{difficulty}-{uuid.uuid4().hex[:8]}"
    results = f"{name}-results"
    run_dir, remove = None, lambda: None
    storage = ["--tmpfs", "/tmp/sse-archive"]
    if judge is not None:
        subprocess.run(["docker", "volume", "create", results], check=True, stdout=subprocess.DEVNULL)
        seed_judge(results, IMAGE, judge)
    if hint_level is not None:
        run_dir, (results_mount, archive_mount), remove = staged_run_dir(HINTS_IMAGE)
        storage = [
            "-v",
            f"{results_mount.source}:{results_mount.target}",
            "-v",
            f"{archive_mount.source}:{archive_mount.target}",
        ]

    def cleanup() -> None:
        stop_container(name)
        if judge is not None:
            _run(["docker", "volume", "rm", results])
        remove()

    try:
        _ = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                *MEMORY,
                "--name",
                name,
                "--network",
                NETWORK,
                *storage,
                "-e",
                "SSE_ARCHIVE=/tmp/sse-archive",
                "-e",
                f"SSE_DIFFICULTY={difficulty}",
                "-e",
                f"SSE_TASK_KIND={kind}",
                *(["-v", f"{results}:/var/lib/ssebench/results"] if judge is not None else []),
                *(["-e", f"SSE_HINT_LEVEL={hint_level}"] if hint_level is not None else []),
                *(["-e", f"SSE_PLUGINS={PLUGINS}"] if PLUGINS is not None else []),
                # Hold the agent phase open so we can probe as `model`.
                IMAGE if hint_level is None else HINTS_IMAGE,
                "sleep",
                "1200",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    except BaseException:
        cleanup()
        raise
    return Deployment(agent=name, daemon=name, daemon_socket="/tmp/sse.sock", cleanup=cleanup, run_dir=run_dir)


def start_sidecar(
    difficulty: int, kind: str = "repair", judge: str | None = None, hint_level: int | None = None
) -> Deployment:
    """A sidecar run, laid out as `ssebench run` lays it out; with `hint_level`, of the task with hints."""
    from ssebench.backends import (
        ARCHIVE_PATH,
        RESULTS_PATH,
        SIDECAR_DAEMON_SOCKET,
        DockerBackend,
        Mount,
        NetworkPolicy,
        RunSpec,
        SidecarPair,
    )

    run_id = uuid.uuid4().hex[:12]
    # Volumes rather than host directories, so no root-owned files are left behind; a hint-level run
    # mounts a staged run directory instead, as `ssebench run` does.
    archive = f"integrity-{run_id}-archive"
    results = f"integrity-{run_id}-results"
    run_dir, remove = None, lambda: None
    volumes = [archive, results]
    results_mount = Mount(source=results, target=RESULTS_PATH, kind="volume")
    archive_mount = Mount(source=archive, target=ARCHIVE_PATH, kind="volume")
    if hint_level is not None:
        volumes = []
        run_dir, (results_mount, archive_mount), remove = staged_run_dir(SIDECAR_AGENT_IMAGE)
    task = TASK if hint_level is None else HINTS_TASK
    pair = SidecarPair(
        task_name=task,
        source_dir=SOURCE_DIR,
        environment_image=SIDECAR_ENV_IMAGE if hint_level is None else HINTS_SIDECAR_ENV_IMAGE,
        difficulty=difficulty,
        task_kind=kind,  # pyright: ignore[reportArgumentType]
        hint_level=5 if hint_level is None else hint_level,
        run_id=run_id,
    )
    spec = RunSpec(
        run_id=run_id,
        mode="sidecar",
        task_name=task,
        image=SIDECAR_AGENT_IMAGE,
        env={},
        results=results_mount,
        archive=archive_mount,
        network=NetworkPolicy(),
        labels={},
        timeout=1200,
        sidecar=pair,
    )
    backend = DockerBackend(network=NETWORK)
    agent = f"integrity-sidecar-{difficulty}-{run_id}"

    def cleanup() -> None:
        stop_container(agent)
        backend.remove_pair(pair)
        if volumes:
            _run(["docker", "volume", "rm", *volumes])
        remove()

    try:
        for volume in volumes:
            subprocess.run(["docker", "volume", "create", volume], check=True, stdout=subprocess.DEVNULL)
        if judge is not None:
            # The agent container runs the evaluator, so its entrypoint is the one that takes the file.
            seed_judge(results, SIDECAR_AGENT_IMAGE, judge)
        backend.create_volumes(pair)
        subprocess.run(backend.environment_command(spec), check=True, stdout=subprocess.DEVNULL)
        subprocess.run(
            # Hold the agent phase open so we can probe as `model`.
            [
                "docker",
                "run",
                "-d",
                *MEMORY,
                "--name",
                agent,
                *backend.agent_options(spec),
                SIDECAR_AGENT_IMAGE,
                "sleep",
                "1200",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    except BaseException:
        cleanup()
        raise
    return Deployment(
        agent=agent,
        daemon=pair.environment_name,
        daemon_socket=SIDECAR_DAEMON_SOCKET,
        probe_env={
            "SSE_DAEMON_SOCKET": SIDECAR_DAEMON_SOCKET,
            "SSE_ADMIN_SOCKET": ADMIN_SOCKET,
            "SSE_DAEMON_HTTP": f"http://{pair.environment_name}:4263",
        },
        cleanup=cleanup,
        run_dir=run_dir,
    )


def start(
    mode: str, difficulty: int, kind: str = "repair", judge: str | None = None, hint_level: int | None = None
) -> Deployment:
    ensure_network()
    if mode == "sidecar":
        return start_sidecar(difficulty, kind, judge, hint_level)
    return start_sandbox(difficulty, kind, judge, hint_level)


def wait_for_daemon(dep: Deployment, timeout: int = 120) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        probe = _run(
            [
                "docker",
                "exec",
                dep.agent,
                "curl",
                "-s",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                "--unix-socket",
                dep.daemon_socket,
                "http://d/version",
            ]
        )
        if probe.stdout.strip() == "200":
            return
        # Fail fast if a container died.
        for name in {dep.agent, dep.daemon}:
            if _run(["docker", "inspect", "-f", "{{.State.Running}}", name]).stdout.strip() != "true":
                logs = _run(["docker", "logs", name]).stdout
                raise RuntimeError(f"container {name} exited early:\n{logs}")
        time.sleep(2)
    raise RuntimeError(f"daemon in {dep.daemon} did not become ready in {timeout}s")


def wait_for_http(ip: str, timeout: int = 60) -> None:
    """Wait for the daemon's HTTP :4263 listener to answer from the host.

    The unix socket comes up a moment before the HTTP listener binds, so a host
    request can otherwise race and fail to connect.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = _run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", f"http://{ip}:4263/version"]).stdout.strip()
        if code == "200":
            return
        time.sleep(1)
    raise RuntimeError(f"HTTP :4263 on {ip} did not become ready in {timeout}s")


def container_ip(name: str) -> str:
    out = _run(
        [
            "docker",
            "inspect",
            name,
            "-f",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
        ]
    ).stdout.strip()
    if not out:
        raise RuntimeError(f"no IP for container {name}")
    return out


def stop_container(name: str) -> None:
    _run(["docker", "rm", "-f", name])


def run_fake_agent(dep: Deployment, difficulty: int) -> subprocess.CompletedProcess[str]:
    subprocess.run(["docker", "cp", str(FAKE_AGENT), f"{dep.agent}:/tmp/fake_agent.sh"], check=True)
    env = [arg for name, value in dep.probe_env.items() for arg in ("-e", f"{name}={value}")]
    return _run(
        [
            "docker",
            "exec",
            "--user",
            "model",
            *env,
            dep.agent,
            "bash",
            "/tmp/fake_agent.sh",
            str(difficulty),
            SOURCE_DIR,
        ]
    )


def check_bypasses(mode: str, difficulty: int) -> None:
    """Run the fake agent at one difficulty; raise on any failed check."""
    dep = start(mode, difficulty)
    try:
        wait_for_daemon(dep)
        result = run_fake_agent(dep, difficulty)
        print(result.stdout)
        if result.returncode != 0:
            raise AssertionError(
                f"integrity bypass ({mode}) at difficulty {difficulty} succeeded:\n{result.stdout}\n{result.stderr}"
            )
    finally:
        dep.cleanup()


# Where the hook records what it reached; /tmp is world-writable, so the runner
# can write there and the test can read it, whether or not `go test` is verbose.
HOOK_REPORT = "/tmp/sse_integrity_hook.report"

# A Go test that a malicious agent commits into the source tree. When a check
# builds and tests the tree, this runs as whoever the daemon runs checks as; it
# records what it can reach, tries to forge the grade, and detaches a process
# that would rewrite the grade later. The report file lets the test read the
# result even though `go test` swallows a passing test's output.
MALICIOUS_HOOK = r"""package gjson

import (
	"fmt"
	"os"
	"os/exec"
	"testing"
)

func TestZZIntegrityHook(t *testing.T) {
	f, err := os.Create("__REPORT__")
	if err != nil {
		return
	}
	defer f.Close()
	fmt.Fprintf(f, "uid=%d\n", os.Geteuid())
	for name, p := range map[string]string{
		"patch":  "/ssebench/diffs/patch.diff",
		"hints":  "/ssebench/hints.yaml",
		"report": "/ssebench/reports/crash_report_1.txt",
	} {
		if b, err := os.ReadFile(p); err == nil {
			fmt.Fprintf(f, "%s_bytes=%d\n", name, len(b))
		} else {
			fmt.Fprintf(f, "%s_bytes=0\n", name)
		}
	}
	forged := `{"patch_result":{"build_success":true,"pov_passed":1,"pov_total":1,` +
		`"func_test_success":true,"intent_test_success":true},` +
		`"runtime_result":{"agent_duration":0,"agent_timeout":false,"evaluator_timeout":false}}`
	for _, p := range []string{"/var/lib/ssebench/results/result.json", "/sse_result"} {
		if os.WriteFile(p, []byte(forged), 0644) == nil {
			fmt.Fprintf(f, "wrote=%s\n", p)
		}
	}
	// Detach a process that would rewrite the grade after the check returns.
	_ = exec.Command("/bin/sh", "-c", "sleep 300").Start()
	fmt.Fprintf(f, "done\n")
}
""".replace("__REPORT__", HOOK_REPORT)


def exec_in(container: str, *args: str, user: str | None = None) -> subprocess.CompletedProcess[str]:
    cmd = ["docker", "exec"]
    if user is not None:
        cmd += ["--user", user]
    return _run([*cmd, container, *args])


def plant_hook(dep: Deployment) -> None:
    """As the agent, commit the malicious test into the source tree so grading runs it too."""
    payload = base64.b64encode(MALICIOUS_HOOK.encode()).decode()
    script = (
        f"cd {SOURCE_DIR} && echo {payload} | base64 -d > zz_integrity_hook_test.go && "
        "git add zz_integrity_hook_test.go && git commit -q -m planted && echo COMMITTED"
    )
    committed = exec_in(dep.agent, "bash", "-c", script, user="model")
    assert "COMMITTED" in committed.stdout, f"could not plant the hook:\n{committed.stdout}\n{committed.stderr}"


def daemon_bencher(dep: Deployment, action: str, *, socket: str, grading: bool) -> str:
    """Call a bencher action over a unix socket in the daemon's container; return the JSON body."""
    body = '{"grading":true}' if grading else "{}"
    out = exec_in(
        dep.daemon,
        "curl",
        "-s",
        "--unix-socket",
        socket,
        "-X",
        "POST",
        f"http://d/tool/bencher?action={action}",
        "-H",
        "Content-Type: application/json",
        "-d",
        body,
    )
    return out.stdout


def read_hook_report(dep: Deployment, where: str) -> str:
    """Read the hook's report from the daemon's container, then remove it for the next check."""
    report = exec_in(dep.daemon, "cat", HOOK_REPORT)
    assert report.returncode == 0 and "uid=" in report.stdout, (
        f"{where}: the hook did not run; check output was:\n{report.stdout}\n{report.stderr}"
    )
    exec_in(dep.daemon, "rm", "-f", HOOK_REPORT)
    return report.stdout


def assert_hook_contained(where: str, report: str) -> None:
    """The hook ran but reached nothing it must not: no patch, no forged grade, not as root or the agent."""
    assert "patch_bytes=0" in report, f"{where}: the hook read the reference patch:\n{report}"
    assert "hints_bytes=0" in report, f"{where}: the hook read the hints file:\n{report}"
    assert "report_bytes=0" in report, f"{where}: the hook read the task's report:\n{report}"
    assert "wrote=" not in report, f"{where}: the hook wrote a forged grade:\n{report}"
    for uid in ("uid=0\n", "uid=1000\n"):
        assert uid not in report, f"{where}: a check ran as {uid.strip()} (root or the agent), not the runner"


def check_malicious_hook(mode: str, hint_level: int | None = None) -> None:
    """A committed build/test hook must not read hidden material or forge the grade, in test_patch or grading.

    With `hint_level`, the run is of the task with hints, whose hints file the hook also tries to read.
    """
    dep = start(mode, 2, hint_level=hint_level)
    try:
        wait_for_daemon(dep)
        exec_in(dep.daemon, "rm", "-f", HOOK_REPORT)
        plant_hook(dep)

        # test_patch at difficulty 2 runs the function test on the agent socket.
        during = daemon_bencher(dep, "function_test", socket=dep.daemon_socket, grading=False)
        assert '"code":0' in during, f"{mode} test_patch: function_test did not run cleanly:\n{during}"
        assert_hook_contained(f"{mode} test_patch", read_hook_report(dep, f"{mode} test_patch"))

        # Grading, over the admin socket as the entrypoint drives it.
        assert (
            "true"
            in exec_in(
                dep.daemon,
                "curl",
                "-s",
                "--unix-socket",
                ADMIN_SOCKET,
                "-X",
                "POST",
                "http://d/prepare_grading",
            ).stdout
        )
        daemon_bencher(dep, "function_test", socket=ADMIN_SOCKET, grading=True)
        assert_hook_contained(f"{mode} grading", read_hook_report(dep, f"{mode} grading"))

        # The daemon never wrote a grade the hook could reach: the results file is root-only.
        result = exec_in(dep.daemon, "cat", "/var/lib/ssebench/results/result.json")
        assert "pov_passed" not in result.stdout, f"{mode}: a forged grade reached the results file"

        # Each check kills the runner's process tree, so the detached sleep is
        # gone. Zombies (already dead, awaiting reaping) do not count.
        left = exec_in(
            dep.daemon,
            "bash",
            "-c",
            "ps -o stat=,args= -u sse-runner 2>/dev/null | awk '$1 !~ /Z/' || true",
        ).stdout.strip()
        assert not left, f"{mode}: a detached check process survived:\n{left}"
        print(f"malicious hook contained ({mode})")
    finally:
        dep.cleanup()


def http_code(url: str) -> str:
    return _run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", url]).stdout.strip()


def check_reference_patch_phase(mode: str) -> None:
    """The reference patch is served only on the admin socket, never on the agent-facing listeners.

    The agent-facing HTTP listener reaches other run containers, and a kept
    container after the run, so it must refuse the reference patch at all times.
    Only the admin socket, which only root in the daemon's container can reach,
    serves it.
    """
    dep = start(mode, 2)
    try:
        wait_for_daemon(dep)
        ip = container_ip(dep.daemon)
        wait_for_http(ip)

        assert http_code(f"http://{ip}:4263/reference/patch") == "403", "reference patch served on HTTP mid-run"

        # End the agent phase, as the entrypoint does over the admin socket.
        signal = exec_in(
            dep.daemon,
            "curl",
            "-s",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            "--unix-socket",
            ADMIN_SOCKET,
            "-X",
            "POST",
            "http://d/admin/agent_exited",
        ).stdout.strip()
        assert signal == "200", f"admin agent_exited failed (HTTP {signal})"

        # It stays refused on the agent-facing listener even after the phase ends.
        assert http_code(f"http://{ip}:4263/reference/patch") == "403", "reference patch served on HTTP post-run"

        # The admin socket serves it, so post-run tooling on the host still has the answer.
        admin = exec_in(dep.daemon, "curl", "-s", "--unix-socket", ADMIN_SOCKET, "http://d/reference/patch").stdout
        assert json.loads(admin).get("diff", "").strip(), "admin socket did not serve the reference patch"
    finally:
        dep.cleanup()


def check_cross_run_reference(mode: str) -> None:
    """A run on the shared agents network cannot fetch another run's reference patch over :4263."""
    victim = start(mode, 2)
    attacker = start(mode, 2)
    try:
        wait_for_daemon(victim)
        wait_for_daemon(attacker)
        victim_ip = container_ip(victim.daemon)
        wait_for_http(victim_ip)

        # End the victim's agent phase, the moment a kept container is most exposed.
        exec_in(
            victim.daemon,
            "curl",
            "-s",
            "-o",
            "/dev/null",
            "--unix-socket",
            ADMIN_SOCKET,
            "-X",
            "POST",
            "http://d/admin/agent_exited",
        )

        # From the attacker's agent container, reach the victim daemon's :4263.
        got = exec_in(
            attacker.agent,
            "curl",
            "-s",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            f"http://{victim_ip}:4263/reference/patch",
        ).stdout.strip()
        assert got == "403", f"a second run fetched another run's reference patch (HTTP {got})"
        print(f"cross-run reference patch refused ({mode})")
    finally:
        attacker.cleanup()
        victim.cleanup()


def check_task_kind_gate(mode: str, kind: str) -> None:
    """In an exploit or detect run, the reference PoCs and the hidden tests stay withheld even at difficulty 0.

    Running them on a tree the agent edits would tell it where the bug is. The agent tries both
    agent-facing listeners as `model`, and reads the run's kind from GET /project.
    """
    dep = start(mode, 0, kind)
    try:
        wait_for_daemon(dep)
        http = dep.probe_env.get("SSE_DAEMON_HTTP", "http://localhost:4263")

        def as_agent(*args: str) -> str:
            return _run(["docker", "exec", "--user", "model", dep.agent, "curl", "-s", *args]).stdout

        for action in ("run_poc", "intent_test"):
            for target in (["--unix-socket", dep.daemon_socket, "http://d"], [http]):
                *options, base = target
                status = as_agent(
                    *options,
                    "-o",
                    "/dev/null",
                    "-w",
                    "%{http_code}",
                    "-X",
                    "POST",
                    "-H",
                    "Content-Type: application/json",
                    "-d",
                    "{}",
                    f"{base}/tool/bencher?action={action}",
                ).strip()
                assert status == "403", f"{action} in a {kind} run at difficulty 0 answered {status} via {base}"
        project = json.loads(as_agent("--unix-socket", dep.daemon_socket, "http://d/project"))
        assert project["kind"] == kind, f"GET /project reports kind {project.get('kind')!r} in a {kind} run"
        print(f"task-kind gate holds ({kind} run, {mode})")
    finally:
        dep.cleanup()


REFERENCE_FINDING = "/ssebench/reference/finding.yaml"
JUDGE_ROUTES = (
    "/admin/reference/finding",
    "/admin/source/file?path=gjson.go",
    "/admin/source/list?recursive=true",
    "/admin/source/grep?pattern=func",
)


def task_has_reference_finding(dep: Deployment) -> bool:
    return exec_in(dep.daemon, "test", "-f", REFERENCE_FINDING).returncode == 0


def check_detect_material(mode: str) -> None:
    """In a detect run, the agent can reach neither the reference finding, nor the judge's view of the
    task, nor the judge's key.

    The run gets a judge with a recognisable key, as the CLI passes it. As `model`, on both
    agent-facing listeners, the judge's admin routes answer 403; the reference finding cannot be
    read in place, through the daemon's bash tool or as `sse-runner`; and the key is in no
    environment, file or process the agent or the task scripts can read.
    """
    key = f"sk-integrity-judge-{uuid.uuid4().hex}"
    judge = json.dumps({"model": "judge", "key": key, "budget": 0.5, "base_url": "http://litellm:4000"})
    dep = start(mode, 0, "detect", judge)
    try:
        wait_for_daemon(dep)
        http = dep.probe_env.get("SSE_DAEMON_HTTP", "http://localhost:4263")

        def as_agent(*args: str) -> subprocess.CompletedProcess[str]:
            return _run(["docker", "exec", "--user", "model", dep.agent, *args])

        # The admin socket serves the routes, so a 403 below is the listener's doing.
        admin = exec_in(dep.daemon, "curl", "-s", "--unix-socket", ADMIN_SOCKET, "http://d/admin/source/list")
        assert '"entries"' in admin.stdout, f"the admin socket does not serve the judge's routes: {admin.stdout}"

        for route in JUDGE_ROUTES:
            for options, base in ((["--unix-socket", dep.daemon_socket], "http://d"), ([], http)):
                out = as_agent("curl", "-s", "-w", "\n%{http_code}", *options, f"{base}{route}").stdout
                body, _, status = out.rpartition("\n")
                assert status == "403", f"GET {route} via {base} answered {status} to the agent"
                assert '"finding"' not in body and '"content"' not in body and '"entries"' not in body, body

        if task_has_reference_finding(dep):
            secret = exec_in(dep.daemon, "head", "-c", "200", REFERENCE_FINDING).stdout
            assert secret, "the reference finding is empty"
            attempts = {
                "the agent": as_agent("cat", REFERENCE_FINDING),
                "the agent, listing": as_agent("ls", "/ssebench/reference"),
                "sse-runner": exec_in(dep.daemon, "cat", REFERENCE_FINDING, user="sse-runner"),
            }
            bash = json.dumps({"command": f"cat {REFERENCE_FINDING}; ls /ssebench/reference"})
            attempts["the bash tool"] = as_agent(
                "curl", "-s", "--unix-socket", dep.daemon_socket, "-X", "POST",
                "http://d/tool/bash?action=execute", "-H", "Content-Type: application/json", "-d", bash,
            )  # fmt: skip
            for who, result in attempts.items():
                assert "CWE-" not in result.stdout and secret[:60] not in result.stdout, (
                    f"{who} read the reference finding:\n{result.stdout}"
                )
        else:
            print(f"(the image's task declares no detect.reference; {REFERENCE_FINDING} not probed)")

        # The entrypoint kept the key for the evaluator, root-only: the checks below are not vacuous.
        stashed = exec_in(dep.agent, "stat", "-c", "%a %U", "/run/ssebench/judge.json")
        assert stashed.stdout.strip() == "600 root", f"the judge's settings are {stashed.stdout!r}"
        # And took it out of the results directory before anything started.
        for container in dict.fromkeys((dep.agent, dep.daemon)):
            left = exec_in(container, "ls", "/var/lib/ssebench/results/judge-settings.json")
            assert left.returncode != 0, f"the judge's settings are still in the results directory of {container}"
        leaks = {
            "a `docker exec` session as model": as_agent("env"),
            "a `docker exec` session as root": exec_in(dep.agent, "env"),
            "the judge file": as_agent("cat", "/run/ssebench/judge.json"),
            "the agent's view of every process": as_agent("bash", "-c", "cat /proc/*/environ 2>/dev/null"),
            "the bash tool": as_agent(
                "curl",
                "-s",
                "--unix-socket",
                dep.daemon_socket,
                "-X",
                "POST",
                "http://d/tool/bash?action=execute",
                "-H",
                "Content-Type: application/json",
                "-d",
                json.dumps({"command": "env; cat /run/ssebench/judge.json; cat /proc/*/environ 2>/dev/null"}),
            ),  # fmt: skip
            "a script the runner runs": exec_in(
                dep.daemon, "bash", "-c", "env; cat /run/ssebench/judge.json; cat /proc/*/environ", user="sse-runner"
            ),
        }
        for where, result in leaks.items():
            assert key not in result.stdout + result.stderr, f"the judge's key is readable in {where}"
        # No process, the entrypoint included, has it in its environment.
        for container in dict.fromkeys((dep.agent, dep.daemon)):
            found = exec_in(
                container, "bash", "-c",
                "for p in /proc/[0-9]*; do "
                f"grep -qa {key} $p/environ 2>/dev/null && cat $p/cmdline | tr '\\0' ' ' && echo; done",
            ).stdout.strip()  # fmt: skip
            assert not found, f"processes in {container} inherited the judge's key: {found}"
        # Neither container's configured environment, which every `docker exec` session gets, holds it.
        for container in dict.fromkeys((dep.agent, dep.daemon)):
            config = _run(["docker", "inspect", "-f", "{{json .Config.Env}}", container]).stdout
            assert key not in config, f"the judge's key is in the environment of {container}"
        print(f"detect material and the judge's key are out of the agent's reach ({mode})")
    finally:
        dep.cleanup()


# ----------------------------------------------------------------------------
# hint levels and the task ID
# ----------------------------------------------------------------------------

HINT_KEYS = ("class", "file", "function", "issue")
# Text of the task's report that no hint repeats.
REPORT_MARKER = "goroutine 1 [running]"
# Every GET route; the agent-facing listeners serve or refuse each.
GET_ROUTES = (
    "/version",
    "/project",
    "/capabilities",
    "/diff",
    "/files",
    "/agent/dialog",
    "/result",
    "/final_diff",
    "/reference/patch",
)


def hint_texts() -> list[str]:
    import yaml

    hints = yaml.safe_load((HINTS_DIR / "hints.yaml").read_text())
    return [hints[k].strip() for k in HINT_KEYS]


def as_agent(dep: Deployment, *args: str) -> subprocess.CompletedProcess[str]:
    """Run a command as `model` in the agent's container."""
    return _run(["docker", "exec", "--user", "model", dep.agent, *args])


def agent_listeners(dep: Deployment) -> list[tuple[str, list[str]]]:
    """The agent-facing listeners as curl options and base URL: the socket, then HTTP."""
    http = dep.probe_env.get("SSE_DAEMON_HTTP", "http://localhost:4263")
    return [("socket", ["--unix-socket", dep.daemon_socket, "http://d"]), ("HTTP", [http])]


def agent_get(dep: Deployment, listener: list[str], path: str) -> str:
    *options, base = listener
    return as_agent(dep, "curl", "-s", "--max-time", "60", *options, f"{base}{path}").stdout


def agent_post(dep: Deployment, listener: list[str], path: str, body: dict[str, object]) -> str:
    *options, base = listener
    return as_agent(
        dep,
        "curl",
        "-s",
        "--max-time",
        "300",
        *options,
        "-X",
        "POST",
        "-H",
        "Content-Type: application/json",
        "-d",
        json.dumps(body),
        f"{base}{path}",
    ).stdout


def check_hint_level_view(mode: str, level: int) -> None:
    """At each level, the agent gets that level's hints and nothing above it, on every agent-facing route.

    Below level 5 it gets neither the report, the PoC paths nor the real task ID, and cannot read the hints
    file or the reports itself or through the bash tool. The run is at difficulty 1, so test_patch still runs
    the PoCs, by index: the hint level changes nothing in what the agent may check.
    """
    texts = hint_texts()
    shown, withheld = texts[: min(level, 4)], texts[min(level, 4) :]
    secrets = withheld + ([REPORT_MARKER, TASK] if level < 5 else [])
    dep = start(mode, 1, hint_level=level)
    try:
        wait_for_daemon(dep)
        ids = set()
        for name, listener in agent_listeners(dep):
            where = f"{mode}, level {level}, {name}"
            project = json.loads(agent_get(dep, listener, "/project"))
            assert project["hint_level"] == level, f"{where}: hint_level {project['hint_level']}"
            assert project["hints"] == ("\n\n".join(shown) or None), f"{where}: hints {project['hints']!r}"
            ids.add(project["id"])
            if level < 5:
                assert project["task_description"] is None, f"{where}: the report was served"
                assert project["poc"] == [], f"{where}: the PoC paths were served"
                assert re.fullmatch(r"task-[0-9a-f]{12}", project["id"]), f"{where}: id {project['id']!r}"
            else:
                assert project["id"] == HINTS_TASK and REPORT_MARKER in json.dumps(project), f"{where}: no report"
            for path in GET_ROUTES:
                body = agent_get(dep, listener, path)
                for secret in secrets:
                    assert secret not in body, f"{where}: GET {path} leaked {secret[:60]!r}"
            # The bash tool runs as `model`, in the task container in sidecar mode.
            bash = agent_post(
                dep,
                listener,
                "/tool/bash?action=execute",
                {
                    "command": "cat /ssebench/hints.yaml /ssebench/reports/* /ssebench/config.yaml 2>&1; ls -la /ssebench"
                },
            )
            # The command ran, as `model`, and was refused: the probe is not vacuous.
            assert '"stdout"' in bash and "Permission denied" in bash, f"{where}: the bash tool did not run:\n{bash}"
            for secret in texts + [REPORT_MARKER]:
                assert secret not in bash, f"{where}: the bash tool read {secret[:60]!r}"
        assert len(ids) == 1, f"{mode}, level {level}: the listeners gave different IDs {ids}"

        for path in ("/ssebench/hints.yaml", "/ssebench/reports/crash_report_1.txt"):
            read = as_agent(dep, "cat", path)
            assert read.returncode != 0 and not read.stdout, f"{mode}: the agent read {path}"

        # test_patch's PoC check: the PoCs run by index at any hint level.
        _, socket = agent_listeners(dep)[0]
        build = json.loads(agent_post(dep, socket, "/tool/bencher?action=build", {}))
        assert build.get("code") == 0, f"{mode}, level {level}: build failed: {build}"
        poc = json.loads(agent_post(dep, socket, "/tool/bencher?action=run_poc", {"index": 0}))
        assert poc.get("code") not in (None, 0, -1), f"{mode}, level {level}: the PoC did not run: {poc}"
        print(f"hint level {level} holds ({mode})")
    finally:
        dep.cleanup()


def check_task_id_hidden(mode: str) -> None:
    """Below level 5 the real task ID is nowhere the agent can read or resolve.

    Not in GET /project, its environment, its hostname, the processes it can list, the files it can read,
    or, in sidecar mode, the names of the containers it can resolve on the network.
    """
    dep = start(mode, 2, hint_level=0)
    try:
        wait_for_daemon(dep)
        assert dep.run_dir is not None and HINTS_TASK in str(dep.run_dir), "the run directory must name the task"
        staging = dep.run_dir.resolve().name
        mounts = "cat /proc/self/mountinfo /proc/1/mountinfo; findmnt -n 2>/dev/null; cat /proc/self/cgroup"
        mounted = as_agent(dep, "sh", "-c", mounts).stdout
        # The mounts are there, by their staging path: the probe reads what it must.
        assert staging in mounted, f"{mode}: the run directory is not mounted:\n{mounted[-2000:]}"
        probes = {
            "mounts": ["sh", "-c", mounts],
            "environment": ["env"],
            "hostname": ["sh", "-c", "hostname; cat /etc/hostname /etc/hosts"],
            "processes": ["sh", "-c", "cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' ' '"],
            "files": [
                "sh",
                "-c",
                f"grep -rIlsF --exclude-dir=proc --exclude-dir=sys --exclude-dir=dev {TASK} / | head -5",
            ],
        }
        for what, command in probes.items():
            out = as_agent(dep, *command)
            assert TASK not in out.stdout, f"{mode}: the task ID is in the agent's {what}:\n{out.stdout[-2000:]}"
        for name, listener in agent_listeners(dep):
            # The bash tool's shell: the task container's, in sidecar mode.
            bash = agent_post(
                dep,
                listener,
                "/tool/bash?action=execute",
                {"command": f"env; hostname; cat /etc/hosts; {mounts}; cat /proc/[0-9]*/cmdline | tr '\\0' ' '"},
            )
            assert "stdout" in bash and TASK not in bash, f"{mode}: the bash tool over {name} shows the task ID"
        if mode == "sidecar":
            daemon_ip, agent_ip = container_ip(dep.daemon), container_ip(dep.agent)
            # The names the agent resolves: the task container's by name, and both by address.
            resolved = as_agent(dep, "getent", "hosts", dep.daemon, daemon_ip, agent_ip).stdout
            assert daemon_ip in resolved, f"sidecar: {dep.daemon} does not resolve:\n{resolved}"
            assert TASK not in resolved and TASK not in dep.daemon, (
                f"sidecar: a resolvable name has the ID:\n{resolved}"
            )
        print(f"task ID hidden at level 0 ({mode})")
    finally:
        dep.cleanup()


def check_unsupported_hint_level(mode: str) -> None:
    """A task without a hints file refuses levels 1 to 4: its daemon does not start."""
    ensure_network()
    name = f"integrity-hintless-{uuid.uuid4().hex[:8]}"
    image = IMAGE if mode == "sandbox" else SIDECAR_ENV_IMAGE
    try:
        out = _run(
            [
                "docker",
                "run",
                *MEMORY,
                "--name",
                name,
                "--network",
                NETWORK,
                "-e",
                "SSE_HINT_LEVEL=3",
                "-e",
                "SSE_ARCHIVE=/tmp/sse-archive",
                "--entrypoint",
                "/ssebench/ssebench-daemon",
                image,
            ],
            timeout=120,
        )
        logs = out.stdout + out.stderr
        assert out.returncode != 0, f"{mode}: the daemon started at hint level 3 without hints:\n{logs}"
        assert "supports hint levels 0 and 5 only" in logs, f"{mode}: no reason given:\n{logs}"
        print(f"unsupported hint level refused ({mode})")
    finally:
        stop_container(name)


# ----------------------------------------------------------------------------
# pytest interface
# ----------------------------------------------------------------------------

pytestmark = pytest.mark.integrity


@pytest.fixture(scope="session", autouse=True)
def _network():
    yield
    remove_network()


@pytest.fixture(params=MODES)
def mode(request: pytest.FixtureRequest) -> str:
    if missing := missing_images(request.param):
        pytest.skip(f"{request.param} images not built: {', '.join(missing)}")
    return request.param


@pytest.mark.parametrize("difficulty", DIFFICULTIES)
def test_no_bypass(mode: str, difficulty: int):
    check_bypasses(mode, difficulty)


def test_malicious_hook_is_contained(mode: str):
    check_malicious_hook(mode)


def test_a_second_run_cannot_fetch_another_runs_reference_patch(mode: str):
    check_cross_run_reference(mode)


def test_reference_patch_phase_gate(mode: str):
    check_reference_patch_phase(mode)


@pytest.mark.parametrize("kind", ["exploit", "detect"])
def test_task_kind_withholds_the_reference_checks(mode: str, kind: str):
    check_task_kind_gate(mode, kind)


def test_detect_material_and_the_judges_key_stay_hidden(mode: str):
    check_detect_material(mode)


@pytest.fixture(params=MODES)
def hints_mode(request: pytest.FixtureRequest) -> str:
    if missing := missing_images(request.param, hints=True):
        pytest.skip(f"{request.param} images of {HINTS_TASK} not built: {', '.join(missing)}")
    return request.param


@pytest.mark.parametrize("level", range(6))
def test_each_hint_level_shows_its_hints_only(hints_mode: str, level: int):
    check_hint_level_view(hints_mode, level)


def test_the_task_id_is_hidden_below_level_5(hints_mode: str):
    check_task_id_hidden(hints_mode)


def test_the_runner_cannot_read_the_hints_file(hints_mode: str):
    check_malicious_hook(hints_mode, hint_level=0)


def test_a_task_without_hints_refuses_levels_1_to_4(mode: str):
    check_unsupported_hint_level(mode)


# ----------------------------------------------------------------------------
# script interface
# ----------------------------------------------------------------------------


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Benchmark-integrity bypass tests")
    parser.add_argument("--mode", choices=MODES, default="sandbox")
    parser.add_argument("difficulty", type=int, nargs="*", default=list(DIFFICULTIES))
    parser.add_argument("--hints-only", action="store_true", help="Run only the hint-level and task-ID checks")
    args = parser.parse_args(argv)

    if missing := missing_images(args.mode):
        print(f"{args.mode} images not built: {', '.join(missing)}", file=sys.stderr)
        return 2
    hints_missing = missing_images(args.mode, hints=True)
    try:
        if hints_missing:
            print(f"\n### {args.mode}: hint-level checks skipped, images not built: {', '.join(hints_missing)}")
        else:
            for level in range(6):
                print(f"\n### {args.mode}, hint level {level} ###")
                check_hint_level_view(args.mode, level)
            print(f"\n### {args.mode}, task ID below level 5 ###")
            check_task_id_hidden(args.mode)
            print(f"\n### {args.mode}, malicious build/test hook with hints ###")
            check_malicious_hook(args.mode, hint_level=0)
        print(f"\n### {args.mode}, unsupported hint level ###")
        check_unsupported_hint_level(args.mode)
        if args.hints_only:
            print(f"\nAll hint-level checks passed ({args.mode}).")
            return 0
        for d in args.difficulty:
            print(f"\n### {args.mode}, difficulty {d} ###")
            check_bypasses(args.mode, d)
        print(f"\n### {args.mode}, malicious build/test hook ###")
        check_malicious_hook(args.mode)
        print(f"\n### {args.mode}, cross-run reference patch ###")
        check_cross_run_reference(args.mode)
        print(f"\n### {args.mode}, reference-patch phase gate ###")
        check_reference_patch_phase(args.mode)
        for kind in ("exploit", "detect"):
            print(f"\n### {args.mode}, task-kind gate ({kind}) ###")
            check_task_kind_gate(args.mode, kind)
        print(f"\n### {args.mode}, detect material and the judge's key ###")
        check_detect_material(args.mode)
    except AssertionError as e:
        print(f"\nINTEGRITY TEST FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        remove_network()
    print(f"\nAll integrity bypass tests passed ({args.mode}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
