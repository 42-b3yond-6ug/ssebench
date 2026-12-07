"""Grade a Harbor trial of an exported SSEBench task: the verifier's ``tests/test.sh`` runs this as root.

It runs in a fresh container of the task's tool image, which Harbor starts after the agent's
environment has stopped. Harbor uploads what the grader sidecar captured to ``CAPTURE``: the agent's
deliverable and ``capture.json``, which names it (see ``runtime/evaluator/capture.py``). This script
replays the deliverable through SSEBench's own runtime: the entrypoint, in ``sandbox`` mode, starts the
daemon on a pristine tree, runs a replay as the ``model`` user that puts the deliverable where the
agent left it, and runs the evaluator, which grades it as an SSEBench run grades it. The grade
becomes Harbor's reward: 1 when it passed, 0 when it failed. A trial that could not be graded gets no
reward and exits non-zero, so Harbor records a verifier error rather than a score.

The task's settings come from ``TASK``, which the export bakes into the verifier image, among them how a
``detect`` task is graded: by VulnGym's location match, offline, or by the judge. The judge's key comes
from the verifier's environment; it is written to the root-only results directory for the evaluator, as
the SSEBench CLI passes it, and removed from the environment of every process started here.

Only the standard library is used: it runs with the evaluator's Python.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

TASK = Path("/tests/task.json")
CAPTURE = Path("/var/lib/ssebench/capture")
RESULTS = Path("/var/lib/ssebench/results")
REPLAY = Path("/run/ssebench-replay")
LOGS = Path("/logs/verifier")
ARCHIVE = "/tmp/sse-archive"
ENTRYPOINT = "/usr/local/bin/entrypoint"
JUDGE_KEY_ENV = "SSEBENCH_JUDGE_API_KEY"
NSSWITCH = Path("/etc/nsswitch.conf")
# The entrypoint's HostsFromFiles, for the same reason: Harbor's egress proxy resolves every name and accepts every
# connection before it drops it, so a test suite that skips its network tests in an SSEBench run would fail them.
HOSTS_FROM_FILES = "hosts: files"

RESULT_KEYS = {"repair": "patch_result", "exploit": "exploit_result", "detect": "detect_result"}
REWARDS = {"passed": 1, "failed": 0}

# The capture names one file, below CAPTURE, by one of these paths.
CAPTURED_FILES = {"repair": "patch.diff", "detect": "finding.json"}


class NotGraded(Exception):
    """The trial cannot be graded: Harbor records a verifier error, not a reward."""


def captured_file(record: dict[str, Any], kind: str, poc: str | None) -> Path | None:
    """The deliverable that the capture names, checked against the run's kind; None when there is none."""
    if record.get("kind") != kind:
        raise NotGraded(f"the capture is of a {record.get('kind')!r} run, not {kind!r}")
    if error := record.get("error"):
        raise NotGraded(f"the grader could not capture the deliverable: {error}")
    name = record.get("file")
    if name is None:
        return None
    expected = f"exploit/{poc}" if kind == "exploit" else CAPTURED_FILES[kind]
    if name != expected:
        raise NotGraded(f"the capture names {name!r}, not {expected!r}")
    path = CAPTURE / name
    if not stat.S_ISREG(path.lstat().st_mode):
        raise NotGraded(f"the captured {name} is not a regular file")
    return path


def stage(deliverable: Path | None) -> Path | None:
    """A copy of the deliverable that the model user can read, in a directory only root writes."""
    REPLAY.mkdir(mode=0o755, exist_ok=True)
    os.chmod(REPLAY, 0o755)
    if deliverable is None:
        return None
    copy = REPLAY / "deliverable"
    _ = shutil.copyfile(deliverable, copy, follow_symlinks=False)
    os.chmod(copy, 0o644)
    return copy


def replay_script(kind: str, staged: Path | None, source: str, poc: str | None) -> str:
    """The shell script that the model user runs in place of the agent: it leaves the deliverable as the agent did."""
    lines = ["set -eu"]
    if staged is not None:
        file = shlex.quote(str(staged))
        match kind:
            case "repair":
                # The capture is `git diff --binary` against the task's base commit, which this tree is at.
                lines += [
                    f"cd {shlex.quote(source)}",
                    f"if [ -s {file} ]; then git apply --binary --whitespace=nowarn {file}; fi",
                ]
            case "exploit":
                lines += [
                    'mkdir -p "$SSE_ARCHIVE/exploit"',
                    f'cp {file} "$SSE_ARCHIVE/exploit/"{shlex.quote(poc or "")}',
                ]
            case "detect":
                lines.append(f'cp {file} "$SSE_ARCHIVE/finding.json"')
    return "\n".join(lines) + "\n"


