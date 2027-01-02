"""Unpack the results that a run's container wrote, on the runner's host.

The archive directory belongs to the agent, so the tar stream it came from is not to be trusted: it may hold
absolute paths, `..`, links, devices or an enormous file. Only regular files and directories are unpacked,
below `dest`, and never through a link that is already there.
"""

import contextlib
import errno
import logging
import os
import stat
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import IO, Final

logger = logging.getLogger(__name__)

MAX_BYTES: Final = 2 * 1024**3
"""The most file content one unpack writes; the volumes the run wrote it to hold no more."""
MAX_MEMBERS: Final = 200_000
# A name that the agent's file system took and this host's does not: too long below `dest`, or no text.
UNSTORABLE: Final = {errno.ENAMETOOLONG, errno.EILSEQ}


class UnsafeArchiveError(RuntimeError):
    """The stream cannot be unpacked without leaving `dest` or exceeding its limits."""


def _parts(name: str) -> tuple[str, ...] | None:
    """The components of a member's name, or None for the root itself. Raises for a path that leaves `dest`."""
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise UnsafeArchiveError(f"the archive holds a path outside the results: {name!r}")
    parts = tuple(part for part in path.parts if part != ".")
    return parts or None


def _make_dirs(root: Path, parts: tuple[str, ...], made: tuple[str, ...]) -> Path:
    """Create `root/parts` one component at a time, refusing a link.

    `made` is the directory that this returned last. What it shares with `parts` is skipped: an agent can nest
    thousands of directories, and would otherwise make every entry take time for each of them.
    """
    shared = next((i for i, (a, b) in enumerate(zip(parts, made, strict=False)) if a != b), min(len(parts), len(made)))
    current = root.joinpath(*parts[:shared])
    for part in parts[shared:]:
        current = current / part
        try:
            os.mkdir(current, 0o755)
        except FileExistsError:
            mode = os.lstat(current).st_mode
            if not stat.S_ISDIR(mode):
                raise UnsafeArchiveError(f"{current} is not a directory") from None
    return current


def unpack(source: IO[bytes], dest: Path) -> int:
    """Unpack the tar stream `source` into the directory `dest`; return the number of files written.

    Files are written as new files and renamed into place, so one that already exists is replaced whole and
    a link at its name is replaced rather than followed. They keep their times: that of result.json says when the
    run was graded.

    Raises:
        UnsafeArchiveError: If a path leaves `dest` or cannot exist there, a name clashes with a directory or a limit
            is exceeded.
        tarfile.TarError: If the stream is not a tar archive.
    """
    try:
        return _unpack(source, dest)
    except OSError as e:
        if e.errno in UNSTORABLE:
            raise UnsafeArchiveError(f"the archive holds a path that this host cannot store: {e.strerror}") from e
        raise


def _unpack(source: IO[bytes], dest: Path) -> int:
    dest.mkdir(exist_ok=True)
    written = size = members = 0
    made: tuple[str, ...] = ()
    with tarfile.open(fileobj=source, mode="r|") as tar:
        for member in tar:
            # tarfile keeps every entry it has read, and the agent chooses how many there are and how long their names.
            tar.members.clear()  # pyright: ignore[reportAttributeAccessIssue]
            members += 1
            if members > MAX_MEMBERS:
                raise UnsafeArchiveError(f"the archive holds more than {MAX_MEMBERS} entries")
            parts = _parts(member.name)
            if parts is None:
                continue
            if member.isdir():
                _ = _make_dirs(dest, parts, made)
                made = parts
            elif member.isreg():
                size += member.size
                if size > MAX_BYTES:
                    raise UnsafeArchiveError(f"the archive holds more than {MAX_BYTES} bytes")
                content = tar.extractfile(member)
                assert content is not None
                _write(_make_dirs(dest, parts[:-1], made), parts[-1], content, member.mtime)
                made = parts[:-1]
                written += 1
            else:
                logger.debug(f"Skipping {member.name}: not a file or a directory")
    return written


def _write(parent: Path, name: str, content: IO[bytes], mtime: float) -> None:
    target = parent / name
    if target.is_dir() and not target.is_symlink():
        raise UnsafeArchiveError(f"{target} is a directory")
    fd, temporary = tempfile.mkstemp(dir=parent, prefix=".unpack-")
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := content.read(1024 * 1024):
                _ = out.write(chunk)
        os.chmod(temporary, 0o644)
        # The agent can have set any time in its own files, also an impossible one.
        with contextlib.suppress(OSError, OverflowError, ValueError):
            os.utime(temporary, (mtime, mtime))
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
