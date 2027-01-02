"""Capture the agent's deliverable for a grader in another container.

The ``harbor`` mode of the entrypoint runs this as root once the agent phase has ended, in the
container that served the agent's tools: the agent's container has stopped by then. It reads the
deliverable the way the evaluator does, so the grader that replays it sees what this evaluator
would have graded:

- ``repair``: the patch the daemon captures for grading (``POST /prepare_grading`` on the admin
  socket), from the agent's tree against the task's base commit;
- ``exploit``: ``$SSE_ARCHIVE/exploit/<name>``, read with :func:`sse.exploit.read_poc`;
- ``detect``: ``$SSE_ARCHIVE/finding.json``, read with :func:`sse.finding.read_finding`.

It writes the file to the output directory with ``capture.json``, which names it, or says why there
is none. A deliverable that is missing or refused is recorded, not an error: the replay then gives
the grader nothing, and the run fails as it would have in SSEBench.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from sse.daemon import Daemon
from sse.error import UngradablePatch
from sse.exploit import PocError, deliverable, read_poc
from sse.finding import FINDING_FILE, DeliverableError, read_finding
from sse.verdict import task_kind_from_env

CAPTURE_FILE = "capture.json"
PATCH_FILE = "patch.diff"


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as f:
        _ = f.write(data)


def capture(out: Path, *, archive: Path, results: Path, admin: Daemon | None = None) -> dict[str, Any]:
    """Capture the deliverable of this run's kind into ``out``, an empty directory, and return the record."""
    kind = task_kind_from_env()
    record: dict[str, Any] = {"kind": kind, "file": None}
    match kind:
        case "repair":
            daemon = admin or Daemon(os.environ.get("SSE_ADMIN_SOCKET") or "/run/ssebench/admin.sock")
            try:
                _ = daemon.prepare_grading()
            except UngradablePatch as e:
                record["refused"] = str(e)
            else:
                patch = (results / "final.patch").read_bytes()
                _write(out / PATCH_FILE, patch)
                record["file"] = PATCH_FILE
        case "exploit":
            from sse.project import metadata

            if metadata.exploit is None:
                record["error"] = "The daemon gave no exploit settings for this run"
            else:
                name = metadata.exploit.poc
                try:
                    content = read_poc(deliverable(name, archive))
                except PocError as e:
                    record["refused"] = str(e)
                else:
                    _write(out / "exploit" / name, content)
                    record["file"] = f"exploit/{name}"
        case "detect":
            try:
                data = read_finding(archive)
            except DeliverableError as e:
                record["refused"] = str(e)
            else:
                _write(out / FINDING_FILE, data)
                record["file"] = FINDING_FILE
    _write(out / CAPTURE_FILE, (json.dumps(record, indent=2) + "\n").encode())
    return record


def main() -> int:
    out = Path(sys.argv[1])
    out.mkdir(mode=0o755, parents=True, exist_ok=True)
    archive = Path(os.environ["SSE_ARCHIVE"])
    results = Path(os.environ.get("SSE_RESULTS") or "/var/lib/ssebench/results")
    record = capture(out, archive=archive, results=results)
    print(json.dumps(record))
    return 0


if __name__ == "__main__":
    sys.exit(main())
