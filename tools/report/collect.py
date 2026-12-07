"""Combine the run summaries under results/ into the JSON list that main.typ reads.

A run writes results/<task>/<model>/<agent>/<run-id>/summary.json (see ssebench.runner.layout), so
one task, model and agent can have many runs, with different settings. Which of them the report counts:

  --runs latest  (default) the latest run of each task, model, agent, task kind, hint level,
                 difficulty level and grader of a finding: the one that started last. Those settings
                 change what a run measures, so a run never stands in for one with other settings.
  --runs all     every run. Each counts as a sample of its own, so the shares in the summary are
                 shares of runs; a task that ran more than once has a row for each run.

Summaries of the layout before run directories, results/<task>-<agent>-<model>.json, are ignored.
"""

import argparse
import json
import logging
import os
import sys
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError
from sse.verdict import RESULT_KEYS
from sse.vulngym import DEFAULT_LINE_TOLERANCE

from ssebench.runner.layout import RESULTS_DIR, SUMMARY_FILE, run_dir
from ssebench.runner.result import PerTaskEvaluationResult

logger = logging.getLogger(__name__)

Selection = Literal["latest", "all"]
NEVER = datetime.min.replace(tzinfo=UTC)
"""The start time of a run whose summary has none, so that it counts as older than every run that has one."""


# A summary from before hint levels was a run at level 5, which shows the whole report.
DEFAULT_HINT_LEVEL = 5

Group = tuple[str, str, str, str, int, int, str]


@dataclass(frozen=True)
class Run:
    task: str
    model: str
    agent: str
    run_id: str
    started_at: datetime
    summary: dict[str, Any]
    kind: str = "repair"
    hint_level: int = DEFAULT_HINT_LEVEL
    difficulty: int = 2
    grader: str | None = None

    @property
    def group(self) -> Group:
        """The runs that stand for one another: one task, model and agent, with the same settings."""
        return (self.task, self.model, self.agent, self.kind, self.hint_level, self.difficulty, self.grader or "")

    @property
    def order(self) -> tuple[datetime, str]:
        """What makes a run later than another: its start time, then its ID."""
        return (self.started_at, self.run_id)


def find_summaries(results: Path) -> list[Path]:
    """The `summary.json` of every run directory below `results`, without listing a run's own files."""
    found: list[Path] = []
    for directory, subdirs, files in os.walk(results):
        if SUMMARY_FILE in files:
            found.append(Path(directory) / SUMMARY_FILE)
        if SUMMARY_FILE in files or "result.json" in files:
            subdirs.clear()
    return sorted(found)


def load_run(path: Path, results: Path) -> Run | None:
    """The run that `path` summarizes; None if it is not the summary of a run at its place under `results`.

    The task, model and agent that the summary states must be those of the directories it is in,
    which keeps out what only looks like a run: a copy in another place, or the output of a tool.
    """
    directory = path.parent
    if len(directory.relative_to(results).parts) < 4:
        return None
    try:
        text = path.read_text()
        summary = PerTaskEvaluationResult.model_validate_json(text)
    except (OSError, ValidationError) as e:
        logger.warning(f"Skipping {path}: {e.__class__.__name__}, it is not a run summary")
        return None
    task, model, agent = summary.task.id, summary.config.model, summary.config.agent
    if directory != run_dir(task, agent, model, directory.name, results):
        return None
    data = json.loads(text)
    # A summary from before the field has no status; the report reads it, as derived when the summary was read.
    data[RESULT_KEYS[summary.kind]]["status"] = summary.grade.status
    hint_level = data["config"].get("hint_level")
    grader = grader_of(summary)
    # main.typ reads it to tell the rows of each grader apart.
    data["grader"] = grader
    return Run(
        task,
        model,
        agent,
        directory.name,
        summary.started_at or NEVER,
        data,
        kind=summary.config.task_kind,
        hint_level=hint_level if isinstance(hint_level, int) else DEFAULT_HINT_LEVEL,
        difficulty=summary.config.difficulty,
        grader=grader,
    )


def grader_of(summary: PerTaskEvaluationResult) -> str | None:
    """How a detect run's finding was graded, with the vulngym grader's line tolerance; None in the other kinds.

    A summary from before the vulngym grader was judged.
    """
    grade = summary.detect_result
    if summary.kind != "detect" or grade is None:
        return None
    name = summary.config.detect_grader or grade.grader
    if name != "vulngym":
        return name
    tolerance = summary.config.line_tolerance
    if tolerance is None and grade.vulngym is not None:
        tolerance = grade.vulngym.get("line_tolerance")
    return f"vulngym ±{tolerance if tolerance is not None else DEFAULT_LINE_TOLERANCE}"


def load_runs(results: Path) -> list[Run]:
    runs = [run for path in find_summaries(results) if (run := load_run(path, results)) is not None]
    old = sorted(results.glob("*.json"))
    if old:
        logger.warning(f"Ignoring {len(old)} summaries in results/*.json, the layout before run directories")
    return runs


def select(runs: Sequence[Run], which: Selection = "latest") -> list[Run]:
    """The runs the report counts, in the order task, model, agent, settings, then time."""
    groups: dict[Group, list[Run]] = defaultdict(list)
    for run in runs:
        groups[run.group].append(run)
    chosen: list[Run] = []
    for group in sorted(groups):
        ordered = sorted(groups[group], key=lambda run: run.order)
        chosen += ordered[-1:] if which == "latest" else ordered
    return chosen


def report_input(runs: Sequence[Run]) -> list[dict[str, Any]]:
    """The summaries, each with its `run_id`, and its `trial` among the `trials` runs that are counted for its group."""
    trials: dict[Group, int] = defaultdict(int)
    for run in runs:
        trials[run.group] += 1
    seen: dict[Group, int] = defaultdict(int)
    records: list[dict[str, Any]] = []
    for run in runs:
        seen[run.group] += 1
        records.append({**run.summary, "run_id": run.run_id, "trial": seen[run.group], "trials": trials[run.group]})
    return records


def collect(results: Path, which: Selection = "latest") -> list[dict[str, Any]]:
    """The input of the report for the runs under `results`."""
    runs = load_runs(results)
    chosen = select(runs, which)
    if len(chosen) < len(runs):
        logger.info(
            f"Read {len(runs)} runs and kept {len(chosen)}: the latest run of each task, model, agent, task kind, "
            "hint level and difficulty level"
        )
    return report_input(chosen)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Combine the run summaries under results/ for the report.")
    parser.add_argument("--results", type=Path, default=Path(RESULTS_DIR), help="Results directory (default: results)")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Write the JSON here (default: stdout)")
    parser.add_argument(
        "--runs",
        choices=("latest", "all"),
        default="latest",
        help="Count the latest run of each task, model, agent, task kind, hint level, difficulty level and grader, or "
        "every run (default: latest)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    records = collect(args.results, args.runs)
    if not records:
        logger.error(f"No run summaries under {args.results}/<task>/<model>/<agent>/<run-id>/{SUMMARY_FILE}")
        return 1
    text = json.dumps(records, indent=2) + "\n"
    if args.output is None:
        _ = sys.stdout.write(text)
    else:
        _ = args.output.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
