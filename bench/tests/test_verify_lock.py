"""The lock and the log directory of `just verify`, with the real script in a directory of its own and a stand-in for `docker`."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "tools" / "verify" / "verify.sh"
# A Nix build has no /usr/bin/env.
BASH = shutil.which("bash") or "bash"

# The first verification stays in its part until `go` exists. The part then ends, because no daemon answers.
DOCKER = (
    f"#!{BASH}\n"
    + """\
if [ "$VERIFY_ID" = first ]; then
    touch "$WAIT/started"
    until [ -e "$WAIT/go" ]; do sleep 0.05; done
fi
exit 1
"""
)


def test_two_verifications_in_one_checkout_need_two_ids(tmp_path: Path) -> None:
    script, docker = tmp_path / "tools" / "verify" / "verify.sh", tmp_path / "bin" / "docker"
    script.parent.mkdir(parents=True)
    docker.parent.mkdir()
    # The script starts itself for each part.
    _ = script.write_text(SCRIPT.read_text().replace("#!/usr/bin/env bash", f"#!{BASH}", 1))
    script.chmod(0o755)
    _ = docker.write_text(DOCKER)
    docker.chmod(0o755)
    # Nothing to install: the directory holds no project.
    (docker.parent / "uv").symlink_to(shutil.which("true") or pytest.fail("no `true`"))
    env = {**os.environ, "PATH": f"{docker.parent}:{os.environ['PATH']}", "WAIT": str(tmp_path)}

    def verify(name: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            ["bash", str(script), "sdk"],
            env={**env, "VERIFY_ID": name},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    first = verify("first")
    try:
        deadline = time.monotonic() + 20
        while not (tmp_path / "started").exists():
            assert time.monotonic() < deadline and first.poll() is None
            time.sleep(0.05)

        again, _ = (same := verify("first")).communicate(timeout=20)
        other, _ = (second := verify("second")).communicate(timeout=20)
    finally:
        (tmp_path / "go").touch()
        output, _ = first.communicate(timeout=20)

    assert same.returncode == 1 and "another just verify" in again
    assert second.returncode == 0, other
    assert first.returncode == 0, output
    assert len(list((tmp_path / ".verify").glob("2*/sdk.status"))) == 2


def test_a_log_directory_that_cannot_be_made_ends_the_verification(tmp_path: Path) -> None:
    script, tools = tmp_path / "tools" / "verify" / "verify.sh", tmp_path / "bin"
    script.parent.mkdir(parents=True)
    tools.mkdir()
    _ = shutil.copy(SCRIPT, script)
    real = shutil.which("mkdir") or pytest.fail("no `mkdir`")
    mkdir = tools / "mkdir"
    _ = mkdir.write_text(
        f'#!/bin/sh\ncase "$*" in */.verify/2*) echo "No space left on device" >&2; exit 1 ;; esac\nexec {real} "$@"\n'
    )
    mkdir.chmod(0o755)
    for name in ("docker", "uv"):
        (tools / name).symlink_to(shutil.which("true") or pytest.fail("no `true`"))

    ended = subprocess.run(
        ["bash", str(script), "sdk"],
        env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "VERIFY_ID": "full"},
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert ended.returncode == 1
    assert "No space left on device" in ended.stderr
