"""Tests for grading a detect run with the vulngym grader, and for choosing the grader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from detect import DetectGrade, grade_finding, grade_vulngym

FINDING: dict[str, Any] = {
    "title": "Get panics on a one-byte '{'",
    "root_cause": "The guard groups as (len >= 2 && '[') || '{'.",
    "trigger": "gjson.Get with @join over a truncated element.",
    "locations": [
        {"file": "./demo.go", "line": 6, "role": "root_cause"},
        {"file": "demo.go", "line": 13, "role": "entry_point"},
        {"file": "demo.go", "line": 400, "role": "entry_point"},
    ],
}


def entry(ep: tuple[str, int | str], op: tuple[str, int | str]) -> dict[str, Any]:
    return {
        "entry_point": {"file": ep[0], "line": ep[1], "code": "x", "desc": "x"},
        "critical_operation": {"file": op[0], "line": op[1], "code": "x", "desc": "x"},
    }


REFERENCE: dict[str, Any] = {
    "entries": [entry(("other.go", 1), ("demo.go", "5-6")), entry(("demo.go", 11), ("demo.go", "5-6"))]
}


class FakeDaemon:
    def __init__(self, reference: dict[str, Any]):
        self.reference = reference
        self.paths: list[str] = []

    def get(self, path: str) -> dict[str, Any]:
        self.paths.append(path)
        if path == "/admin/reference/finding":
            return {"finding": self.reference, "hints": None}
        raise AssertionError(f"the vulngym grader asked the daemon for {path}")


def grade(
    tmp_path: Path, finding: object | None, reference: dict[str, Any] = REFERENCE, tolerance: int = 5
) -> tuple[DetectGrade, FakeDaemon]:
    archive, results = tmp_path / "archive", tmp_path / "results"
    archive.mkdir(exist_ok=True)
    results.mkdir(exist_ok=True)
    if finding is not None:
        _ = (archive / "finding.json").write_text(json.dumps(finding))
    daemon = FakeDaemon(reference)
    graded = grade_vulngym(archive=archive, results=results, admin=lambda: daemon, tolerance=tolerance)  # pyright: ignore[reportArgumentType, reportReturnType]
    return graded, daemon


def test_a_finding_that_matches_an_entry_passes(tmp_path: Path) -> None:
    graded, daemon = grade(tmp_path, FINDING)
    assert (graded.status, graded.grader, graded.finding_valid, graded.error_msg) == ("passed", "vulngym", True, None)
    assert graded.score is None and graded.judge is None and graded.judge_cost_usd == 0
    assert daemon.paths == ["/admin/reference/finding"]
    report = graded.vulngym
    assert report is not None
    assert report["line_tolerance"] == 5
    assert report["entry_point"] == {"file": "demo.go", "line": 13, "location": 1}
    assert report["root_cause"] == {"file": "./demo.go", "line": 6, "location": 0}
    assert [e["matched"] for e in report["entries"]] == [False, True]
    second = report["entries"][1]
    assert second["entry"] == 1
    assert second["entry_point"] == {"file": "demo.go", "line": 11, "matched": True, "delta": 2}
    assert second["critical_operation"] == {"file": "demo.go", "line": "5-6", "matched": True, "delta": 0}
    assert report["entries"][0]["entry_point"]["delta"] is None
    assert json.loads((tmp_path / "results" / "finding.json").read_text()) == FINDING


def test_a_finding_outside_the_tolerance_fails(tmp_path: Path) -> None:
    graded, _ = grade(tmp_path, FINDING, tolerance=1)
    assert graded.status == "failed"
    assert graded.error_msg == "No reference entry matched within 1 lines"
    assert graded.vulngym is not None and graded.vulngym["line_tolerance"] == 1


def test_a_finding_without_an_entry_point_fails_with_the_reason(tmp_path: Path) -> None:
    graded, _ = grade(tmp_path, FINDING | {"locations": FINDING["locations"][:1]})
    assert (graded.status, graded.finding_valid) == ("failed", True)
    assert graded.error_msg == "Not scored: no location has the role entry_point"
    assert graded.vulngym == {"line_tolerance": 5}


def test_a_missing_or_invalid_finding_fails_without_the_reference(tmp_path: Path) -> None:
    graded, daemon = grade(tmp_path, None)
    assert (graded.status, graded.grader, graded.error_msg) == ("failed", "vulngym", "No finding")
    graded, daemon = grade(tmp_path, {"title": "x"})
    assert graded.status == "failed" and graded.error_msg is not None
    assert graded.error_msg.startswith("Invalid finding: ")
    assert daemon.paths == []


@pytest.mark.parametrize(
    "reference",
    [
        {"entries": []},
        {"entries": [entry(("demo.go", 0), ("demo.go", 6))]},
        {"entries": [{"entry_point": {"file": "demo.go"}}]},
        {},
    ],
)
def test_a_reference_without_a_usable_entry_is_an_error(tmp_path: Path, reference: dict[str, Any]) -> None:
    for finding in (FINDING, FINDING | {"locations": FINDING["locations"][:1]}):
        graded, _ = grade(tmp_path, finding, reference)
        assert graded.status == "error"
        assert graded.error_msg == "The reference finding has no entry with a usable line on both ends"


def test_the_judge_grader_runs_the_judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSE_JUDGE_FILE", raising=False)
    (tmp_path / "archive").mkdir()
    (tmp_path / "results").mkdir()
    _ = (tmp_path / "archive" / "finding.json").write_text(json.dumps(FINDING))
    graded = grade_finding(
        grader="judge",
        archive=tmp_path / "archive",
        results=tmp_path / "results",
        admin=lambda: FakeDaemon(REFERENCE),  # pyright: ignore[reportArgumentType, reportReturnType]
        tolerance=5,
    )
    assert (graded.status, graded.grader) == ("error", "judge")
    assert graded.error_msg == "Judge failed: the run has no judge model"
