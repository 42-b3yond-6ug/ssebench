"""check.sh with stubs in place of the tools it starts."""

import os
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest

BASH = shutil.which("bash") or "bash"  # not /usr/bin/env, which a Nix build does not have
SCRIPT = Path(__file__).with_name("check.sh")
LINES = 20_000

Stub = Callable[[str, str], None]


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Stub:
    """Put a shell script in front of a tool."""
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    def write(tool: str, script: str) -> None:
        path = tmp_path / tool
        _ = path.write_text(f"#!{BASH}\n{script}\n")
        path.chmod(0o755)

    return write


def check(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([BASH, SCRIPT, *args], capture_output=True, text=True, timeout=60)


def test_checks_that_pass_print_one_line_each(stub: Stub) -> None:
    stub("cargo", "echo 'test result: ok. 7 passed'")
    stub("go", "echo noise")
    done = check("test", "rust", "go")

    assert done.returncode == 0, done.stderr
    assert sorted(line.split()[0] for line in done.stdout.splitlines()) == ["ok", "ok", "test"]
    assert "7 passed" in done.stdout and "noise" not in done.stdout


def test_the_outputs_of_checks_that_fail_together_do_not_mix(stub: Stub) -> None:
    for tool in ("cargo", "go"):
        stub(tool, f"seq -f '{tool} %.0f' {LINES}; exit 1")
    # Nobody reads at first, so that both have ended and wait for room in the pipe.
    command = f"set -o pipefail; bash '{SCRIPT}' test rust go | {{ sleep 1; cat; }}"
    done = subprocess.run([BASH, "-c", command], capture_output=True, text=True, timeout=60)

    assert done.returncode == 1
    assert done.stderr.strip() in ("Failed: cargo test, go test", "Failed: go test, cargo test")
    for tool in ("cargo", "go"):
        assert "\n".join(f"{tool} {i}" for i in range(1, LINES + 1)) in done.stdout


# Kills the shells above a tool, as far up as the one that runs the check.
KILL_RUNNER = """pid=$PPID
while ps -ww -o args= -p "$pid" | grep -q '^[^ ]*bash .*--one'; do
    shells+=" $pid"
    pid=$(ps -o ppid= -p "$pid" | tr -d ' ')
done
kill -9 $shells"""


def test_a_check_that_was_killed_is_not_taken_for_a_pass(stub: Stub) -> None:
    stub("cargo", KILL_RUNNER)
    done = check("test", "rust")

    assert done.returncode == 1
    assert "Did not finish: cargo test" in done.stderr


def test_an_install_that_was_killed_is_not_taken_for_a_pass(stub: Stub) -> None:
    stub("bun", KILL_RUNNER)
    stub("go", "")
    done = check("test", "webui", "go")

    assert done.returncode == 1
    assert "ok    go test" in done.stdout and "passed in" not in done.stdout
    assert "Not run without bun's packages: bun test" in done.stderr


def test_without_bun_packages_the_other_checks_still_run(stub: Stub) -> None:
    stub("bun", "echo no network; exit 1")
    stub("go", "")
    done = check("test", "webui", "go")

    assert done.returncode == 1
    assert "no network" in done.stdout and "ok    go test" in done.stdout
    assert done.stderr.splitlines() == ["", "Failed: bun install", "Not run without bun's packages: bun test"]


def test_bun_alone_without_its_packages_fails(stub: Stub) -> None:
    stub("bun", "exit 1")
    done = check("test", "webui")

    assert done.returncode == 1 and "Failed: bun install" in done.stderr


def test_a_frozen_lockfile_of_the_caller_is_no_conflict(stub: Stub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UV_FROZEN", "1")
    stub("uv", '[ -z "${UV_FROZEN+set}" ] && [ "$UV_LOCKED" = 1 ]')

    assert check("check", "dataset").returncode == 0


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_ends_the_running_checks(stub: Stub, tmp_path: Path, sent: signal.Signals) -> None:
    alive = tmp_path / "alive"
    stub("cargo", f"echo $$ > {alive}.new; mv {alive}.new {alive}; exec sleep 60")
    script = subprocess.Popen(
        [BASH, SCRIPT, "test", "rust"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # A shell cannot trap a signal that it was started to ignore, as `pytest &` in a script does.
        preexec_fn=lambda: signal.signal(sent, signal.SIG_DFL),
    )
    wait_until(alive.exists)
    pid = int(alive.read_text())
    script.send_signal(sent)

    assert script.wait(timeout=10) == (130 if sent is signal.SIGINT else 143)
    wait_until(lambda: not running(pid))


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "nothing happened in 10 s"
        time.sleep(0.05)


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
