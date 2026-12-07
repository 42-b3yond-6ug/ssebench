"""Grading a ``detect`` run: read the agent's finding, then match it with the reference or have it judged.

The evaluator runs this as root after the agent phase. It reads ``$SSE_ARCHIVE/finding.json``
without following links, copies what it read into the root-only results directory and validates
it. The run's grader (``SSE_DETECT_GRADER``) decides the rest: ``vulngym``, the default, matches the
finding's entry point and root-cause location with the reference finding's entries
(:mod:`sse.vulngym`), with no model and no network; ``judge`` has an LLM judge compare the two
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
from sse.vulngym import UnscoredFinding, match_entries, scored_locations, usable_entries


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

    A finding that is not valid fails before the grader is asked, so it costs no judge call.
    """
    try:
        data = read_finding(archive)
    except MissingDeliverable:
        return DetectGrade(status="failed", grader=grader, score=0, error_msg="No finding")
    except DeliverableError as e:
        return DetectGrade(status="failed", grader=grader, score=0, error_msg=f"Invalid finding: {e}")
    write_result_file(results / FINDING_FILE, data)
    try:
        return parse_finding(data)
    except InvalidFinding as e:
        return DetectGrade(status="failed", grader=grader, score=0, error_msg=f"Invalid finding: {e}")


def grade_vulngym(
    *,
    archive: Path,
    results: Path,
    admin: Callable[[], Daemon],
    tolerance: int,
) -> DetectGrade:
    """Grade the finding in ``archive`` by VulnGym's location match with the task's reference finding.

    The grade's ``vulngym`` records the tolerance, the finding's scored pair and, for each usable
    reference entry, how far each end is from it.
    """
    finding = read_valid_finding(archive, results, "vulngym")
    if isinstance(finding, DetectGrade):
        return finding
    reference = admin().get("/admin/reference/finding").get("finding")
    entries: list[object] = []
    if isinstance(reference, dict) and isinstance(reference.get("entries"), list):  # pyright: ignore[reportUnknownMemberType]
        entries = list(reference["entries"])  # pyright: ignore[reportUnknownArgumentType]
    report: dict[str, Any] = {"line_tolerance": tolerance}
    usable = usable_entries(entries)
    try:
        entry_point, root_cause = scored_locations(finding)
    except UnscoredFinding as e:
        unscored: str | None = str(e)
        matched = False
    else:
        unscored = None
        match = match_entries(entry_point, root_cause, entries, tolerance)
        matched = match.matched
        report |= {
            "entry_point": {"file": entry_point.file, "line": entry_point.line, "location": entry_point.index},
            "root_cause": {"file": root_cause.file, "line": root_cause.line, "location": root_cause.index},
            "entries": [e.as_dict() for e in match.entries],
            "skipped_entries": match.skipped,
        }
    status = verdict.detect_match(
        finding_valid=True, scored=unscored is None, usable_entries=len(usable), matched=matched
    )
    if status == "error":
        error_msg = "The reference finding has no entry with a usable line on both ends"
    elif unscored is not None:
        error_msg = f"Not scored: {unscored}"
    elif status == "failed":
        error_msg = f"No reference entry matched within {tolerance} lines"
    else:
        error_msg = None
    return DetectGrade(status=status, grader="vulngym", finding_valid=True, vulngym=report, error_msg=error_msg)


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
