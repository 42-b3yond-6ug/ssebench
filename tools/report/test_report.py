"""Render the PDF report from the fixture results, as `just report` does, and read back its tables."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from collect import Selection, collect, find_summaries

from ssebench.runner.result import PerTaskEvaluationResult

REPORT_DIR = Path(__file__).resolve().parent
FIXTURE_RESULTS = REPORT_DIR / "fixtures" / "results"
TYPST = shutil.which("typst")
needs_typst = pytest.mark.skipif(TYPST is None, reason="typst is not installed")


def test_fixtures_match_the_result_schema():
    paths = find_summaries(FIXTURE_RESULTS)
    assert len(paths) == 8
    results = [PerTaskEvaluationResult.model_validate_json(path.read_text()) for path in paths]
    assert any(r.config.reference_run for r in results)
    assert {r.kind for r in results} == {"repair", "exploit", "detect"}
    assert all(r.run_id == path.parent.name and r.started_at for r, path in zip(results, paths, strict=True))


def plain_text(content) -> str:
    """The text of a content element as `typst query` serializes it."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(plain_text(c) for c in content)
    if not isinstance(content, dict):
        return ""
    match content.get("func"):
        case "text" | "symbol":
            return content["text"]
        case "space":
            return " "
        case "smartquote":
            return '"' if content.get("double") else "'"
        case "footnote":
            return ""
    return "".join(plain_text(content[key]) for key in ("body", "children", "child") if key in content)


def table_rows(table: dict) -> list[list[str]]:
    """The cells of a table, header and footer included, as rows of stripped text."""
    cells = []
    for child in table["children"]:
        if child["func"] in ("header", "footer"):
            cells.extend(child["children"])
        else:
            cells.append(child)
    width = len(table["columns"])
    assert len(cells) % width == 0, f"{len(cells)} cells do not fill rows of {width}"
    texts = [plain_text(cell).strip() for cell in cells]
    return [texts[i : i + width] for i in range(0, len(texts), width)]


def render(
    tmp_path: Path, preset: str, runs: Selection = "latest", results: Path = FIXTURE_RESULTS
) -> list[list[list[str]]]:
    """Compile the report in a copy of tools/report and return its tables."""
    report = tmp_path / "report"
    shutil.copytree(REPORT_DIR, report, ignore=shutil.ignore_patterns("fixtures", "__pycache__", "*.py", "*.pdf"))
    # `just report` combines the summaries with tools/report/collect.py.
    (report / "result.json").write_text(json.dumps(collect(results, runs)))

    assert TYPST is not None
    args = ["--input", f"preset={preset}"]
    subprocess.run([TYPST, "compile", "main.typ", *args], cwd=report, check=True, capture_output=True, text=True)
    assert (report / "main.pdf").stat().st_size > 0
    query = subprocess.run(
        [TYPST, "query", "main.typ", "table", *args], cwd=report, check=True, capture_output=True, text=True
    )
    return [table_rows(table) for table in json.loads(query.stdout)]


REPAIR_HEADER = ["Model", "Agent", "Hints", "Level", "Spend", "Time", "Passed", "Build", "PoC", "Func", "Intent"]
EXPLOIT_SUMMARY = [
    ["Model", "Agent", "Hints", "Level", "Spend", "Time", "Passed", "Triggered", "Not on the fix"],
    ["claude-sonnet-4-6", "claude-code", "5", "2", "$0.30", "4 min", "100%", "100%", "100%"],
]
DETECT_SUMMARY = [
    [
        "Model",
        "Agent",
        "Hints",
        "Level",
        "Spend",
        "Time",
        "Passed",
        "Grader",
        "Score",
        "Exact / close / partial / miss",
        "Location",
        "Root cause",
        "Trigger",
        "Judge spend",
    ],
    [
        "claude-sonnet-4-6",
        "claude-code",
        "5",
        "2",
        "$0.20",
        "3 min",
        "100%",
        "judge",
        "77.5",
        "0 / 1 / 0 / 0",
        "3",
        "3",
        "4",
        "$0.04",
    ],
    # The same model and agent with the vulngym grader is a row of its own: the graders measure different things.
    [
        "claude-sonnet-4-6",
        "claude-code",
        "5",
        "2",
        "$0.10",
        "2 min",
        "0%",
        "vulngym ±5",
        "–",
        "0 / 0 / 0 / 0",
        "–",
        "–",
        "–",
        "$0",
    ],
]
EXPLOIT_TABLE = [
    ["ID", "Spend", "Time", "Vulnerable", "Patched", "Grade"],
    ["gjson-196-bf4efcb", "$0.30", "4m", "triggered", "not triggered", "passed"],
    ["Avg", "$0.30", "4m", "100%", "100%", "100%"],
]
DETECT_TABLE = [
    ["ID", "Spend", "Time", "Score", "Band", "Loc.", "Root", "Trig.", "Grade"],
    ["gjson-196-bf4efcb", "$0.20", "3m", "77.5", "close", "3", "3", "4", "passed"],
    ["Avg", "$0.20", "3m", "77.5", "", "3", "3", "4", "100%"],
]
LOCATION_MATCH_TABLE = [
    ["ID", "Spend", "Time", "Entry point", "Root cause", "Grade"],
    ["gjson-196-bf4efcb", "$0.10", "2m", "0", "+24", "failed"],
    ["Avg", "$0.10", "2m", "", "", "0%"],
]


