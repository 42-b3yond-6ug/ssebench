"""Error types for SSEBench SDK."""

from __future__ import annotations


class SDKError(Exception):
    """Raised when the SDK encounters an error from the daemon.

    This exception is raised for daemon communication failures, config errors,
    file not found, etc. - NOT for script execution failures (non-zero exit code).

    Script execution results (success or failure) are returned as ScriptResult.
    Use result.is_success() to check if the script succeeded.
    """

    def __init__(self, message: str, status: int | None = None):
        self.message = message
        self.status = status
        """The HTTP status the daemon answered with; ``None`` when it did not answer."""
        super().__init__(message)


class UngradablePatch(SDKError):
    """Raised when what the agent left in the source tree gives no patch that can be graded.

    The run is then graded as failed: an agent could otherwise keep a run that fails out of the
    scores, which leave out runs that were not graded.
    """
