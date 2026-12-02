"""Which task kinds a run can ask for: those the task declares and this build can grade."""

from sse.verdict import TaskKind

from ssebench.errors import UserError
from ssebench.tasks.metadata import TaskMetadata

GRADED_KINDS: tuple[TaskKind, ...] = ("repair", "exploit", "detect")
"""The task kinds that this build's evaluator grades and its agents can be prompted for."""


def check_task_kind(metadata: TaskMetadata, kind: TaskKind) -> None:
    """Refuse a run of `kind` on the task before anything is built or started.

    Raises:
        UserError: If the task does not declare `kind`, or this build cannot grade it.
    """
    if kind not in metadata.kinds:
        raise UserError(
            f"task {metadata.id} does not support task kind {kind} (it supports: {', '.join(metadata.kinds)})"
        )
    if kind not in GRADED_KINDS:
        raise UserError(f"task kind {kind} is not implemented in this build")
