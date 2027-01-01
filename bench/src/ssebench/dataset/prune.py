"""Remove the images that verifying a task built, for `ssebench dataset verify --prune`.

The runs of such a call build a task's images under names that only this call uses (`image_scope`), so
removing one of these names can never take an image that another run has a name or a container for.
"""

from __future__ import annotations

import secrets
import subprocess
from collections.abc import Iterable

from ssebench.agents import Agent
from ssebench.middleware.tools import sandbox_image_name
from ssebench.pipe import REGISTRY, TASK_IMAGES


class PruneError(Exception):
    """Docker did not say which images there are, so nothing is known to be safe to remove."""


def image_scope() -> str:
    """A name for the images of one call, which no other call uses."""
    return f"verify-{secrets.token_hex(8)}"


def scoped(name: str, scope: str) -> str:
    """What a run with this image scope calls the task image that is called `name` without one."""
    # Agent images are named in lowercase, the registry included, and the scope replaces one that is set here.
    registry = REGISTRY if name.startswith(TASK_IMAGES) else REGISTRY.lower()
    return f"{registry}/{scope}{name[len(TASK_IMAGES) :]}"


def task_images(task: str, case_image: str, agents: Iterable[str]) -> list[str]:
    """The images that sandbox runs of `agents` build for a task, each before the one it is built on."""
    return [*(Agent(agent, task_name=task).image_name for agent in agents), sandbox_image_name(task), case_image]


def image_ids() -> frozenset[str]:
    """The ID of every image on the host, the untagged ones included."""
    proc = _docker("image", "ls", "--all", "--no-trunc", "--quiet")
    if proc.returncode != 0:
        raise PruneError(proc.stderr.strip())
    return frozenset(proc.stdout.split())


def prune(names: Iterable[str], before: frozenset[str]) -> tuple[list[str], list[str]]:
    """Remove `names`, all of which only the caller uses, and return the names removed and those left.

    `before` holds the images from before the caller's first build. The build cache can give one of them
    a name of the caller's; it stays, under that name if it has no other.
    """
    removed: list[str] = []
    left: list[str] = []
    for name in names:
        found = _docker("image", "inspect", "--format", "{{.Id}}", name)
        if found.returncode != 0:
            continue
        holder = None
        if found.stdout.strip() in before:
            # Docker refuses to remove the last name of an image that has a container. Looking for other
            # names first would not do, since another process can take them away before the removal.
            created = _docker("create", "--pull", "never", "--network", "none", name, "true")
            if created.returncode != 0:
                left.append(name)
                continue
            holder = created.stdout.strip()
        try:
            # Never forced, so an image that a container uses stays.
            ok = _docker("image", "rm", "--no-prune", name).returncode == 0
        finally:
            if holder is not None:
                _ = _docker("rm", holder)
        (removed if ok else left).append(name)
    return removed, left


def _docker(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True)