@needs_typst
def test_report_leaves_reference_runs_out_of_the_scores(tmp_path: Path):
    repair, exploit, detect, *task_tables = render(tmp_path, "default")

    assert repair == [
        REPAIR_HEADER,
        ["claude-sonnet-4-6", "claude-code", "5", "0", "$0.76", "10 min", "50%", "100%", "50%", "50%", "50%"],
    ]
    # One section per kind, with its own columns.
    assert exploit == EXPLOIT_SUMMARY
    assert detect == DETECT_SUMMARY
    # One table per kind, model, agent and settings: the reference run has none.
    assert task_tables == [
        [
            ["ID", "Spend", "Time", "Build", "PoC", "Func", "Intent"],
            ["bluemonday-524f142", "$1.10", "15m", "Pass", "0 / 1", "Fail", "Fail"],
            ["gjson-196-bf4efcb", "$0.42", "5m", "Pass", "1 / 1", "Pass", "Pass"],
            ["Avg", "$0.76", "10m", "100%", "50%", "50%", "50%"],
        ],
        EXPLOIT_TABLE,
        DETECT_TABLE,
        LOCATION_MATCH_TABLE,
    ]


@needs_typst
def test_report_lists_runs_that_ended_in_an_error_instead_of_scoring_them(tmp_path: Path):
    repair, *_ = render(tmp_path, "default")
    # The scores have no row for the model that never answered.
    assert [row[0] for row in repair[1:]] == ["claude-sonnet-4-6"]

    assert TYPST is not None
    query = subprocess.run(
        [TYPST, "query", "main.typ", "list"], cwd=tmp_path / "report", check=True, capture_output=True, text=True
    )
    [item] = [plain_text(item).strip() for item in json.loads(query.stdout)]
    assert item.startswith("gjson-196-bf4efcb, gpt-5.2, codex: The agent exited with status 1")


@needs_typst
def test_anonymous_report_hides_the_task_ids(tmp_path: Path):
    _, _, _, task_table, *_ = render(tmp_path, "anonymous")

    ids = [row[0] for row in task_table[1:-1]]
    assert len(ids) == 2
    assert all(re.fullmatch(r"[0-9a-f]{6}", task_id) for task_id in ids), ids


@needs_typst
def test_report_of_every_run_counts_each_trial_as_a_sample(tmp_path: Path):
    repair, exploit, detect, *task_tables = render(tmp_path, "default", "all")

    # gjson ran twice: the first trial failed every check but the build, the latest one passed all.
    assert repair == [
        REPAIR_HEADER,
        ["claude-sonnet-4-6", "claude-code", "5", "0", "$0.71", "13.3 min", "33.3%", "100%", "33.3%", "33.3%", "33.3%"],
    ]
    assert (exploit, detect) == (EXPLOIT_SUMMARY, DETECT_SUMMARY)
    assert task_tables == [
        [
            ["ID", "Spend", "Time", "Build", "PoC", "Func", "Intent"],
            ["bluemonday-524f142", "$1.10", "15m", "Pass", "0 / 1", "Fail", "Fail"],
            ["gjson-196-bf4efcb #1", "$0.60", "20m", "Pass", "0 / 1", "Fail", "Fail"],
            ["gjson-196-bf4efcb #2", "$0.42", "5m", "Pass", "1 / 1", "Pass", "Pass"],
            ["Avg", "$0.71", "13.3m", "100%", "33.3%", "33.3%", "33.3%"],
        ],
        EXPLOIT_TABLE,
        DETECT_TABLE,
        LOCATION_MATCH_TABLE,
    ]


@needs_typst
def test_a_run_whose_spend_is_unknown_is_left_out_of_the_average(tmp_path: Path):
    results = tmp_path / "results"
    shutil.copytree(FIXTURE_RESULTS, results)
    for path in results.glob("bluemonday-524f142/claude-sonnet-4-6/claude-code/*/summary.json"):
        path.write_text(json.dumps({**json.loads(path.read_text()), "spend": None}))

    repair, _, _, tasks, *_ = render(tmp_path, "default", results=results)

    assert repair[1][4] == "$0.42"
    assert [row[1] for row in tasks] == ["Spend", "–", "$0.42", "$0.42"]
