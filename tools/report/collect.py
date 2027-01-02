"""Combine the run summaries under results/ into the JSON that main.typ reads.

A run writes results/<task>/<model>/<agent>/<run-id>/summary.json (see ssebench.runner.layout), so
one task, model and agent can have many runs, with different settings. Which of them the report counts:

  --runs latest  (default) the latest run of each task, model, agent, task kind, hint level,
                 difficulty level and grader of a finding: the one that started last. Those settings
                 change what a run measures, so a run never stands in for one with other settings.
  --runs all     every run. Each counts as a sample of its own, so the shares in the summary are
                 shares of runs; a task that ran more than once has a row for each run.

A new dataset version changes what some tasks measure, so the report counts the runs of one version:

  --dataset-version latest  (default) the highest version that a model ran on: pilot-v3 before pilot-v2.
                            Runs of the reference agent do not decide, and runs of several datasets, such as
                            pilot and example, have no newest version, so one has to be named. A run whose
                            summary names no version is from before they did, and counts when none names one.
  --dataset-version all     every run, whatever its version.
  --dataset-version NAME    that version, such as pilot-v2, or `unknown` for the runs that name none.

Summaries of the layout before run directories, results/<task>-<agent>-<model>.json, are ignored.
"""

import argparse
import json
import logging
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError
from sse.verdict import RESULT_KEYS
from sse.vulngym import DEFAULT_LINE_TOLERANCE

from ssebench.runner.layout import RESULTS_DIR, SUMMARY_FILE, find_summaries, run_dir
from ssebench.runner.result import PerTaskEvaluationResult
from ssebench.runner.scan import scan_run

logger = logging.getLogger(__name__)

Selection = Literal["latest", "all"]
NEVER = datetime.min.replace(tzinfo=UTC)
"""The start time of a run whose summary has none, so that it counts as older than every run that has one."""


# A summary from before hint levels was a run at level 5, which shows the whole report.
DEFAULT_HINT_LEVEL = 5

UNKNOWN = "unknown"
"""The dataset version of a run whose summary names none, as one from before 1.3."""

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
    dataset_version: str = UNKNOWN

    @property
    def group(self) -> Group:
        """The runs that stand for one another: one task, model and agent, with the same settings."""
        return (self.task, self.model, self.agent, self.kind, self.hint_level, self.difficulty, self.grader or "")

    @property
    def order(self) -> tuple[datetime, str]:
        """What makes a run later than another: its start time, then its ID."""
        return (self.started_at, self.run_id)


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
    # A summary from before the scan has none; its patch is scanned now.
    scan = summary.patch_scan or scan_run(directory, summary.config.task_kind, summary.task.language)
    data["patch_scan"] = scan.model_dump() if scan is not None else None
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
        dataset_version=summary.dataset_version or UNKNOWN,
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


class SeveralDatasets(Exception):
    """The runs are of several datasets, so none of their versions is the newest."""


def newest_version(runs: Sequence[Run]) -> str:
    """The highest dataset version that a model ran on; UNKNOWN when no run names one."""
    by_models = [run for run in runs if not run.summary["config"].get("reference_run")]
    versions = {run.dataset_version for run in by_models or runs} - {UNKNOWN}
    if not versions:
        return UNKNOWN
    numbers: dict[str, dict[int, str]] = defaultdict(dict)
    for version in versions:
        match = re.fullmatch(r"(.+)-v(\d+)", version)
        dataset, number = (match[1], int(match[2])) if match else (version, 0)
        numbers[dataset][number] = version
    if len(numbers) > 1:
        raise SeveralDatasets(
            f"There are runs of several datasets ({', '.join(sorted(versions))}): name a version with "
            "--dataset-version, or `all` to count every run"
        )
    [of_dataset] = numbers.values()
    return of_dataset[max(of_dataset)]


def of_version(runs: Sequence[Run], version: str) -> list[Run]:
    """The runs of a dataset version; see the module's documentation for `latest` and `all`."""
    if version == "all":
        return list(runs)
    if version == "latest":
        version = newest_version(runs)
    return [run for run in runs if run.dataset_version == version]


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


def report_data(results: Path, which: Selection = "latest", version: str = "latest") -> dict[str, Any]:
    """What main.typ reads: the `runs` it counts, their `dataset_versions`, and the number of runs of each other
    version, `left_out`."""
    runs = load_runs(results)
    counted = of_version(runs, version)
    left_out = Counter(run.dataset_version for run in runs) - Counter(run.dataset_version for run in counted)
    if left_out:
        logger.warning(
            f"Left out {left_out.total()} runs of other dataset versions "
            f"({', '.join(f'{name}: {count}' for name, count in sorted(left_out.items()))}); "
            "--dataset-version reports on another one"
        )
    chosen = select(counted, which)
    if len(chosen) < len(counted):
        logger.info(
            f"Read {len(counted)} runs and kept {len(chosen)}: the latest run of each task, model, agent, task kind, "
            "hint level and difficulty level"
        )
    return {
        "dataset_versions": sorted({run.dataset_version for run in chosen}),
        "left_out": dict(sorted(left_out.items())),
        "runs": report_input(chosen),
    }


def collect(results: Path, which: Selection = "latest", version: str = "latest") -> list[dict[str, Any]]:
    """The runs that the report counts, as it reads them."""
    return report_data(results, which, version)["runs"]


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
    parser.add_argument(
        "--dataset-version",
        default="latest",
        metavar="VERSION",
        help="Count the runs of this dataset version, such as pilot-v2: `latest` is the highest that a model ran "
        "on, `unknown` stands for the runs that name none, `all` counts every run (default: latest)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        data = report_data(args.results, args.runs, args.dataset_version)
    except SeveralDatasets as e:
        logger.error(e)
        return 1
    if data["left_out"] and not data["runs"]:
        logger.error(f"No run of dataset version {args.dataset_version}")
        return 1
    if not data["runs"]:
        logger.error(f"No run summaries under {args.results}/<task>/<model>/<agent>/<run-id>/{SUMMARY_FILE}")
        return 1
    text = json.dumps(data, indent=2) + "\n"
    if args.output is None:
        _ = sys.stdout.write(text)
    else:
        _ = args.output.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