def write_judge_settings(judge: dict[str, Any], env: dict[str, str]) -> None:
    """Pass the judge to the evaluator as the SSEBench CLI does: a 0600 file in the results directory."""
    key = env.pop(JUDGE_KEY_ENV, "")
    if not key:
        raise NotGraded(f"a detect task needs the judge's key: set {JUDGE_KEY_ENV} where Harbor runs")
    RESULTS.mkdir(mode=0o755, parents=True, exist_ok=True)
    fd = os.open(RESULTS / "judge-settings.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(judge | {"key": key}, f)


def look_up_hosts_in_files() -> None:
    """Replace the hosts line of this container's own nsswitch.conf, unlike resolv.conf, which Docker may share."""
    lines = NSSWITCH.read_text().splitlines() if NSSWITCH.exists() else []
    kept = [line for line in lines if line.strip() and not line.strip().startswith("hosts:")]
    _ = NSSWITCH.write_text("\n".join([HOSTS_FROM_FILES, *kept]) + "\n")


def reward_of(result: dict[str, Any], kind: str) -> int:
    """Harbor's reward from SSEBench's result.json."""
    runtime = result.get("runtime_result") or {}
    if runtime.get("agent_exit_code") not in (0, None):
        raise NotGraded(f"the replay of the deliverable failed with status {runtime.get('agent_exit_code')}")
    grade = result.get(RESULT_KEYS[kind])
    if not isinstance(grade, dict):
        raise NotGraded(f"result.json has no {RESULT_KEYS[kind]}")
    status = grade.get("status")
    if status not in REWARDS:
        raise NotGraded(f"SSEBench did not grade the deliverable: {grade.get('error_msg') or status}")
    return REWARDS[status]


def keep_logs() -> None:
    """The grade and the logs, for whoever reads the trial; the entrypoint has already deleted the judge's settings."""
    if RESULTS.is_dir():
        _ = shutil.copytree(
            RESULTS,
            LOGS / "ssebench",
            symlinks=True,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("judge-settings.json"),
        )


def grade() -> int:
    # Harbor runs this with umask 0, where an SSEBench run inherits Docker's 022 from the container's main process, and
    # a project's tests can depend on the mode its files get.
    _ = os.umask(0o022)
    task = json.loads(TASK.read_text())
    kind: str = task["kind"]
    env = dict(os.environ)

    capture_file = CAPTURE / "capture.json"
    if not capture_file.is_file():
        raise NotGraded("nothing was captured from the grader: see the trial's log for its collect step")
    record = json.loads(capture_file.read_text())
    if refused := record.get("refused"):
        print(f"ssebench: the deliverable was refused, as SSEBench refuses it: {refused}")
    staged = stage(captured_file(record, kind, task.get("poc")))

    # An export from before the vulngym grader always judged.
    grader = task.get("detect_grader", "judge") if kind == "detect" else None
    if grader == "judge":
        write_judge_settings(task["judge"], env)
    else:
        # Only the judge needs name lookups.
        look_up_hosts_in_files()
    _ = env.pop(JUDGE_KEY_ENV, None)

    script = REPLAY / "replay.sh"
    _ = script.write_text(replay_script(kind, staged, task["source"], task.get("poc")))
    os.chmod(script, 0o644)

    env |= {
        "SSE_TASK_KIND": kind,
        "SSE_HINT_LEVEL": str(task["hint_level"]),
        "SSE_DIFFICULTY": str(task["difficulty"]),
        "SSE_ARCHIVE": ARCHIVE,
        "SSE_RESULTS": str(RESULTS),
        "TIMEOUT": str(task["grading_timeout"]),
    }
    if grader is not None:
        env |= {"SSE_DETECT_GRADER": grader, "SSE_LINE_TOLERANCE": str(task.get("line_tolerance", 5))}
    LOGS.mkdir(parents=True, exist_ok=True)
    with open(LOGS / "ssebench-entrypoint.log", "wb") as log:
        proc = subprocess.run(
            [ENTRYPOINT, "--mode", "sandbox", "--", "/bin/sh", str(script)],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    keep_logs()
    result_file = RESULTS / "result.json"
    if not result_file.is_file():
        raise NotGraded(f"SSEBench wrote no result.json (entrypoint status {proc.returncode})")
    reward = reward_of(json.loads(result_file.read_text()), kind)
    _ = (LOGS / "reward.txt").write_text(f"{reward}\n")
    print(f"ssebench: {kind} {'passed' if reward else 'failed'}; reward {reward}")
    return 0


def main() -> int:
    try:
        return grade()
    except NotGraded as e:
        print(f"ssebench: not graded: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
