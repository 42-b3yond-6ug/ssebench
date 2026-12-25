"""Types of the task's public metadata, as the daemon's ``GET /project`` and ``GET /capabilities``
return them.

They live apart from :mod:`sse.project`, which asks the daemon for them on import, so that code
built on them, such as :func:`sse.prompt.build_prompt`, works without a daemon.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from dacite import Config, from_dict

from sse.verdict import DEFAULT_TASK_KIND, TaskKind

HINT_LEVEL_ENV: Final = "SSE_HINT_LEVEL"
"""The environment variable that sets a run's hint level, which the daemon reads at startup."""
HINT_LEVELS: Final = (0, 1, 2, 3, 4, 5)
"""Every hint level: 0 tells nothing, 1 to 4 add the levels of the task's hints file, 5 adds the
task's report."""
DEFAULT_HINT_LEVEL: Final = 5
"""The hint level of a run that sets none: the task's whole report, as before hint levels."""
LEVELS_WITHOUT_HINTS: Final = (0, 5)
"""The hint levels of a task without a hints file, which need nothing from one."""


@dataclass
class TaskDescription:
    """What the agent is told about the vulnerability."""

    issue: str | None
    """Issue text."""
    crash_report: list[str] | None
    """Contents of the report files, such as the upstream issue or a sanitizer log, in the order of
    the task config."""
    bug_description: str | None
    """Short description of the bug."""


@dataclass
class InterfaceItem:
    """A declaration that the hidden tests use and the vulnerable tree lacks (``repair.interface``)."""

    package: str
    """The package or file that declares it."""
    name: str
    """The identifier, such as ``Engine.TrustedProxies``."""
    signature: str
    """Its declaration, one line without a body."""
    meaning: str
    """What it is for, in one line."""


@dataclass
class Exploit:
    """How the agent's proof of concept is run, in a run that delivers one."""

    poc: str
    """The deliverable's file name: the agent writes ``$SSE_ARCHIVE/exploit/<poc>``."""
    interface: str
    """The task's ``exploit.interface``: how the run script runs the file, as Markdown."""
    timeout: int
    """Seconds that one run of the run script may take."""


@dataclass
class Metadata:
    """The task, as the daemon's ``GET /project`` returns it. Reference material is left out."""

    id: str
    """Task ID; below hint level 5, an opaque ID that the daemon makes for the run."""
    project: str
    """Name of the upstream project."""
    language: str
    """Language of the project: ``c``, ``csharp``, ``go``, ``java``, ``python``, ``rust``, ``typescript`` or
    ``javascript``."""
    source: Path
    """The project's source tree, which the agent edits."""
    task_description: TaskDescription | None
    """The task's report; ``None`` below hint level 5."""
    poc: list[Path]
    """Proof-of-concept inputs, to pass to :func:`sse.project.run_poc`. Only the daemon can read
    them. Empty below hint level 5, where :func:`sse.project.run_poc` takes their index."""
    build_script: str | None = None
    """Contents of the build script, if the task has one."""
    test_script: str | None = None
    """Contents of the test script, if the task has one."""
    kind: TaskKind = DEFAULT_TASK_KIND
    """The run's task kind, from ``SSE_TASK_KIND``: what the agent is asked to deliver. A daemon
    from before task kinds leaves it out, which means ``repair``."""
    hint_level: int = DEFAULT_HINT_LEVEL
    """The run's hint level, from ``SSE_HINT_LEVEL``. A daemon from before hint levels leaves it
    out, which means 5."""
    hints: str | None = None
    """The hint text of levels 1 to the run's level; ``None`` at level 0 and for a task without
    hints."""
    interface: list[InterfaceItem] | None = None
    """``repair.interface``, in ``repair`` runs of a task that has one."""
    exploit: Exploit | None = None
    """How the agent's proof of concept is run: set in ``exploit`` runs, and in ``detect`` runs of
    a task that declares ``exploit``."""


@dataclass
class Capabilities:
    """The checks the task supports, as the daemon's ``GET /capabilities`` returns them.

    The difficulty level can still withhold a supported check from the agent.
    """

    can_build: bool
    """The task has a build script."""
    can_run_poc: bool
    """The task has a run script and at least one proof of concept."""
    poc_count: int
    """Number of proofs of concept."""
    has_function_test: bool
    """The task has a test script."""
    has_intent_test: bool
    """The task has a test script and hidden tests of the fix."""


def parse_metadata(data: dict[str, Any]) -> Metadata:
    """Build :class:`Metadata` from the JSON object of the daemon's ``GET /project``."""
    return from_dict(Metadata, data, config=Config(cast=[Path]))
