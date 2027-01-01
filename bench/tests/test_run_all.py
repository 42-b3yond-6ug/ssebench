"""The `just run-all` recipe, run as the Bash script it is, with a stand-in for `uv`."""

import os
import signal
import subprocess
import textwrap
from pathlib import Path

CHECKOUT = Path(__file__).parents[2]

# Lists two tasks. A run notes its task, then gets Ctrl+C with the whole process group and, like
# `ssebench run`, still ends with status 0.
UV = """\
#!/usr/bin/env bash
case "$*" in
    "run ssebench tasks list"*) printf 'TASK\\nfirst\\nsecond\\n' ;;
    "run ssebench run"*)
        echo "$7" >> "$RUNS"
        trap 'exit 0' INT
        kill -INT 0
        ;;
esac
"""


def recipe() -> str:
    """The body of the recipe: the indented lines after its name."""
    lines = (CHECKOUT / "just" / "bench.just").read_text().split("\nrun-all *args:\n")[1].splitlines()
    end = next(i for i, line in enumerate(lines) if line and not line.startswith(" "))
    return textwrap.dedent("\n".join(lines[:end]))


def test_ctrl_c_stops_the_remaining_tasks(tmp_path: Path) -> None:
    script, uv, runs = tmp_path / "run-all", tmp_path / "uv", tmp_path / "runs"
    _ = script.write_text(recipe())
    _ = uv.write_text(UV)
    uv.chmod(0o755)

    result = subprocess.run(
        ["bash", str(script), "--agent", "reference"],
        cwd=CHECKOUT,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNS": str(runs)},
        capture_output=True,
        text=True,
        timeout=30,
        start_new_session=True,
        # A shell's background job starts with Ctrl+C ignored, and its children inherit that.
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )

    assert runs.read_text().split() == ["first"], result.stderr
    assert result.returncode == 130
