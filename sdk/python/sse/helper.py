"""The result type of the daemon's script actions, and the decorator that converts to it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sse.error import SDKError

__all__ = [
    "SDKError",
    "ScriptResult",
    "wrap_result",
]


def wrap_result[T](
    cls: type[T],
) -> Callable[[Callable[..., Any]], Callable[..., T]]:
    """Decorator to wrap daemon results into dataclass instances.

    Assumes daemon.py already handles error responses by raising SDKError.
    This decorator converts successful JSON responses to the specified class.
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., T]:
        def wrapper(*args: Any, **kwargs: Any) -> T:
            data = func(*args, **kwargs)
            if data is None:
                raise SDKError("received None result from daemon")
            try:
                return cls(**data)
            except Exception:
                # Data doesn't match expected format
                raise SDKError(f"unexpected response format: {data}") from None

        return wrapper

    return decorator


@dataclass
class ScriptResult:
    """Result of a script execution.

    This represents a successful execution of a script (the script ran).
    Check is_success() to see if the script returned exit code 0.
    """

    code: int
    """Exit code of the script."""
    stdout: str
    """Standard output of the script."""
    stderr: str
    """Standard error of the script."""
    reason: str | None = None
    """Why the grader counts the run as failed although it exited with status 0."""
    unchecked: str | None = None
    """Why the grader did not look for the tests recorded for the task in the output."""

    def __str__(self) -> str:
        return (
            f"Script execution completed with exit code {self.code}. "
            "Exit code 0 means success, non-zero indicates the script failed."
        )

    def is_success(self) -> bool:
        """Check if the script returned exit code 0."""
        return self.code == 0
