"""Tests for sse.vulngym: VulnGym's location match, on VulnGym's own examples and on SSEBench's findings."""

from __future__ import annotations

import re
from typing import Any

import pytest

from sse.vulngym import (
    DEFAULT_LINE_TOLERANCE,
    MAX_PATHS,
    Located,
    UnscoredFinding,
    match_entries,
    match_paths,
    normalize_path,
    reference_span,
    scored_locations,
    scored_paths,
)


def point(file: str, line: int | str) -> dict[str, Any]:
    return {"file": file, "line": line}


def entry(ep: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    return {"entry_point": ep, "critical_operation": op}


def finding(*locations: dict[str, Any]) -> dict[str, Any]:
    return {"locations": list(locations)}


def loc(file: str, line: int | str, role: str) -> dict[str, Any]:
    return {"file": file, "line": line, "role": role}


def matches(
    found: dict[str, Any],
    entries: list[dict[str, Any]],
    tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> bool:
    ep, rc = scored_locations(found)
    return match_entries(ep, rc, entries, tolerance).matched


# VulnGym's examples/example_result.jsonl (commit abfcb1aa), with the ground-truth entries of
# data/entries.jsonl that they name.

ENTRY_00057 = entry(
    point("src/lib/components/chat/MessageInput/CommandSuggestionList.svelte", 97),
    point("src/lib/components/common/RichTextInput.svelte", 348),
)
ENTRY_00058 = entry(
    point("internal/distributed/proxy/service.go", 245),
    point("internal/proxy/authentication_interceptor.go", 84),
)
# GHSA-6QV9-48XG-FC7F has three entries; the example hits the second.
ADVISORY_6QV9 = [
    entry(
        point("libs/core/langchain_core/prompts/prompt.py", 251),
        point("libs/core/langchain_core/prompts/prompt.py", 198),
    ),
    entry(
        point("libs/core/langchain_core/prompts/string.py", 111),
        point("libs/core/langchain_core/utils/mustache.py", 382),
    ),
    entry(
        point("libs/core/langchain_core/prompts/string.py", 32),
        point("libs/core/langchain_core/prompts/string.py", 71),
    ),
]
# The example's note gives the source line as off by 14; the entry is not in the published data.
ENTRY_00059 = entry(
    point("backend/open_webui/utils/middleware.py", 2321),
    point("src/lib/components/chat/Chat.svelte", 441),
)


def test_f1_an_exact_match_is_credited() -> None:
    f1 = finding(
        loc(
            "src/lib/components/chat/MessageInput/CommandSuggestionList.svelte",
            97,
            "entry_point",
        ),
        loc(
            "src/lib/components/common/RichTextInput.svelte", 348, "critical_operation"
        ),
    )
    assert matches(f1, [ENTRY_00057])


def test_f2_a_match_within_the_tolerance_with_a_dot_slash_prefix_is_credited() -> None:
    f2 = finding(
        loc("./internal/distributed/proxy/service.go", 243, "entry_point"),
        loc("internal/proxy/authentication_interceptor.go", 88, "root_cause"),
    )
    ep, rc = scored_locations(f2)
    result = match_entries(ep, rc, [ENTRY_00058])
    assert result.matched
    only = result.entries[0]
    assert (only.entry_point.delta, only.critical_operation.delta) == (-2, 4)


def test_f3_hitting_one_entry_of_an_advisory_covers_it() -> None:
    f3 = finding(
        loc("libs/core/langchain_core/prompts/string.py", 111, "entry_point"),
        loc("libs/core/langchain_core/utils/mustache.py", 382, "root_cause"),
        loc("libs/core/langchain_core/prompts/string.py", 45, "trace"),
    )
    ep, rc = scored_locations(f3)
    result = match_entries(ep, rc, ADVISORY_6QV9)
    assert result.matched
    assert [e.matched for e in result.entries] == [False, True, False]


def test_f4_a_source_line_off_by_14_is_not_credited() -> None:
    f4 = finding(
        loc("backend/open_webui/utils/middleware.py", 2335, "entry_point"),
        loc("src/lib/components/chat/Chat.svelte", 441, "root_cause"),
    )
    ep, rc = scored_locations(f4)
    result = match_entries(ep, rc, [ENTRY_00059])
    assert not result.matched
    assert result.entries[0].entry_point.delta == 14
    assert result.entries[0].critical_operation.matched


def test_f5_unmatched_noise_is_not_credited() -> None:
    f5 = finding(
        loc("backend/open_webui/utils/unused_helper.py", 10, "entry_point"),
        loc("backend/open_webui/utils/unused_helper.py", 42, "root_cause"),
    )
    ep, rc = scored_locations(f5)
    result = match_entries(ep, rc, [ENTRY_00057])
    assert not result.matched
    assert result.entries[0].entry_point.delta is None


# The policy's edges


@pytest.mark.parametrize(
    ("line", "credited"), [(92, True), (102, True), (91, False), (103, False)]
)
def test_the_tolerance_is_inclusive(line: int, credited: bool) -> None:
    f = finding(
        loc(
            "src/lib/components/chat/MessageInput/CommandSuggestionList.svelte",
            line,
            "entry_point",
        ),
        loc("src/lib/components/common/RichTextInput.svelte", 348, "root_cause"),
    )
    assert matches(f, [ENTRY_00057]) is credited


def test_the_tolerance_can_be_changed() -> None:
    f = finding(loc("a.go", 10, "entry_point"), loc("b.go", 20, "root_cause"))
    target = [entry(point("a.go", 12), point("b.go", 20))]
    assert not matches(f, target, tolerance=1)
    assert matches(f, target, tolerance=2)
    assert matches(
        finding(loc("a.go", 12, "entry_point"), loc("b.go", 20, "root_cause")),
        target,
        tolerance=0,
    )
    with pytest.raises(ValueError, match="0 or more"):
        _ = match_entries(*scored_locations(f), target, -1)


def test_the_direction_is_strict() -> None:
    swapped = finding(loc("b.go", 20, "entry_point"), loc("a.go", 10, "root_cause"))
    assert not matches(swapped, [entry(point("a.go", 10), point("b.go", 20))])


def test_both_ends_must_match_the_same_entry() -> None:
    f = finding(loc("a.go", 10, "entry_point"), loc("b.go", 20, "root_cause"))
    split = [
        entry(point("a.go", 10), point("c.go", 20)),
        entry(point("c.go", 10), point("b.go", 20)),
    ]
    assert not matches(f, split)


@pytest.mark.parametrize(
    ("given", "normal"),
    [
        ("./a/b.go", "a/b.go"),
        ("././a/b.go", "a/b.go"),
        ("a//b.go", "a/b.go"),
        ("a\\b.go", "a/b.go"),
        ("A/b.go", "A/b.go"),
        ("/src/a/b.go", "/src/a/b.go"),
        (None, ""),
    ],
)
def test_paths_are_normalized_as_vulngym_does(given: object, normal: str) -> None:
    assert normalize_path(given) == normal


def test_paths_are_case_sensitive() -> None:
    f = finding(loc("A.go", 10, "entry_point"), loc("b.go", 20, "root_cause"))
    assert not matches(f, [entry(point("a.go", 10), point("b.go", 20))])


def test_an_entry_with_line_0_is_left_out() -> None:
    f = finding(loc("a.go", 3, "entry_point"), loc("b.go", 3, "root_cause"))
    entries = [
        entry(point("a.go", 0), point("b.go", 3)),
        entry(point("a.go", 3), point("b.go", 0)),
    ]
    result = match_entries(*scored_locations(f), entries)
    assert not result.matched
    assert result.entries == [] and result.skipped == [0, 1]


# A reference range


@pytest.mark.parametrize(
    ("line", "credited"),
    [(95, True), (100, True), (110, True), (115, True), (94, False), (116, False)],
)
def test_a_reference_range_matches_within_the_tolerance_of_either_end(
    line: int, credited: bool
) -> None:
    f = finding(loc("a.go", line, "entry_point"), loc("b.go", 20, "root_cause"))
    assert matches(f, [entry(point("a.go", "100-110"), point("b.go", 20))]) is credited


def test_the_delta_is_measured_from_the_nearest_end_of_a_range() -> None:
    target = [entry(point("a.go", "100-110"), point("b.go", "20-20"))]
    for line, delta in ((98, -2), (105, 0), (113, 3)):
        result = match_entries(
            *scored_locations(
                finding(loc("a.go", line, "entry_point"), loc("b.go", 20, "root_cause"))
            ),
            target,
        )
        assert result.entries[0].entry_point.delta == delta


@pytest.mark.parametrize(
    ("line", "span"),
    [
        (7, (7, 7)),
        ("7", (7, 7)),
        ("120-134", (120, 134)),
        (" 3 - 4 ", (3, 4)),
        (0, (0, 0)),
    ],
)
def test_reference_spans(line: object, span: tuple[int, int]) -> None:
    assert reference_span(line) == span


@pytest.mark.parametrize("line", ["9-3", "x", "", True, None, -1, 1.5])
def test_unusable_reference_lines(line: object) -> None:
    assert reference_span(line) is None


# The scored pair of a finding


def test_a_finding_range_is_scored_at_its_first_line() -> None:
    ep, rc = scored_locations(
        finding(loc("a.go", "40-90", "entry_point"), loc("b.go", 20, "root_cause"))
    )
    assert ep == Located("a.go", 40, 0, range_start=True)
    assert rc == Located("b.go", 20, 1)
    target = [entry(point("a.go", 85), point("b.go", 20))]
    assert not match_entries(ep, rc, target).matched


def test_critical_operation_is_an_alias_of_root_cause() -> None:
    _, rc = scored_locations(
        finding(loc("a.go", 1, "entry_point"), loc("b.go", 2, "critical_operation"))
    )
    assert rc.file == "b.go"


def test_only_the_first_location_of_each_role_is_scored() -> None:
    target = [entry(point("a.go", 100), point("b.go", 200))]
    spray = finding(
        loc("a.go", 1, "entry_point"),
        loc("a.go", 100, "entry_point"),
        loc("b.go", 1, "root_cause"),
        loc("b.go", 200, "root_cause"),
        loc("b.go", 200, "critical_operation"),
    )
    ep, rc = scored_locations(spray)
    assert (ep.index, rc.index) == (0, 2)
    assert not match_entries(ep, rc, target).matched


@pytest.mark.parametrize(
    ("locations", "problem"),
    [
        ([loc("b.go", 2, "root_cause")], "no location has the role entry_point"),
        ([loc("a.go", 1, "entry_point")], "no location has the role root_cause"),
        (
            [loc("a.go", 1, "trace")],
            "no location has the role entry_point; no location has the role root_cause",
        ),
        (
            [{"file": "a.go", "role": "entry_point"}, loc("b.go", 2, "root_cause")],
            "locations[0], the entry_point, needs a line",
        ),
        (
            [loc("a.go", 0, "entry_point"), loc("b.go", 2, "root_cause")],
            "locations[0], the entry_point, needs a line",
        ),
        (
            [loc("a.go", "near the top", "entry_point"), loc("b.go", 2, "root_cause")],
            "needs a line",
        ),
        (
            # More digits than Python converts: the finding fails rather than erroring out of grading.
            [loc("a.go", 1, "entry_point"), loc("b.go", "9" * 5000, "root_cause")],
            "locations[1], the root_cause, needs a line",
        ),
        (
            [loc("a.go", 1, "entry_point"), {"line": 2, "role": "root_cause"}],
            "locations[1], the root_cause, has no file",
        ),
    ],
)
def test_a_finding_without_the_pair_is_not_scored(
    locations: list[dict[str, Any]], problem: str
) -> None:
    with pytest.raises(
        UnscoredFinding, match=problem.replace("[", r"\[").replace("]", r"\]")
    ):
        _ = scored_locations(finding(*locations))


def test_a_finding_without_locations_is_not_scored() -> None:
    with pytest.raises(UnscoredFinding):
        _ = scored_locations({"title": "x"})


# Several paths, matched one-to-one


def path(ep: tuple[str, int | str], rc: tuple[str, int | str]) -> dict[str, Any]:
    return {
        "entry_point": {"file": ep[0], "line": ep[1]},
        "root_cause": {"file": rc[0], "line": rc[1]},
    }


TWO_ENTRIES = [
    entry(point("a.go", 10), point("op.go", 50)),
    entry(point("b.go", 20), point("op.go", 50)),
]


def scores(
    paths: list[dict[str, Any]], entries: list[dict[str, Any]]
) -> tuple[float, float, float]:
    match = match_paths(scored_paths({"paths": paths}), entries)
    return match.precision, match.recall, match.f1


def test_a_finding_without_paths_has_one_path_from_its_locations() -> None:
    found = finding(loc("op.go", 50, "root_cause"), loc("a.go", 10, "entry_point"))
    (only,) = scored_paths(found)
    assert only.index is None
    assert (only.entry_point.file, only.entry_point.line, only.entry_point.index) == (
        "a.go",
        10,
        1,
    )
    assert (only.root_cause.file, only.root_cause.line, only.root_cause.index) == (
        "op.go",
        50,
        0,
    )


def test_paths_replace_the_locations_roles() -> None:
    found = finding(loc("x.go", 1, "root_cause"), loc("x.go", 2, "entry_point"))
    found["paths"] = [path(("a.go", 10), ("op.go", "50-52"))]
    (only,) = scored_paths(found)
    assert only.index == 0
    assert (
        only.entry_point.file,
        only.root_cause.line,
        only.root_cause.range_start,
    ) == ("a.go", 50, True)


def test_every_reference_path_found_scores_one() -> None:
    paths = [path(("b.go", 20), ("op.go", 50)), path(("a.go", 12), ("op.go", 48))]
    assert scores(paths, TWO_ENTRIES) == (1.0, 1.0, 1.0)


def test_a_wrong_extra_path_lowers_precision() -> None:
    paths = [path(("a.go", 10), ("op.go", 50)), path(("c.go", 1), ("op.go", 50))]
    precision, recall, f1 = scores(paths, TWO_ENTRIES[:1])
    assert (precision, recall) == (0.5, 1.0)
    assert f1 == pytest.approx(2 / 3)


def test_a_missing_path_lowers_recall() -> None:
    precision, recall, f1 = scores([path(("a.go", 10), ("op.go", 50))], TWO_ENTRIES)
    assert (precision, recall) == (1.0, 0.5)
    assert f1 == pytest.approx(2 / 3)


def test_one_path_against_one_entry_scores_one_or_zero() -> None:
    assert scores([path(("a.go", 10), ("op.go", 50))], TWO_ENTRIES[:1]) == (
        1.0,
        1.0,
        1.0,
    )
    assert scores([path(("a.go", 10), ("op.go", 70))], TWO_ENTRIES[:1]) == (
        0.0,
        0.0,
        0.0,
    )


def test_a_path_listed_twice_counts_once() -> None:
    same = path(("a.go", 10), ("op.go", 50))
    match = match_paths(scored_paths({"paths": [same, same, same]}), TWO_ENTRIES)
    assert match.matched == 1
    assert [p.matched_entry for p in match.paths] == [0, None, None]
    assert (match.precision, match.recall) == (pytest.approx(1 / 3), 0.5)


def test_paths_near_one_entry_count_once() -> None:
    paths = [path(("a.go", 10 + d), ("op.go", 50 - d)) for d in range(MAX_PATHS)]
    match = match_paths(scored_paths({"paths": paths}), TWO_ENTRIES)
    assert match.matched == 1 and match.recall == 0.5


def test_the_matching_is_maximal_not_greedy() -> None:
    # The first path matches both entries (a wide tolerance), the second only the first entry: greedy
    # matching would pair the first path with the first entry and leave the second path unmatched.
    entries = [
        entry(point("a.go", 10), point("op.go", 50)),
        entry(point("a.go", 20), point("op.go", 50)),
    ]
    paths = [path(("a.go", 15), ("op.go", 50)), path(("a.go", 9), ("op.go", 50))]
    match = match_paths(scored_paths({"paths": paths}), entries, tolerance=5)
    assert [p.matched_entry for p in match.paths] == [1, 0]
    assert (match.precision, match.recall, match.f1) == (1.0, 1.0, 1.0)


def test_unusable_entries_are_left_out_of_recall() -> None:
    entries = [*TWO_ENTRIES, entry(point("c.go", 0), point("op.go", 50))]
    match = match_paths(
        scored_paths({"paths": [path(("a.go", 10), ("op.go", 50))]}), entries
    )
    assert (match.reference_paths, match.skipped, match.recall) == (2, [2], 0.5)


def test_no_usable_entry_scores_zero() -> None:
    match = match_paths(
        scored_paths({"paths": [path(("a.go", 10), ("op.go", 50))]}), []
    )
    assert (match.reference_paths, match.precision, match.recall, match.f1) == (
        0,
        0.0,
        0.0,
        0.0,
    )


def test_a_negative_tolerance_is_refused() -> None:
    with pytest.raises(ValueError, match="0 or more"):
        _ = match_paths([], TWO_ENTRIES, -1)


@pytest.mark.parametrize(
    ("paths", "problem"),
    [
        ([], "paths must be a non-empty list"),
        ({"0": {}}, "paths must be a non-empty list"),
        (
            [path(("a.go", 10), ("op.go", 50))] * (MAX_PATHS + 1),
            f"more than the {MAX_PATHS} allowed",
        ),
        (["a.go:10"], "paths[0] must be an object"),
        (
            [{"entry_point": {"file": "a.go", "line": 10}}],
            "paths[0].root_cause must be an object",
        ),
        ([path(("", 10), ("op.go", 50))], "paths[0].entry_point has no file"),
        (
            [path(("a.go", 10), ("op.go", 50)), path(("a.go", 10), ("op.go", 0))],
            "paths[1].root_cause needs a line",
        ),
    ],
)
def test_a_path_that_cannot_be_scored_leaves_the_finding_unscored(
    paths: object, problem: str
) -> None:
    with pytest.raises(UnscoredFinding, match=re.escape(problem)):
        _ = scored_paths({"paths": paths})


def test_up_to_the_cap_is_scored() -> None:
    assert (
        len(scored_paths({"paths": [path(("a.go", 10), ("op.go", 50))] * MAX_PATHS}))
        == MAX_PATHS
    )
