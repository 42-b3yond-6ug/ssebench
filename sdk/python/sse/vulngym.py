"""VulnGym's location match: the default grade of a ``detect`` run.

A finding names one or more vulnerable paths, each an entry point and a root-cause location. A path
matches an entry of the task's reference finding when both its ends land within a few lines of the
entry's entry point and critical operation. Each submitted path matches at most one entry and each
entry at most one path, by a maximum one-to-one matching; precision is the share of submitted paths
matched, recall the share of the reference's entries matched, and F1 their harmonic mean. Nothing is
asked of a model, so the grade needs no key and no network.

The match is VulnGym's own (https://github.com/Tencent/VulnGym, ``examples/evaluate.py`` at commit
abfcb1aa0cb4e8719f6550b0a7b41169d7a3843f): paths are equal after :func:`normalize_path`, each line
is within the tolerance, 5 by default, the direction is strict (entry point to entry point, critical
operation to critical operation), a reference entry with line 0 on either end is left out, and a
task is covered when any one of its entries matches. Two things go beyond it, since a finding and a
reference here are not VulnGym's records: a reference line may be a range ``"a-b"``, which a line
within ``[a - tolerance, b + tolerance]`` matches; and the paths are a finding's ``paths``, at most
:data:`MAX_PATHS`, or else the one path of its first ``entry_point`` and first ``root_cause``
location, so listing many locations cannot spray. VulnGym scores one advisory as covered or not; the
precision, recall and F1 over paths are SSEBench's.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "DEFAULT_LINE_TOLERANCE",
    "ENTRY_POINT_ROLE",
    "ROOT_CAUSE_ROLES",
    "Endpoint",
    "EntryMatch",
    "MAX_PATHS",
    "Located",
    "Match",
    "PathMatch",
    "PathsMatch",
    "ScoredPath",
    "UnscoredFinding",
    "match_entries",
    "match_paths",
    "normalize_path",
    "reference_span",
    "scored_locations",
    "scored_paths",
    "usable_entries",
]

DEFAULT_LINE_TOLERANCE = 5
"""The largest ``|Δline|`` that matches, VulnGym's default."""

ENTRY_POINT_ROLE = "entry_point"
"""The role of the finding's location that is matched with a reference entry point."""

MAX_PATHS = 5
"""The most paths a finding may list. The grade passes when any one path matches, so each path is
another guess at it; the cap bounds that, and is above the four entries of the largest reference
finding known, so a full answer always fits."""

ROOT_CAUSE_ROLES = ("root_cause", "critical_operation")
"""The roles of the finding's location that is matched with a reference critical operation;
``critical_operation``, VulnGym's name, is an alias of ``root_cause``."""

_LEADING_DOT_SLASH = re.compile(r"^(?:\./)+")
_MULTI_SLASH = re.compile(r"/+")
_LINE = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$")


class UnscoredFinding(ValueError):
    """A finding without the locations that the match scores; the message says what is missing."""


def normalize_path(p: object) -> str:
    """VulnGym's path normalization: backslashes become slashes, leading ``./`` and repeated slashes go.

    Case is kept, since the trees are on case-sensitive file systems. Anything but a string is ``""``,
    which matches nothing.
    """
    if not isinstance(p, str):
        return ""
    p = p.replace("\\", "/")
    p = _LEADING_DOT_SLASH.sub("", p)
    return _MULTI_SLASH.sub("/", p)


def reference_span(line: object) -> tuple[int, int] | None:
    """The lines ``(a, b)`` of a reference location's ``line``: an integer, or a range ``"a-b"``.

    ``None`` for anything else, or a reversed range. Line 0 means unknown in VulnGym; it is returned
    as such, and :func:`match_entries` leaves out the entry.
    """
    if isinstance(line, bool):
        return None
    if isinstance(line, int):
        return (line, line) if line >= 0 else None
    if not isinstance(line, str):
        return None
    m = _LINE.match(line)
    if not m:
        return None
    try:
        start = int(m.group(1))
        end = int(m.group(2) or start)
    except ValueError:
        # Past Python's limit on the digits of an int: no line, so the finding fails, never errors.
        return None
    return (start, end) if start <= end else None


