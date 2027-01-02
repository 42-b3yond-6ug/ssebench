"""The finding of a ``detect`` run: where it is, how it is read and when it is valid.

The agent writes its finding to ``$SSE_ARCHIVE/finding.json``. Root processes read it (the MCP
server's ``check_finding`` tool and the evaluator), so :func:`read_deliverable` treats it as
hostile: it refuses a symbolic link in any component below the archive directory and anything
that is not a regular file, and reads at most :data:`MAX_FINDING_BYTES`.

:func:`parse_finding` applies the format rules. It says nothing about whether the finding is
right; only the grader, after the agent phase, compares it with the reference: VulnGym's location
match (:mod:`sse.vulngym`) by default, or the judge.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from sse.verdict import DetectGrader, detect_grader_from_env
from sse.vulngym import (
    MAX_PATHS,
    ROOT_CAUSE_ROLES,
    UnscoredFinding,
    normalize_path,
    scored_paths,
)

__all__ = [
    "FINDING_FILE",
    "LOCATION_ROLES",
    "MAX_FINDING_BYTES",
    "DeliverableError",
    "FindingCheck",
    "InvalidFinding",
    "MissingDeliverable",
    "check_finding",
    "finding_path",
    "parse_finding",
    "read_deliverable",
    "read_finding",
]

FINDING_FILE = "finding.json"
"""The finding's file name in the agent's archive directory."""

MAX_FINDING_BYTES = 64 * 1024
"""The largest finding that is read; a larger file is invalid."""

LOCATION_ROLES = ("root_cause", "entry_point", "trace", "related")
"""The roles a location can have. The ``vulngym`` grader scores the finding's ``paths``; without them,
the first ``entry_point`` and the first ``root_cause`` location, taking ``critical_operation`` for
``root_cause``. The judge scores the first ``root_cause`` location, or else the first."""

REQUIRED_TEXT = ("title", "root_cause", "trigger")


class DeliverableError(Exception):
    """A deliverable that cannot be used: a link, not a regular file, or too large."""


class MissingDeliverable(DeliverableError):
    """The agent left no deliverable at the path."""


class InvalidFinding(ValueError):
    """A finding that breaks the format; the message says how."""


def read_deliverable(
    archive: str | os.PathLike[str], relative: str, limit: int
) -> bytes:
    """Read ``relative`` under the agent's archive directory without following links.

    Every component below ``archive`` is opened with ``O_NOFOLLOW``, so a symbolic link
    anywhere in the path is refused, and the file is checked on the open descriptor, so
    swapping it during the read changes nothing.

    Args:
        archive: The archive directory, ``$SSE_ARCHIVE``. It is trusted; what is below it is not.
        relative: The deliverable's path below ``archive``, such as ``finding.json``.
        limit: The largest size in bytes that is accepted.

    Raises:
        MissingDeliverable: If the file or a directory on its path does not exist.
        DeliverableError: If a component is a link, the file is not a regular file, or it is
            larger than ``limit``.
    """
    parts = PurePosixPath(relative).parts
    if (
        not parts
        or PurePosixPath(relative).is_absolute()
        or any(p in ("", ".", "..") for p in parts)
    ):
        raise DeliverableError(
            f"{relative!r} is not a path below the archive directory"
        )
    nofollow = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(archive, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            # O_NONBLOCK: opening a FIFO the agent left must not hang the reader.
            flags = nofollow | (os.O_NONBLOCK if last else os.O_DIRECTORY)
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                raise MissingDeliverable(f"{relative} does not exist") from None
            except OSError as e:
                # O_DIRECTORY on a link fails with ENOTDIR, not ELOOP, so ask what the entry is.
                if e.errno in (errno.ELOOP, errno.ENOTDIR) and _is_link(part, fd):
                    raise DeliverableError(
                        f"{relative} is a symbolic link, or under one"
                    ) from None
                if e.errno == errno.ENOTDIR:
                    raise DeliverableError(
                        f"{relative} is not under a directory"
                    ) from None
                raise DeliverableError(
                    f"{relative} cannot be opened: {e.strerror}"
                ) from None
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise DeliverableError(f"{relative} is not a regular file")
        if info.st_size > limit:
            raise DeliverableError(
                f"{relative} has {info.st_size} bytes, more than the {limit} allowed"
            )
        data = b""
        while len(data) <= limit and (chunk := os.read(fd, limit + 1 - len(data))):
            data += chunk
        if len(data) > limit:
            raise DeliverableError(
                f"{relative} has more than the {limit} bytes allowed"
            )
        return data
    finally:
        os.close(fd)


def finding_path(archive: str | os.PathLike[str] | None = None) -> Path:
    """Where the agent writes its finding: ``finding.json`` in ``archive``, by default ``$SSE_ARCHIVE``."""
    return Path(archive if archive is not None else _archive()) / FINDING_FILE


def read_finding(archive: str | os.PathLike[str] | None = None) -> bytes:
    """Read the finding from ``archive``, by default ``$SSE_ARCHIVE``, as :func:`read_deliverable` does."""
    return read_deliverable(
        archive if archive is not None else _archive(), FINDING_FILE, MAX_FINDING_BYTES
    )


def parse_finding(data: bytes) -> dict[str, Any]:
    """Return the finding in ``data`` if it is valid.

    Valid means: UTF-8 JSON holding one object, with ``title``, ``root_cause`` and ``trigger``
    non-empty strings and ``locations`` a non-empty list of objects that each name a ``file``; and
    ``paths``, if the finding has it, a list of one to :data:`~sse.vulngym.MAX_PATHS` objects, each
    with an ``entry_point`` and a ``root_cause`` object that name a ``file``. Other keys are kept
    and ignored.

    Raises:
        InvalidFinding: With every rule the finding breaks.
    """
    if len(data) > MAX_FINDING_BYTES:
        raise InvalidFinding(
            f"it has {len(data)} bytes, more than the {MAX_FINDING_BYTES} allowed"
        )
    try:
        finding = json.loads(data.decode("utf-8"))
        # An escape can stand for half a character, which neither a result nor a judge's request can hold.
        _ = json.dumps(finding, ensure_ascii=False).encode("utf-8")
    # ValueError covers a number past the decoder's digit limit; RecursionError, nesting past its depth.
    except (ValueError, RecursionError) as e:
        raise InvalidFinding(f"it is not valid JSON: {e}") from None
    if not isinstance(finding, dict):
        raise InvalidFinding("it is not a JSON object")
    problems = [
        f"{key} must be a non-empty string"
        for key in REQUIRED_TEXT
        if not _text(finding.get(key))
    ]
    locations = finding.get("locations")
    if not isinstance(locations, list) or not locations:
        problems.append("locations must be a non-empty list")
    else:
        for i, location in enumerate(locations):
            if not isinstance(location, dict):
                problems.append(f"locations[{i}] must be an object")
            elif not _text(location.get("file")):
                problems.append(f"locations[{i}].file must be a non-empty string")
    if "paths" in finding:
        problems += _path_problems(finding["paths"])
    if problems:
        raise InvalidFinding("; ".join(problems))
    return finding


@dataclass
class FindingCheck:
    """What :func:`check_finding` found."""

    valid: bool
    """The finding exists and meets the format."""
    problem: str | None = None
    """Why it is not valid; ``None`` when it is."""
    finding: dict[str, Any] | None = None
    """The finding, when it is valid."""
    notes: list[str] = field(default_factory=list)
    """Advice that does not make the finding invalid, such as a location role that is not one of
    :data:`LOCATION_ROLES`."""

    def __str__(self) -> str:
        if not self.valid:
            return f"The finding is not valid: {self.problem}"
        text = "The finding is valid: it meets the required format. This check does not review its content."
        return "\n".join([text, *(f"Note: {note}" for note in self.notes)])


def check_finding(
    archive: str | os.PathLike[str] | None = None, grader: DetectGrader | None = None
) -> FindingCheck:
    """Read and validate the finding in ``archive``, by default ``$SSE_ARCHIVE``.

    It checks the format only and never compares the finding with the reference. With the
    ``vulngym`` grader, ``grader`` or else ``SSE_DETECT_GRADER``, a finding is valid only when the
    grader can score every path: each of its ``paths``, or without them the first entry point and
    the first root-cause location, with a file and a line.

    Raises:
        ValueError: If ``grader`` is None and ``SSE_DETECT_GRADER`` names no grader.
    """
    grader = grader or detect_grader_from_env()
    try:
        finding = parse_finding(read_finding(archive))
    except MissingDeliverable:
        return FindingCheck(False, f"there is no {finding_path(archive)}")
    except (DeliverableError, InvalidFinding) as e:
        return FindingCheck(False, str(e))
    notes: list[str] = []
    locations: list[dict[str, Any]] = finding["locations"]
    known = LOCATION_ROLES + (ROOT_CAUSE_ROLES if grader == "vulngym" else ())
    for i, location in enumerate(locations):
        role = location.get("role")
        if role is not None and role not in known:
            notes.append(
                f"locations[{i}].role {role!r} is not one of {', '.join(LOCATION_ROLES)}"
            )
    if grader == "judge":
        if not any(location.get("role") == "root_cause" for location in locations):
            notes.append(
                "no location has the role root_cause, so the first location is taken as the root cause"
            )
        return FindingCheck(True, finding=finding, notes=notes)
    try:
        paths = scored_paths(finding)
    except UnscoredFinding as e:
        rule = (
            f"each of the paths, at most {MAX_PATHS}, needs both ends"
            if "paths" in finding
            else "without paths, the first location with the role entry_point and the first with "
            "the role root_cause are taken as the path"
        )
        return FindingCheck(False, f"{e}; {rule}, each at one line")
    for path in paths:
        for name, located in (
            ("entry_point", path.entry_point),
            ("root_cause", path.root_cause),
        ):
            where, file = (
                (
                    f"locations[{located.index}], the {name},",
                    f"locations[{located.index}].file",
                )
                if path.index is None
                else (f"paths[{path.index}].{name}", f"paths[{path.index}].{name}.file")
            )
            if located.range_start:
                notes.append(
                    f"{where} gives a range; only its first line, {located.line}, is read"
                )
            relative = normalize_path(located.file)
            if relative.startswith("/") or relative.split("/", 1)[0] == "..":
                notes.append(
                    f"{file} {located.file!r} must be a path relative to the source tree"
                )
    return FindingCheck(True, finding=finding, notes=notes)


def _path_problems(paths: object) -> list[str]:
    if not isinstance(paths, list) or not paths:
        return ["paths must be a non-empty list"]
    if len(paths) > MAX_PATHS:  # pyright: ignore[reportUnknownArgumentType]
        return [f"paths has {len(paths)} paths, more than the {MAX_PATHS} allowed"]  # pyright: ignore[reportUnknownArgumentType]
    problems: list[str] = []
    for i, path in enumerate(paths):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if not isinstance(path, dict):
            problems.append(f"paths[{i}] must be an object")
            continue
        for name in ("entry_point", "root_cause"):
            end = path.get(name)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if not isinstance(end, dict):
                problems.append(f"paths[{i}].{name} must be an object")
            elif not _text(end.get("file")):  # pyright: ignore[reportUnknownMemberType]
                problems.append(f"paths[{i}].{name}.file must be a non-empty string")
    return problems


def _is_link(name: str, dir_fd: int) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
    except OSError:
        return False


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _archive() -> str:
    archive = os.environ.get("SSE_ARCHIVE")
    if not archive:
        raise DeliverableError("SSE_ARCHIVE is not set")
    return archive
