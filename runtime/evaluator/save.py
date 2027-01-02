"""Save what the run is graded by, without grading it.

The entrypoint runs this as root when the agent phase could not be ended safely, for example because a
process of the agent is stuck. No check may run in this container then, but ``ssebench run`` can grade
what was saved in a fresh one. It is read and saved as the evaluator does it, and ends up where that
leaves it in the root-only results directory.

Exits with 0 when it is saved, and with ``REFUSED`` when what the agent left is nothing to grade.
"""

import logging
import os
import sys
from pathlib import Path

from sse.daemon import Daemon
from sse.error import UngradablePatch
from sse.exploit import PocError, deliverable, read_poc
from sse.finding import FINDING_FILE, DeliverableError, read_finding
from sse.verdict import task_kind_from_env

from detect import write_result_file
from main import result_path, save_graded_poc, task_poc_name

logger = logging.getLogger(__name__)

REFUSED = 3
"""The entrypoint reads it: the agent is the reason that there is nothing to grade."""


def save(archive: Path) -> None:
    match task_kind_from_env():
        case "repair":
            _ = Daemon().save_patch()
        case "exploit":
            name = task_poc_name()
            if name is None:
                raise RuntimeError("The daemon gave no exploit settings for this run")
            save_graded_poc(name)(read_poc(deliverable(name, archive)))
        case "detect":
            write_result_file(result_path().with_name(FINDING_FILE), read_finding(archive))


def main() -> int:
    try:
        save(Path(os.environ["SSE_ARCHIVE"]))
    except (UngradablePatch, PocError, DeliverableError) as e:
        logger.error(f"[evaluator] Nothing to grade: {e}")
        return REFUSED
    logger.info("[evaluator] Saved what the run is graded by; it is not graded here")
    return 0


if __name__ == "__main__":
    sys.exit(main())