def _finding_line(line: object) -> int | None:
    """A finding's line as one line number: an integer, or the first line of a range."""
    if isinstance(line, bool):
        return None
    if isinstance(line, int):
        return line if line > 0 else None
    span = reference_span(line)
    return span[0] if span is not None and span[0] > 0 else None


@dataclass(frozen=True)
class Located:
    """One location of a finding as it is scored: a path and a single line."""

    file: str
    line: int
    index: int
    """Its position in the finding's ``locations``; for an end of a path in ``paths``, the path's position
    there."""
    range_start: bool = False
    """Whether its ``line`` was a range, scored at its first line."""


def scored_locations(finding: Mapping[str, Any]) -> tuple[Located, Located]:
    """The finding's entry point and root-cause location, the pair the match scores.

    They are the first location with role ``entry_point`` and the first with role ``root_cause``
    (or ``critical_operation``); later ones with those roles are not scored. Each needs a ``file`` and
    a ``line``, an integer or a range such as ``"120-134"``, which is scored at its first line.

    Raises:
        UnscoredFinding: With everything that is missing.
    """
    locations = finding.get("locations")
    entries: list[tuple[int, Mapping[str, Any]]] = []
    if isinstance(locations, list):
        entries = [
            (i, loc) for i, loc in enumerate(locations) if isinstance(loc, Mapping)
        ]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    problems: list[str] = []
    pair: list[Located] = []
    for roles, name in (
        ((ENTRY_POINT_ROLE,), "entry_point"),
        (ROOT_CAUSE_ROLES, "root_cause"),
    ):
        found = next(((i, loc) for i, loc in entries if loc.get("role") in roles), None)
        if found is None:
            problems.append(f"no location has the role {name}")
            continue
        i, loc = found
        file = loc.get("file")
        line = _finding_line(loc.get("line"))
        if not isinstance(file, str) or not file.strip():
            problems.append(f"locations[{i}], the {name}, has no file")
        elif line is None:
            problems.append(
                f'locations[{i}], the {name}, needs a line: a line number, or a range such as "120-134"'
            )
        else:
            raw = loc.get("line")
            pair.append(
                Located(file, line, i, range_start=isinstance(raw, str) and "-" in raw)
            )
    if problems:
        raise UnscoredFinding("; ".join(problems))
    return pair[0], pair[1]


@dataclass(frozen=True)
class ScoredPath:
    """One path of a finding as it is scored: an entry point and a root-cause location."""

    entry_point: Located
    root_cause: Located
    index: int | None
    """Its position in the finding's ``paths``; ``None`` for the path made of the finding's first
    ``entry_point`` and first ``root_cause`` location, when it has no ``paths``."""


def scored_paths(finding: Mapping[str, Any]) -> list[ScoredPath]:
    """The paths of the finding that the match scores.

    They are the finding's ``paths``, each an object with an ``entry_point`` and a ``root_cause``
    location, which each need a ``file`` and a ``line`` as in :func:`scored_locations`. A finding
    without ``paths`` has one path, the pair of :func:`scored_locations`.

    Raises:
        UnscoredFinding: With everything that is missing, if any path cannot be scored, ``paths`` is
            empty or not a list, or it has more than :data:`MAX_PATHS` paths.
    """
    paths = finding.get("paths")
    if paths is None:
        entry_point, root_cause = scored_locations(finding)
        return [ScoredPath(entry_point, root_cause, None)]
    if not isinstance(paths, list) or not paths:
        raise UnscoredFinding("paths must be a non-empty list")
    if len(paths) > MAX_PATHS:  # pyright: ignore[reportUnknownArgumentType]
        raise UnscoredFinding(
            f"paths has {len(paths)} paths, more than the {MAX_PATHS} allowed"  # pyright: ignore[reportUnknownArgumentType]
        )
    problems: list[str] = []
    scored: list[ScoredPath] = []
    for i, path in enumerate(paths):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if not isinstance(path, Mapping):
            problems.append(f"paths[{i}] must be an object")
            continue
        ends: list[Located] = []
        for name in ("entry_point", "root_cause"):
            end = path.get(name)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            where = f"paths[{i}].{name}"
            if not isinstance(end, Mapping):
                problems.append(f"{where} must be an object with a file and a line")
                continue
            file = end.get("file")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            raw = end.get("line")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            line = _finding_line(raw)
            if not isinstance(file, str) or not file.strip():
                problems.append(f"{where} has no file")
            elif line is None:
                problems.append(
                    f'{where} needs a line: a line number, or a range such as "120-134"'
                )
            else:
                ends.append(
                    Located(
                        file, line, i, range_start=isinstance(raw, str) and "-" in raw
                    )
                )
        if len(ends) == 2:
            scored.append(ScoredPath(ends[0], ends[1], i))
    if problems:
        raise UnscoredFinding("; ".join(problems))
    return scored


