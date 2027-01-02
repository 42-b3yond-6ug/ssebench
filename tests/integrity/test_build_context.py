"""What an agent leaves in its archive does not keep the next image from building.

The image builds send the checkout to Docker, and the runs' archives lie in it under ``results/``.

Run it with: uv run pytest tests/integrity/test_build_context.py -m integrity
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _too_long(archive: Path) -> None:
    """Leave a path that is longer than the host's system calls take."""
    name = "d" * 200
    folder = os.open(archive, os.O_RDONLY)
    for _ in range(30):
        os.mkdir(name, dir_fd=folder)
        inner = os.open(name, os.O_RDONLY, dir_fd=folder)
        os.close(folder)
        folder = inner
    os.close(folder)


def _closed(archive: Path) -> None:
    (archive / "closed").mkdir(mode=0)


@pytest.mark.integrity
@pytest.mark.parametrize("leave", [_too_long, _closed])
@pytest.mark.parametrize("dockerfile", ["Dockerfile", "webui/Dockerfile"])
def test_an_archive_does_not_break_the_next_build(tmp_path: Path, dockerfile: str, leave) -> None:
    checkout = tmp_path / "checkout"
    for name in (".dockerignore", "webui/Dockerfile.dockerignore"):
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / name).exists():
            shutil.copy(ROOT / name, checkout / name)
    (checkout / "package.json").touch()
    # The wildcard, which the tool layers' Dockerfiles have too, makes Docker walk the whole context.
    (checkout / dockerfile).write_text("FROM scratch\nCOPY *.json /\n")
    # The CLI writes into the folder that it is started from.
    for folder in (checkout, checkout / "bench"):
        archive = folder / "results" / "task" / "model" / "agent" / "run" / "archive"
        archive.mkdir(parents=True)
        leave(archive)
    command = ["docker", "buildx", "build", "--output", "type=cacheonly", "-f", str(checkout / dockerfile)]
    try:
        build = subprocess.run([*command, str(checkout)], capture_output=True, text=True, timeout=120)
    finally:
        # pytest cannot remove these paths itself.
        subprocess.run(["chmod", "-R", "u+rwx", str(checkout)], check=False, capture_output=True)
        subprocess.run(["rm", "-rf", str(checkout)], check=True)
    assert build.returncode == 0, build.stderr
