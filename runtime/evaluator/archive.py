import logging
import os
import subprocess
from pathlib import Path

from sse import project

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def backup_src():
    source = project.metadata.source
    # The results directory is root-only; the archive is the agent's.
    archive = os.getenv("SSE_RESULTS") or os.getenv("SSE_ARCHIVE")
    if not archive:
        return

    logger.info("[evaluator] backup source...")
    target = Path(archive) / "source.tar.gz"
    try:
        # Installed Node packages are the case image's, and can take gigabytes.
        tar = subprocess.run(
            ["tar", "czf", str(target), "--exclude=node_modules", "-C", source, "."],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
        )
        # 1 says that a file changed while it was read. A cut-off archive is of no use, and when the disk is full,
        # the CLI needs its space for the summary.
        if tar.returncode not in (0, 1):
            logger.warning(f"[evaluator] could not pack the source: {tar.stderr.strip()[-500:]}")
            target.unlink(missing_ok=True)
    except Exception as e:
        logger.warning(f"[evaluator] could not pack the source: {e}")