@dataclass(frozen=True)
class Endpoint:
    """How one end of the finding compares with the same end of a reference entry."""

    file: str
    line: int | str
    """The reference's line, as the reference gives it."""
    matched: bool
    delta: int | None
    """The finding's line minus the nearest line of the reference's span, 0 inside it; ``None`` when the
    paths differ or the reference line is unusable."""

    def as_dict(self) -> dict[str, Any]:
        """The comparison as ``result.json`` records it."""
        return {
            "file": self.file,
            "line": self.line,
            "matched": self.matched,
            "delta": self.delta,
        }


@dataclass(frozen=True)
class EntryMatch:
    """How the finding compares with one reference entry."""

    entry: int
    """The entry's position in the reference's ``entries``."""
    entry_point: Endpoint
    critical_operation: Endpoint

    @property
    def matched(self) -> bool:
        """Whether both ends matched."""
        return self.entry_point.matched and self.critical_operation.matched

    def as_dict(self) -> dict[str, Any]:
        """The comparison as ``result.json`` records it."""
        return {
            "entry": self.entry,
            "matched": self.matched,
            "entry_point": self.entry_point.as_dict(),
            "critical_operation": self.critical_operation.as_dict(),
        }


@dataclass(frozen=True)
class Match:
    """The match of a finding with every usable entry of a reference."""

    line_tolerance: int
    entries: list[EntryMatch] = field(default_factory=list[EntryMatch])
    """One per usable entry, in the reference's order."""
    skipped: list[int] = field(default_factory=list[int])
    """The entries left out, by position: those with line 0, or no usable line, on either end."""

    @property
    def matched(self) -> bool:
        """Whether any one entry matched: VulnGym's advisory-level coverage."""
        return any(e.matched for e in self.entries)


def _endpoint(found: Located, reference: Mapping[str, Any], tolerance: int) -> Endpoint:
    """VulnGym's ``_endpoint_match``, with a reference range taken as a span."""
    ref_file = reference.get("file")
    ref_line = reference.get("line", 0)
    shown_file = ref_file if isinstance(ref_file, str) else ""
    shown_line = (
        ref_line
        if isinstance(ref_line, int | str) and not isinstance(ref_line, bool)
        else 0
    )
    f_file = normalize_path(found.file)
    span = reference_span(ref_line)
    if not f_file or f_file != normalize_path(ref_file) or span is None or span[0] == 0:
        return Endpoint(shown_file, shown_line, False, None)
    start, end = span
    delta = (
        found.line - start
        if found.line < start
        else found.line - end
        if found.line > end
        else 0
    )
    return Endpoint(shown_file, shown_line, abs(delta) <= tolerance, delta)


def _usable_ends(entry: object) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    """The entry's two ends, if both have a usable line: not 0, which VulnGym leaves out."""
    if not isinstance(entry, Mapping):
        return None
    ends: list[Mapping[str, Any]] = []
    for key in ("entry_point", "critical_operation"):
        end = entry.get(key)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if not isinstance(end, Mapping):
            return None
        span = reference_span(end.get("line", 0))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        if span is None or span[0] == 0:
            return None
        ends.append(end)  # pyright: ignore[reportUnknownArgumentType]
    return ends[0], ends[1]


def usable_entries(entries: Sequence[object]) -> list[int]:
    """The positions of the reference entries that a finding can match."""
    return [i for i, entry in enumerate(entries) if _usable_ends(entry) is not None]


