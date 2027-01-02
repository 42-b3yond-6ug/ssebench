import logging
import os
import subprocess
from pathlib import Path

from sse import project

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# The tree is the agent's, so it can hold files of any size, and a sparse one takes no disk space.
MAX_SOURCE_BYTES = 4 * 1024**3
MEASURE_SECONDS = 60
ARCHIVE_SECONDS = 300
# Kubernetes evicts the pod, and the grade with it, when the results volume holds more than 2 GiB.
MAX_ARCHIVE_BYTES = 1024**3

# Installed Node packages are the case image's, and can take gigabytes.
EXCLUDE = "--exclude=node_modules"


def source_bytes(source: Path) -> int:
    """The size of the tree as its files report it, holes included."""
    measured = subprocess.run(
        ["du", "--summarize", "--apparent-size", "--block-size=1", EXCLUDE, str(source)],
        capture_output=True,
        check=False,
        timeout=MEASURE_SECONDS,
    )
    return int(measured.stdout.split(maxsplit=1)[0])


def backup_src():
    """Keep the agent's source tree as source.tar.gz in the results, unless it is too large."""
    source = project.metadata.source
    # The results directory is root-only; the archive is the agent's.
    archive = os.getenv("SSE_RESULTS") or os.getenv("SSE_ARCHIVE")
    if not archive:
        return

    logger.info("[evaluator] backup source...")
    target = Path(archive) / "source.tar.gz"
    try:
        size = source_bytes(source)
        if size > MAX_SOURCE_BYTES:
            logger.warning(f"[evaluator] did not pack the source: it holds {size} bytes")
            return
        limit = ["prlimit", "--core=0", f"--fsize={MAX_ARCHIVE_BYTES}"]
        tar = subprocess.run(
            [*limit, "tar", "czf", str(target), EXCLUDE, "-C", str(source), "."],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=ARCHIVE_SECONDS,
        )
        # 1 says that a file changed while it was read. A cut-off archive is of no use, and when the disk is full,
        # the CLI needs its space for the summary.
        if tar.returncode not in (0, 1):
            logger.warning(f"[evaluator] could not pack the source: {tar.stderr.strip()[-500:]}")
            target.unlink(missing_ok=True)
    except subprocess.TimeoutExpired as e:
        logger.warning(f"[evaluator] could not pack the source: it took more than {e.timeout:.0f} seconds")
        target.unlink(missing_ok=True)
    except Exception as e:
        logger.warning(f"[evaluator] could not pack the source: {e}")
