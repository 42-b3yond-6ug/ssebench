"""Render the PDF report from the fixture results, as `just report` does, and read back its tables."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from collect import Selection, report_data

REPORT_DIR = Path(__file__).resolve().parent
FIXTURE_RESULTS = REPORT_DIR / "fixtures" / "results"
TYPST = shutil.which("typst")
needs_typst = pytest.mark.skipif(TYPST is None, reason="typst is not installed")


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
    (report / "result.json").write_text(json.dumps(report_data(results, runs)))

    assert TYPST is not None
    args = ["--input", f"preset={preset}"]
    subprocess.run([TYPST, "compile", "main.typ", *args], cwd=report, check=True, capture_output=True, text=True)
    assert (report / "main.pdf").stat().st_size > 0
    query = subprocess.run(
        [TYPST, "query", "main.typ", "table", *args], cwd=report, check=True, capture_output=True, text=True
    )
    return [table_rows(table) for table in json.loads(query.stdout)]


ERROR_HEADER = [
    "Model",
    "Agent",
    "Runs",
    "Errors",
    "Error rate",
    "Ended early",
    "Patch too large",
    "No answer",
    "Proxy restarted",
    "No credit",
    "Other",
    "Failed: not gradable",
]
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
    errors, repair, exploit, detect, *task_tables = render(tmp_path, "default")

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
    # The model that never answered has no row in the scores; its run is listed with the error.
    assert TYPST is not None
    query = subprocess.run(
        [TYPST, "query", "main.typ", "list"], cwd=tmp_path / "report", check=True, capture_output=True, text=True
    )
    [item] = [plain_text(item).strip() for item in json.loads(query.stdout)]
    assert item.startswith("gjson-196-bf4efcb, gpt-5.2, codex: The agent exited with status 1")
    assert errors == [
        ERROR_HEADER,
        ["claude-sonnet-4-6", "claude-code", "5", "0", "0%", "0", "0", "0", "0", "0", "0", "0"],
        ["gpt-5.2", "codex", "1", "1", "100%", "0", "0", "1", "0", "0", "0", "0"],
    ]


@needs_typst
def test_report_counts_the_errors_of_each_model_and_agent_by_their_reason(tmp_path: Path):
    results = tmp_path / "results"
    shutil.copytree(FIXTURE_RESULTS, results)
    [path] = results.glob("*/gpt-5.2/codex/*/summary.json")
    summary = json.loads(path.read_text())
    messages = [
        "The agent exited with status 1 and the LiteLLM proxy restarted or stopped during the run, so",
        "The agent exited with status 124 and the LiteLLM proxy restarted or stopped during the run, so",
        "The agent exited with status 1 and the provider refused its model calls because the account has no credit left",
        "No result: no grade; not graded again: its container ended while the agent was still working",
        "Exception: no space; not graded again: the saved final.patch is too large to be graded again: 9 bytes packed",
        "Timeout (60s)",
        None,
    ]
    for i, message in enumerate(messages):
        patch = {**summary["patch_result"], "error_msg": message}
        copy = path.parent.with_name(f"copy-{i}") / path.name
        copy.parent.mkdir()
        copy.write_text(json.dumps({**summary, "run_id": f"copy-{i}", "patch_result": patch}))
    # Two runs that were graded again: the patch of the first could be graded then, and that of the second could not.
    for i, control in enumerate((None, "failed")):
        regrade = {"step": "grading", "error": "Exception: no answer", "saved": "error", "control": control}
        copy = path.parent.with_name(f"again-{i}") / path.name
        copy.parent.mkdir()
        patch = {**summary["patch_result"], "status": "failed"}
        again = {**summary, "run_id": f"again-{i}", "patch_result": patch, "regrade": regrade}
        copy.write_text(json.dumps(again))

    errors, *_ = render(tmp_path, "default", "all", results)

    assert errors[0] == ERROR_HEADER
    assert errors[-1] == ["gpt-5.2", "codex", "10", "8", "80%", "1", "1", "1", "2", "1", "2", "1"]


@needs_typst
def test_anonymous_report_hides_the_task_ids(tmp_path: Path):
    _, _, _, _, task_table, *_ = render(tmp_path, "anonymous")

    ids = [row[0] for row in task_table[1:-1]]
    assert len(ids) == 2
    assert all(re.fullmatch(r"[0-9a-f]{6}", task_id) for task_id in ids), ids


@needs_typst
def test_report_of_every_run_counts_each_trial_as_a_sample(tmp_path: Path):
    errors, repair, exploit, detect, *task_tables = render(tmp_path, "default", "all")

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

    _, repair, _, _, tasks, *_ = render(tmp_path, "default", results=results)

    assert repair[1][4] == "$0.42"
    assert [row[1] for row in tasks] == ["Spend", "–", "$0.42", "$0.42"]


@needs_typst
def test_a_run_clearly_over_its_budget_is_marked(tmp_path: Path):
    results = tmp_path / "results"
    shutil.copytree(FIXTURE_RESULTS, results)
    for path in results.glob("bluemonday-524f142/claude-sonnet-4-6/claude-code/*/summary.json"):
        path.write_text(json.dumps({**json.loads(path.read_text()), "spend": 80.64, "over_budget": True}))

    _, _, _, _, tasks, *_ = render(tmp_path, "default", results=results)

    assert [row[1] for row in tasks][1:3] == ["$80.64 (over budget)", "$0.42"]


@needs_typst
def test_a_run_that_failed_only_for_missing_tests_is_listed(tmp_path: Path):
    results = tmp_path / "results"
    shutil.copytree(FIXTURE_RESULTS, results)
    path = next(results.glob("bluemonday-524f142/claude-sonnet-4-6/claude-code/*/summary.json"))
    summary = json.loads(path.read_text())
    reason = "exit status 0, but 1 of 9 expected tests were not reported: p.Test_#1"
    summary["patch_result"] |= {
        "status": "failed",
        "func_test_success": False,
        "error_msg": f"Function test failed: {reason}",
    }
    path.write_text(json.dumps(summary))

    _ = render(tmp_path, "default", results=results)

    assert TYPST is not None
    command = [TYPST, "query", "main.typ", "list", "--input", "preset=default"]
    listed = subprocess.run(command, cwd=tmp_path / "report", check=True, capture_output=True, text=True).stdout
    assert reason in listed


@needs_typst
def test_a_passed_run_with_a_flagged_patch_is_listed_and_still_counts(tmp_path: Path):
    results = tmp_path / "results"
    shutil.copytree(FIXTURE_RESULTS, results)
    reason = {"level": "review", "rule": "exit", "path": "#a.go", "line": 1, "detail": "*os.Exit(0)*"}
    scan = {"version": 1, "reasons": [reason], "left_out": 0}
    paths = list(results.glob("*/claude-sonnet-4-6/claude-code/*/summary.json"))
    for path in paths:
        path.write_text(json.dumps({**json.loads(path.read_text()), "patch_scan": scan}))

    before = render(tmp_path / "before", "default")
    after = render(tmp_path / "after", "default", results=results)

    assert after == before
    assert TYPST is not None
    listed = subprocess.run(
        [TYPST, "query", "main.typ", "list", "--input", "preset=default"],
        cwd=tmp_path / "after" / "report",
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for run in report_data(results)["runs"]:
        if run["run_id"] in {path.parent.name for path in paths} and "patch_result" in run:
            assert (run["task"]["id"] in listed) == (run["patch_result"]["status"] == "passed")
