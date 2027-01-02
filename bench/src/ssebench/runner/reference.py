"""Reference runs: the `reference` agent applies the task's known fix instead of a model's patch.

A reference run checks a task and the grader, not a model, and makes no model calls. The runner
gives the fix to that agent alone, as a read-only file at `REFERENCE_PATCH_PATH`, and in an `exploit`
run the task's own proof of concept as `REFERENCE_POC_DIR/<name>`, which the agent submits; the daemon
still withholds both during the agent phase, as for every agent. In a `detect` run the agent submits the
task's reference finding instead, which the runner gives it at `REFERENCE_FINDING_PATH`. Results record
`config.reference_run`, and the container carries `REFERENCE_RUN_LABEL`, so a reference grade is never read
as a model's.
"""

import json
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path, PurePosixPath

from sse.verdict import DEFAULT_TASK_KIND, TaskKind

from ssebench.backends import Backend, Mount
from ssebench.tasks import Task
from ssebench.tasks.reference_finding import ReferenceFinding, finding_from_reference

REFERENCE_AGENT = "reference"
REFERENCE_PATCH_PATH = "/reference/patch.diff"
REFERENCE_FINDING_PATH = "/reference/finding.json"
REFERENCE_POC_DIR = "/reference/poc"
REFERENCE_POC_ENV = "SSEBENCH_REFERENCE_POC"
"""A host file that the reference agent of an exploit run submits instead of the task's PoC."""
# Next to the host copy of the patch, the reference PoC of an exploit run.
_HOST_POC_DIR = "poc"
REFERENCE_RUN_LABEL = "ssebench.reference-run"

# Paths in a task config are relative to this directory of the case image.
TASK_FILES_DIR = PurePosixPath("/ssebench")


def is_reference_run(agent_name: str) -> bool:
    return agent_name == REFERENCE_AGENT


def reference_patch_path(task: Task) -> PurePosixPath:
    """Where the task's case image keeps the reference patch.

    Raises:
        ValueError: If the task has no reference patch.
    """
    patch = task.get_task_metadata().files.patch
    if patch is None:
        raise ValueError(f"Task {task.name} has no reference patch (files.patch), so the reference agent cannot run it")
    return TASK_FILES_DIR / patch


def reference_poc_path(task: Task) -> PurePosixPath:
    """Where the task's case image keeps the PoC that an exploit run's deliverable stands in for.

    Raises:
        ValueError: If the task declares no `exploit`.
    """
    metadata = task.get_task_metadata()
    if metadata.exploit is None:
        raise ValueError(f"Task {task.name} declares no exploit, so the reference agent has no PoC to submit")
    return TASK_FILES_DIR / metadata.exploit_poc()


def reference_artifacts(
    agent_name: str, host_patch: Path | None, host_finding: Path | None = None
) -> tuple[Mount, ...]:
    """The files that give the reference agent the patch, the PoC beside it, or the finding, read-only; none for
    any other agent."""
    if not is_reference_run(agent_name):
        return ()
    if host_patch is None and host_finding is None:
        raise ValueError("a reference run needs the reference patch, or in a detect run the reference finding")
    mounts: list[Mount] = []
    if host_patch is not None:
        mounts.append(Mount(source=str(host_patch), target=REFERENCE_PATCH_PATH, read_only=True))
        pocs = host_patch.parent / _HOST_POC_DIR
        mounts.extend(
            Mount(source=str(poc), target=f"{REFERENCE_POC_DIR}/{poc.name}", read_only=True)
            for poc in sorted(pocs.iterdir() if pocs.is_dir() else [])
        )
    if host_finding is not None:
        mounts.append(Mount(source=str(host_finding), target=REFERENCE_FINDING_PATH, read_only=True))
    return tuple(mounts)


def reference_run_labels(agent_name: str) -> dict[str, str]:
    """The labels that mark a reference run's container for the web UI."""
    return {REFERENCE_RUN_LABEL: "true"} if is_reference_run(agent_name) else {}


@contextmanager
def reference_patch(
    backend: Backend, agent_name: str, task: Task, image: str | None = None, kind: TaskKind = DEFAULT_TASK_KIND
) -> Iterator[Path | None]:
    """The task's reference patch as a host file for the reference agent, or None for any other agent.

    The patch comes from `image`, the task's case image unless the run uses prebuilt images and has no case
    image, so it is the file the daemon serves as the reference patch. In an `exploit` run the reference
    PoC comes along, for `reference_artifacts`. They live in a private temporary directory until the run
    ends. A `detect` run grades a finding, so its reference agent gets none.
    """
    if not is_reference_run(agent_name) or kind == "detect":
        yield None
        return
    source = reference_patch_path(task)
    with tempfile.TemporaryDirectory(prefix="ssebench-reference-") as tmp:
        host_patch = Path(tmp) / "patch.diff"
        backend.copy_from_image(image or task.docker_image_name, source, host_patch, task.platform)
        # The agent reads it as the unprivileged model user.
        host_patch.chmod(0o644)
        if kind == "exploit":
            poc = reference_poc_path(task)
            host_poc = Path(tmp) / _HOST_POC_DIR / poc.name
            host_poc.parent.mkdir()
            if replacement := os.environ.get(REFERENCE_POC_ENV):
                _ = shutil.copyfile(replacement, host_poc)
            else:
                backend.copy_from_image(image or task.docker_image_name, poc, host_poc, task.platform)
            host_poc.chmod(0o644)
        yield host_patch


@contextmanager
def reference_deliverable(backend: Backend, task: Task, image: str | None, kind: TaskKind) -> Iterator[Path | None]:
    """What the reference agent submits in an `exploit` or `detect` run, as a host file; None in a `repair` run.

    Raises:
        RuntimeError: If it cannot be copied out of the task's image.
    """
    with (
        reference_patch(backend, REFERENCE_AGENT, task, image, kind) if kind == "exploit" else nullcontext() as patch,
        reference_finding(backend, REFERENCE_AGENT, task, image, kind) as finding,
    ):
        yield finding if patch is None else patch.parent / _HOST_POC_DIR / reference_poc_path(task).name


@contextmanager
def reference_finding(
    backend: Backend, agent_name: str, task: Task, image: str | None = None, kind: TaskKind = DEFAULT_TASK_KIND
) -> Iterator[Path | None]:
    """In a `detect` reference run, the finding the reference agent submits, as a host file; else None.

    It is made from the reference finding in `image`, the file the daemon serves to the judge, so a sound
    task's reference run passes.
    """
    detect = task.get_task_metadata().detect
    if not is_reference_run(agent_name) or kind != "detect" or detect is None:
        yield None
        return
    with tempfile.TemporaryDirectory(prefix="ssebench-reference-") as tmp:
        source = Path(tmp) / "reference.yaml"
        backend.copy_from_image(
            image or task.docker_image_name, TASK_FILES_DIR / detect.reference, source, task.platform
        )
        host_finding = Path(tmp) / "finding.json"
        finding = finding_from_reference(ReferenceFinding.read(source))
        _ = host_finding.write_text(json.dumps(finding, indent=2) + "\n")
        # The agent reads it as the unprivileged model user.
        host_finding.chmod(0o644)
        yield host_finding
