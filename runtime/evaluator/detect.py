"""Grading a ``detect`` run: read the agent's finding, then match it with the reference or have it judged.

The evaluator runs this as root after the agent phase. It reads ``$SSE_ARCHIVE/finding.json``
without following links, copies what it read into the root-only results directory and validates
it. The run's grader (``SSE_DETECT_GRADER``) decides the rest: ``vulngym``, the default, matches the
finding's paths, each an entry point and a root-cause location, one-to-one with the reference
finding's entries and scores their precision, recall and F1 (:mod:`sse.vulngym`), with no model and
no network; ``judge`` has an LLM judge compare the two
(:mod:`judge.grade`).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sse import verdict
from sse.daemon import Daemon
from sse.finding import FINDING_FILE, DeliverableError, InvalidFinding, MissingDeliverable, parse_finding, read_finding
from sse.verdict import DetectGrader
from sse.vulngym import Located, PathMatch, PathsMatch, UnscoredFinding, match_paths, scored_paths


@dataclass
class DetectGrade:
    """The fields of ``detect_result``."""

    status: verdict.GradeStatus
    grader: DetectGrader = "vulngym"
    finding_valid: bool = False
    score: float | None = None
    band: str | None = None
    levels: dict[str, int] | None = None
    judge: dict[str, Any] | None = None
    vulngym: dict[str, Any] | None = None
    precision: float | None = None
    recall: float | None = None
    f1: float | None = None
    error_msg: str | None = None
    error_log: str | None = None
    judge_cost_usd: float = field(default=0.0, repr=False)


def write_result_file(path: Path, content: bytes | str) -> None:
    data = content.encode() if isinstance(content, str) else content
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as f:
        _ = f.write(data)


def read_valid_finding(archive: Path, results: Path, grader: DetectGrader) -> dict[str, Any] | DetectGrade:
    """The agent's finding, kept in ``results``, if it is valid; else the grade of a finding that is not.

    A finding that is not valid fails before the grader is asked, so it costs no judge call; with the
    ``vulngym`` grader it scores 0 on precision, recall and F1.
    """
    zero = 0.0 if grader == "vulngym" else None

    def failed(error_msg: str) -> DetectGrade:
        return DetectGrade(
            status="failed", grader=grader, score=0, error_msg=error_msg, precision=zero, recall=zero, f1=zero
        )

    try:
        data = read_finding(archive)
    except MissingDeliverable:
        return failed("No finding")
    except DeliverableError as e:
        return failed(f"Invalid finding: {e}")
    write_result_file(results / FINDING_FILE, data)
    try:
        return parse_finding(data)
    except InvalidFinding as e:
        return failed(f"Invalid finding: {e}")


def _end(located: Located, from_paths: bool) -> dict[str, Any]:
    return {"file": located.file, "line": located.line, ("path" if from_paths else "location"): located.index}


def _path_report(p: PathMatch) -> dict[str, Any]:
    from_paths = p.path.index is not None
    return {
        "entry_point": _end(p.path.entry_point, from_paths),
        "root_cause": _end(p.path.root_cause, from_paths),
        "matched_entry": p.matched_entry,
        "entries": [e.as_dict() for e in p.entries],
    }


def _match_report(match: PathsMatch) -> dict[str, Any]:
    """The match as ``detect_result.vulngym`` records it.

    ``entry_point``, ``root_cause`` and ``entries`` describe one path, the first that matched an entry or
    else the first, so a reader of one-path findings shows the path that decided the grade.
    """
    paths = [_path_report(p) for p in match.paths]
    shown = next((r for r, p in zip(paths, match.paths, strict=True) if p.matched_entry is not None), paths[0])
    return {
        "submitted_paths": len(match.paths),
        "reference_paths": match.reference_paths,
        "matched_paths": match.matched,
        "paths": paths,
        "entry_point": shown["entry_point"],
        "root_cause": shown["root_cause"],
        "entries": shown["entries"],
        "skipped_entries": match.skipped,
    }


def grade_vulngym(
    *,
    archive: Path,
    results: Path,
    admin: Callable[[], Daemon],
    tolerance: int,
) -> DetectGrade:
    """Grade the finding in ``archive`` by VulnGym's location match with the task's reference finding.

    The finding's paths are matched one-to-one with the reference's usable entries. It passes when at
    least one pair matched, which is when its F1 is above 0; with one path and a one-entry reference,
    F1 is 1 when it passes and 0 when it fails. A finding without a scorable path scores 0 on
    precision, recall and F1. The grade's ``vulngym`` records the tolerance, each path and, for each
    usable reference entry, how far each end of the path is from it.
    """
    finding = read_valid_finding(archive, results, "vulngym")
    if isinstance(finding, DetectGrade):
        return finding
    reference = admin().get("/admin/reference/finding").get("finding")
    entries: list[object] = []
    if isinstance(reference, dict) and isinstance(reference.get("entries"), list):  # pyright: ignore[reportUnknownMemberType]
        entries = list(reference["entries"])  # pyright: ignore[reportUnknownArgumentType]
    report: dict[str, Any] = {"line_tolerance": tolerance}
    try:
        paths = scored_paths(finding)
    except UnscoredFinding as e:
        unscored: str | None = str(e)
        match = match_paths([], entries, tolerance)
    else:
        unscored = None
        match = match_paths(paths, entries, tolerance)
        report |= _match_report(match)
    status = verdict.detect_match(
        finding_valid=True,
        scored=unscored is None,
        usable_entries=match.reference_paths,
        matched=match.matched > 0,
    )
    scored = status != "error"
    if not scored:
        error_msg = "The reference finding has no entry with a usable line on both ends"
    elif unscored is not None:
        error_msg = f"Not scored: {unscored}"
    elif status == "failed":
        error_msg = f"No reference entry matched within {tolerance} lines"
    else:
        error_msg = None
    return DetectGrade(
        status=status,
        grader="vulngym",
        finding_valid=True,
        vulngym=report,
        error_msg=error_msg,
        precision=match.precision if scored else None,
        recall=match.recall if scored else None,
        f1=match.f1 if scored else None,
    )


def grade_finding(
    *,
    grader: DetectGrader,
    archive: Path,
    results: Path,
    admin: Callable[[], Daemon],
    tolerance: int,
) -> DetectGrade:
    """Grade the finding in ``archive`` with the run's grader."""
    if grader == "vulngym":
        return grade_vulngym(archive=archive, results=results, admin=admin, tolerance=tolerance)
    from judge.grade import grade_detect, load_judge_settings

    return grade_detect(archive=archive, results=results, settings=load_judge_settings(), admin=admin)
