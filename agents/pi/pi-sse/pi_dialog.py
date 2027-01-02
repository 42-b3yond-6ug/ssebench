"""Converts pi's JSON event stream (`pi --mode json`) to SSEBench's dialog protocol.

docs/reference/dialog-protocol.md describes the output.
"""

from __future__ import annotations

import json
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any


def _log(message: str) -> None:
    with suppress(OSError):
        print(f"[pi] dialog: {message}", file=sys.stderr, flush=True)


def _text(content: Any) -> str:
    """The text blocks of a message or tool result, joined."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )


class PiDialog:
    """Writes $SSE_ARCHIVE/dialog.jsonl from pi's events, and keeps the run's totals.

    The dialog is a side record: a failure to write it is logged and never
    raised, so it cannot fail the run.
    """

    def __init__(self, path: Path):
        self.seq = 0
        self.start = time.monotonic()
        self.turns = 0
        self.tokens_in = 0
        self.tokens_out = 0
        # The error of the last assistant message; pi retries transient ones, so
        # an error followed by a good message does not count.
        self.error: str | None = None
        # Why the limits extension (limits.ts) stopped pi, if it did.
        self.limit: str | None = None
        self.pending: dict[str, str] = {}
        self.completed = False
        self.file: IO[str] | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.file = path.open("w")
        except OSError as e:
            _log(f"cannot open {path}: {e}")

    def write(self, entry_type: str, **fields: Any) -> None:
        entry = {
            "seq": self.seq,
            "ts": datetime.now(UTC).isoformat(),
            "type": entry_type,
            **fields,
        }
        self.seq += 1
        if self.file is None:
            return
        try:
            _ = self.file.write(json.dumps(entry) + "\n")
            self.file.flush()
        except (OSError, ValueError, TypeError) as e:
            _log(f"cannot write an entry: {e}")

    def handle(self, event: dict[str, Any]) -> None:
        """Record one pi event. Events the dialog has no entry for are skipped."""
        kind = event.get("type")
        if kind == "turn_end":
            message = event.get("message")
            # A turn the limits extension aborted made no model call.
            if not (
                isinstance(message, dict) and message.get("stopReason") == "aborted"
            ):
                self.turns += 1
        elif kind == "entry_appended":
            entry = event.get("entry")
            if isinstance(entry, dict) and entry.get("customType") == "ssebench-limit":
                data = entry.get("data")
                reason = data.get("reason") if isinstance(data, dict) else None
                self.limit = str(reason or "Stopped at a limit")
        elif kind == "message_end":
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                self._assistant(message)
        elif kind == "tool_execution_start":
            tool_id = str(event.get("toolCallId") or self.seq)
            name = str(event.get("toolName") or "unknown")
            args = event.get("args")
            fields: dict[str, Any] = {"args": args} if isinstance(args, dict) else {}
            self.pending[tool_id] = name
            self.write("tool", tool_id=tool_id, name=name, status="running", **fields)
        elif kind == "tool_execution_end":
            tool_id = str(event.get("toolCallId") or self.seq)
            name = self.pending.pop(tool_id, str(event.get("toolName") or "unknown"))
            result = event.get("result")
            output = _text(result.get("content") if isinstance(result, dict) else None)
            if event.get("isError"):
                self.write(
                    "tool", tool_id=tool_id, name=name, status="error", error=output
                )
            else:
                self.write(
                    "tool", tool_id=tool_id, name=name, status="success", result=output
                )

    def _assistant(self, message: dict[str, Any]) -> None:
        usage = message.get("usage") or {}
        tokens_in = sum(
            int(usage.get(k) or 0) for k in ("input", "cacheRead", "cacheWrite")
        )
        tokens_out = int(usage.get("output") or 0)
        self.tokens_in += tokens_in
        self.tokens_out += tokens_out

        tokens: dict[str, Any] = {"tokens": {"in": tokens_in, "out": tokens_out}}
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "thinking" and block.get("thinking"):
                self.write("thinking", content=block["thinking"])
            elif block.get("type") == "text" and block.get("text"):
                # The message's usage goes with its first text.
                self.write("message", role="assistant", content=block["text"], **tokens)
                tokens = {}

        stop = message.get("stopReason")
        if stop == "error":
            self.error = str(
                message.get("errorMessage")
                or "The model's response ended with an error"
            )
        elif stop == "length":
            # A cut-off last response is a failure, as pi's text mode reports it.
            self.error = "The model's response reached its output token limit"
        elif stop != "aborted":
            self.error = None

    def complete(self, status: str, message: str | None = None) -> None:
        """Write the final entry, once; a tool still running is closed first."""
        if self.completed:
            return
        self.completed = True
        for tool_id, name in list(self.pending.items()):
            self.write(
                "tool",
                tool_id=tool_id,
                name=name,
                status="error",
                error="The agent ended before the tool finished",
            )
        self.pending.clear()
        fields: dict[str, Any] = {"message": message} if message else {}
        self.write(
            "complete",
            status=status,
            turns=self.turns,
            duration_ms=int((time.monotonic() - self.start) * 1000),
            total_tokens={"in": self.tokens_in, "out": self.tokens_out},
            **fields,
        )

    def close(self) -> None:
        if self.file is not None:
            with suppress(OSError):
                self.file.close()
            self.file = None