def match_entries(
    entry_point: Located,
    root_cause: Located,
    entries: Sequence[object],
    tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> Match:
    """Match the finding's pair with each reference entry, as VulnGym matches a finding with an advisory.

    Args:
        entry_point: The finding's entry point, from :func:`scored_locations`.
        root_cause: The finding's root-cause location, from :func:`scored_locations`.
        entries: The reference finding's ``entries``, each with an ``entry_point`` and a
            ``critical_operation`` that have a ``file`` and a ``line``.
        tolerance: The largest ``|Δline|`` that matches, on each end.

    Raises:
        ValueError: If ``tolerance`` is negative.
    """
    if tolerance < 0:
        raise ValueError(f"the line tolerance must be 0 or more, not {tolerance}")
    result = Match(tolerance)
    for i, entry in enumerate(entries):
        ends = _usable_ends(entry)
        if ends is None:
            result.skipped.append(i)
            continue
        ep, op = ends
        result.entries.append(
            EntryMatch(
                i,
                _endpoint(entry_point, ep, tolerance),
                _endpoint(root_cause, op, tolerance),
            )
        )
    return result


@dataclass(frozen=True)
class PathMatch:
    """How one submitted path compares with every usable reference entry."""

    path: ScoredPath
    entries: list[EntryMatch]
    """One per usable entry, in the reference's order."""
    matched_entry: int | None
    """The reference entry, by position, that the one-to-one matching gave this path; ``None`` if it
    gave it none, even when the path matches an entry that another path took."""


@dataclass(frozen=True)
class PathsMatch:
    """The one-to-one matching of a finding's paths with a reference's usable entries."""

    line_tolerance: int
    paths: list[PathMatch]
    """One per submitted path, in the finding's order."""
    reference_paths: int
    """How many reference entries are usable."""
    skipped: list[int] = field(default_factory=list[int])
    """The entries left out, by position: those with line 0, or no usable line, on either end."""

    @property
    def matched(self) -> int:
        """How many pairs of a submitted path and a reference entry the matching made."""
        return sum(1 for p in self.paths if p.matched_entry is not None)

    @property
    def precision(self) -> float:
        """The share of the submitted paths that were matched."""
        return self.matched / len(self.paths) if self.paths else 0.0

    @property
    def recall(self) -> float:
        """The share of the usable reference entries that were matched."""
        return self.matched / self.reference_paths if self.reference_paths else 0.0

    @property
    def f1(self) -> float:
        """The harmonic mean of precision and recall; 0 when both are 0."""
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0


def match_paths(
    paths: Sequence[ScoredPath],
    entries: Sequence[object],
    tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> PathsMatch:
    """Match a finding's paths one-to-one with the reference entries, as many pairs as can be.

    A path and an entry can pair when the path matches the entry as :func:`match_entries` matches a
    pair, so a path listed twice, or two paths near one entry, count once.

    Args:
        paths: The finding's paths, from :func:`scored_paths`.
        entries: The reference finding's ``entries``.
        tolerance: The largest ``|Δline|`` that matches, on each end.

    Raises:
        ValueError: If ``tolerance`` is negative.
    """
    if tolerance < 0:
        raise ValueError(f"the line tolerance must be 0 or more, not {tolerance}")
    per_path = [
        match_entries(p.entry_point, p.root_cause, entries, tolerance) for p in paths
    ]
    usable = usable_entries(entries)
    candidates = [[e.entry for e in m.entries if e.matched] for m in per_path]
    # Kuhn's augmenting paths: maximum bipartite matching; the inputs are a handful of paths and entries.
    owner: dict[int, int] = {}

    def augment(path: int, seen: set[int]) -> bool:
        for entry in candidates[path]:
            if entry in seen:
                continue
            seen.add(entry)
            if entry not in owner or augment(owner[entry], seen):
                owner[entry] = path
                return True
        return False

    for i in range(len(paths)):
        _ = augment(i, set())
    matched_entry = {path: entry for entry, path in owner.items()}
    return PathsMatch(
        line_tolerance=tolerance,
        paths=[
            PathMatch(p, m.entries, matched_entry.get(i))
            for i, (p, m) in enumerate(zip(paths, per_path, strict=True))
        ],
        reference_paths=len(usable),
        skipped=[i for i in range(len(entries)) if i not in usable],
    )
