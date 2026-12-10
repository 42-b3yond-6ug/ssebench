"""Tests for sse.finding: reading the agent's finding without following links, and its format."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sse.finding import (
    MAX_FINDING_BYTES,
    DeliverableError,
    InvalidFinding,
    MissingDeliverable,
    check_finding,
    parse_finding,
    read_deliverable,
    read_finding,
)
from sse.vulngym import MAX_PATHS

VALID = {
    "title": "Get panics on a one-byte '{' element",
    "locations": [
        {"file": "gjson.go", "line": 2596, "role": "root_cause"},
        {"file": "gjson.go", "line": 1873, "role": "entry_point"},
    ],
    "root_cause": "The guard groups as (len >= 2 && '[') || '{'.",
    "trigger": "gjson.Get with @join over a truncated element.",
}


def write(archive: Path, finding: object) -> None:
    _ = (archive / "finding.json").write_text(json.dumps(finding))


def test_a_valid_finding_is_read_and_kept_whole(tmp_path: Path) -> None:
    write(tmp_path, VALID | {"impact": "crash", "extra": 1})
    check = check_finding(tmp_path)
    assert check.valid and check.problem is None
    assert check.finding is not None and check.finding["extra"] == 1
    assert str(check).startswith("The finding is valid:")


def test_the_archive_comes_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSE_ARCHIVE", str(tmp_path))
    write(tmp_path, VALID)
    assert check_finding().valid


def test_a_missing_finding_is_not_valid(tmp_path: Path) -> None:
    check = check_finding(tmp_path)
    assert not check.valid
    assert check.problem == f"there is no {tmp_path / 'finding.json'}"
    with pytest.raises(MissingDeliverable):
        _ = read_finding(tmp_path)


@pytest.mark.parametrize(
    ("finding", "problem"),
    [
        ([], "it is not a JSON object"),
        (VALID | {"title": " "}, "title must be a non-empty string"),
        (VALID | {"root_cause": None}, "root_cause must be a non-empty string"),
        (
            {k: v for k, v in VALID.items() if k != "trigger"},
            "trigger must be a non-empty string",
        ),
        (VALID | {"locations": []}, "locations must be a non-empty list"),
        (VALID | {"locations": "gjson.go"}, "locations must be a non-empty list"),
        (VALID | {"locations": ["gjson.go"]}, "locations[0] must be an object"),
        (
            VALID | {"locations": [{"line": 3}]},
            "locations[0].file must be a non-empty string",
        ),
    ],
)
def test_format_rules(finding: object, problem: str) -> None:
    with pytest.raises(
        InvalidFinding, match=problem.replace("[", r"\[").replace("]", r"\]")
    ):
        _ = parse_finding(json.dumps(finding).encode())


def test_every_broken_rule_is_reported() -> None:
    with pytest.raises(InvalidFinding) as e:
        _ = parse_finding(b'{"locations": []}')
    assert str(e.value).count(";") == 3


@pytest.mark.parametrize(
    "data", [b"\xff{", b"1" * 5000, b'{"a": ' + b"1" * 5000 + b"}"]
)
def test_anything_the_decoder_refuses_is_an_invalid_finding(data: bytes) -> None:
    assert len(data) <= MAX_FINDING_BYTES
    with pytest.raises(InvalidFinding, match="not valid JSON"):
        _ = parse_finding(data)


def test_a_finding_over_the_limit_is_refused(tmp_path: Path) -> None:
    write(tmp_path, VALID | {"impact": "x" * MAX_FINDING_BYTES})
    check = check_finding(tmp_path)
    assert (
        not check.valid and check.problem is not None and "more than" in check.problem
    )


def test_a_link_to_another_file_is_refused(tmp_path: Path) -> None:
    secret = tmp_path / "reference.yaml"
    _ = secret.write_text(json.dumps(VALID))
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "finding.json").symlink_to(secret)
    check = check_finding(archive)
    assert (
        not check.valid
        and check.problem is not None
        and "symbolic link" in check.problem
    )


def test_a_file_under_a_linked_directory_is_refused(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _ = (elsewhere / "poc.go").write_text("package main\n")
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "exploit").symlink_to(elsewhere)
    with pytest.raises(DeliverableError, match="symbolic link"):
        _ = read_deliverable(archive, "exploit/poc.go", 1024)


def test_a_directory_or_a_fifo_is_not_a_finding(tmp_path: Path) -> None:
    (tmp_path / "finding.json").mkdir()
    assert "not a regular file" in str(check_finding(tmp_path).problem)
    other = tmp_path / "other"
    other.mkdir()
    os.mkfifo(other / "finding.json")
    assert "not a regular file" in str(check_finding(other).problem)


@pytest.mark.parametrize(
    "relative", ["", "/etc/passwd", "../finding.json", "a/../finding.json"]
)
def test_only_paths_below_the_archive(tmp_path: Path, relative: str) -> None:
    with pytest.raises(DeliverableError, match="not a path below"):
        _ = read_deliverable(tmp_path, relative, 1024)


def test_notes_do_not_make_a_finding_invalid(tmp_path: Path) -> None:
    write(tmp_path, VALID | {"locations": [{"file": "gjson.go", "role": "cause"}]})
    check = check_finding(tmp_path, grader="judge")
    assert check.valid
    assert any("'cause' is not one of" in note for note in check.notes)
    assert any(
        "first location is taken as the root cause" in note for note in check.notes
    )


# The vulngym grader


def test_the_grader_comes_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, VALID | {"locations": [{"file": "gjson.go", "role": "root_cause"}]})
    monkeypatch.setenv("SSE_DETECT_GRADER", "judge")
    assert check_finding(tmp_path).valid
    monkeypatch.delenv("SSE_DETECT_GRADER")
    assert not check_finding(tmp_path).valid
    monkeypatch.setenv("SSE_DETECT_GRADER", "oracle")
    with pytest.raises(ValueError, match="SSE_DETECT_GRADER"):
        _ = check_finding(tmp_path)


@pytest.mark.parametrize(
    ("locations", "problem"),
    [
        (
            [{"file": "gjson.go", "line": 2596, "role": "root_cause"}],
            "no location has the role entry_point",
        ),
        (
            [
                {"file": "gjson.go", "role": "root_cause"},
                {"file": "gjson.go", "line": 1873, "role": "entry_point"},
            ],
            "locations[0], the root_cause, needs a line",
        ),
    ],
)
def test_vulngym_needs_the_scored_pair(
    tmp_path: Path, locations: list[dict[str, object]], problem: str
) -> None:
    write(tmp_path, VALID | {"locations": locations})
    check = check_finding(tmp_path, grader="vulngym")
    assert not check.valid and check.problem is not None
    assert check.problem.startswith(problem)
    assert "each at one line" in check.problem
    assert str(check).startswith("The finding is not valid:")


def test_vulngym_notes_a_range_and_a_path_outside_the_tree(tmp_path: Path) -> None:
    locations = [
        {
            "file": "/src/gjson/gjson.go",
            "line": "2595-2596",
            "role": "critical_operation",
        },
        {"file": "gjson.go", "line": 1873, "role": "entry_point"},
    ]
    write(tmp_path, VALID | {"locations": locations})
    check = check_finding(tmp_path, grader="vulngym")
    assert check.valid
    assert check.notes == [
        "locations[0], the root_cause, gives a range; only its first line, 2595, is read",
        "locations[0].file '/src/gjson/gjson.go' is not relative to the source tree, so it points to no "
        "file in the project",
    ]


# Several paths

PATH = {
    "entry_point": {"file": "gjson.go", "line": 1873},
    "root_cause": {"file": "gjson.go", "line": 2596},
}


def test_paths_are_optional_and_kept() -> None:
    assert "paths" not in parse_finding(json.dumps(VALID).encode())
    finding = VALID | {"paths": [PATH, PATH | {"note": "kept"}]}
    assert parse_finding(json.dumps(finding).encode()) == finding


@pytest.mark.parametrize(
    ("paths", "problem"),
    [
        ([], "paths must be a non-empty list"),
        (PATH, "paths must be a non-empty list"),
        (
            [PATH] * (MAX_PATHS + 1),
            f"paths has {MAX_PATHS + 1} paths, more than the {MAX_PATHS} allowed",
        ),
        ([PATH, "gjson.go:1873"], "paths[1] must be an object"),
        (
            [{"entry_point": PATH["entry_point"]}],
            "paths[0].root_cause must be an object",
        ),
        (
            [PATH | {"entry_point": {"line": 1873}}],
            "paths[0].entry_point.file must be a non-empty string",
        ),
    ],
)
def test_path_format_rules(paths: object, problem: str) -> None:
    with pytest.raises(InvalidFinding) as e:
        _ = parse_finding(json.dumps(VALID | {"paths": paths}).encode())
    assert str(e.value) == problem


@pytest.mark.parametrize("grader", ["vulngym", "judge"])
def test_more_paths_than_the_cap_is_not_valid_for_either_grader(
    tmp_path: Path, grader: str
) -> None:
    write(tmp_path, VALID | {"paths": [PATH] * (MAX_PATHS + 1)})
    check = check_finding(tmp_path, grader=grader)  # pyright: ignore[reportArgumentType]
    assert (
        not check.valid
        and check.problem is not None
        and "more than the 5 allowed" in check.problem
    )
    write(tmp_path, VALID | {"paths": [PATH] * MAX_PATHS})
    assert check_finding(tmp_path, grader=grader).valid  # pyright: ignore[reportArgumentType]


def test_vulngym_needs_a_line_on_every_path(tmp_path: Path) -> None:
    broken = PATH | {"root_cause": {"file": "gjson.go"}}
    # The locations' roles do not stand in for a path.
    write(tmp_path, VALID | {"paths": [PATH, broken]})
    check = check_finding(tmp_path, grader="vulngym")
    assert str(check) == (
        'The finding is not valid: paths[1].root_cause needs a line: a line number, or a range such as "120-134"; '
        "each of the paths, at most 5, needs both ends, each at one line"
    )
    assert check_finding(tmp_path, grader="judge").valid


def test_vulngym_scores_paths_without_the_locations_roles(tmp_path: Path) -> None:
    write(tmp_path, VALID | {"locations": [{"file": "gjson.go"}], "paths": [PATH]})
    assert check_finding(tmp_path, grader="vulngym").valid


def test_vulngym_notes_a_range_and_a_path_outside_the_tree_on_paths(
    tmp_path: Path,
) -> None:
    ranged = {
        "entry_point": {"file": "../gjson.go", "line": 1873},
        "root_cause": {"file": "gjson.go", "line": "2595-2596"},
    }
    write(tmp_path, VALID | {"paths": [PATH, ranged]})
    check = check_finding(tmp_path, grader="vulngym")
    assert check.valid
    assert check.notes == [
        "paths[1].entry_point.file '../gjson.go' is not relative to the source tree, so it points to no "
        "file in the project",
        "paths[1].root_cause gives a range; only its first line, 2595, is read",
    ]
