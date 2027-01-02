"""Where the files of a run go under `results/`; the one place that knows the layout.

```
results/<task>/<model>/<agent>/<run-id>/     one directory per run
results/<task>/<model>/<agent>/latest        link to the newest of them
```

A run directory holds the container's outputs, `result.json` among them, and `summary.json`,
which `ssebench run` writes when the run is graded. Two runs of the same task, model and agent have
different run IDs, so neither replaces the other.
"""

import logging
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

RESULTS_DIR = "results"
"""The results directory, relative to the working directory of `ssebench run`."""
STAGING_DIR = ".staging"
"""Where a run's directory lives while its container runs, under the results directory; see `staging_dir`."""
SUMMARY_FILE = "summary.json"
LATEST = "latest"
"""The link that names the newest run directory of a task, model and agent."""


def new_run_id(now: datetime | None = None) -> str:
    """A run ID for a run that was not given one: the UTC time now and six random hex digits.

    IDs made this way sort in the order they were made.
    """
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    return f"{moment:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def group_dir(task: str, agent: str, model: str, root: Path = Path(RESULTS_DIR)) -> Path:
    """The directory of every run of `task` with `agent` and `model`."""
    return root / task / model / agent


def run_dir(task: str, agent: str, model: str, run_id: str, root: Path = Path(RESULTS_DIR)) -> Path:
    """The directory of one run."""
    return group_dir(task, agent, model, root) / run_id


def staging_dir(root: Path = Path(RESULTS_DIR)) -> Path:
    """A new directory for a run to write to while its container runs, named by random hex digits only.

    The container sees the host path of every bind mount in /proc/self/mountinfo, and the run directory's path
    names the task, which below hint level 5 the agent must not learn. So the container mounts this directory,
    and the run directory points at it until the run ends and it takes its place.
    """
    return root / STAGING_DIR / secrets.token_hex(8)


def summary_path(task: str, agent: str, model: str, run_id: str, root: Path = Path(RESULTS_DIR)) -> Path:
    """The run summary that `ssebench run` writes, a PerTaskEvaluationResult."""
    return run_dir(task, agent, model, run_id, root) / SUMMARY_FILE


def staged(link: Path) -> bool:
    """Whether the link `link` is a run directory whose container still runs."""
    return Path(os.readlink(link)).parent.name == STAGING_DIR


def find_summaries(root: Path) -> list[Path]:
    """The `summary.json` of every run directory under `root`, at any depth: a model name can hold '/'.

    The directory of a run whose container is kept is still a link into the staging directory. Other links are
    the user's, and the runs behind them are not counted once more.
    """
    found: list[Path] = []
    for directory, subdirectories, files in os.walk(root):
        if SUMMARY_FILE in files:
            found.append(Path(directory) / SUMMARY_FILE)
        if SUMMARY_FILE in files or "result.json" in files:
            # A run directory holds a container's output, not other runs.
            subdirectories.clear()
        subdirectories[:] = sorted(name for name in subdirectories if not name.startswith("."))
        for name in subdirectories:
            summary = Path(directory) / name / SUMMARY_FILE
            if summary.parent.is_symlink() and staged(summary.parent) and summary.is_file():
                found.append(summary)
    return sorted(found)


def mark_latest(directory: Path) -> None:
    """Point `latest`, beside the run directory `directory`, at it.

    The link is not inside the run directory, which a container writes to as root, so the host user
    can always replace it. Best effort: a file system without symbolic links loses the shortcut only.
    """
    link = directory.parent / LATEST
    scratch = directory.parent / f".{LATEST}.{os.getpid()}"
    try:
        scratch.unlink(missing_ok=True)
        scratch.symlink_to(directory.name)
        _ = scratch.replace(link)
    except OSError as e:
        logger.warning(f"Could not point {link} at {directory.name}: {e}")
        scratch.unlink(missing_ok=True)
