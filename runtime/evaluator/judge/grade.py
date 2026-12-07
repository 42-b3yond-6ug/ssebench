"""Grading a ``detect`` run with the judge: the finding, the judge and the verdict.

The evaluator runs this as root after the agent phase, in a run whose grader is ``judge``. It reads
the finding as :mod:`detect` does and, for a valid finding, runs the judge with the judge's own key.
The key reaches only this process: before anything else starts, the entrypoint moves
``judge-settings.json`` from the results directory to ``/run/ssebench/judge.json`` (0600,
root-only) and names that file in ``SSE_JUDGE_FILE``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

from sse import verdict
from sse.daemon import Daemon

from detect import DetectGrade, read_valid_finding, write_result_file
from judge.judge import Case, Client, JudgeConfig, judge_finding
from judge.rubric import Rubric, load_rubric
from judge.tree import DaemonTree

JUDGE_RESULT = "judge.json"


def load_judge_settings(path: Path | None = None) -> JudgeConfig | None:
    """The judge's settings, as the CLI passed them; None when the run has none.

    The entrypoint names the file in ``SSE_JUDGE_FILE``, and sets it only in a run with a judge.
    """
    if path is None:
        named = os.environ.get("SSE_JUDGE_FILE")
        if not named:
            return None
        path = Path(named)
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    return JudgeConfig(
        model=str(data["model"]),
        api_key=str(data["key"]),
        base_url=str(data["base_url"]),
        budget=float(data.get("budget", 0.5)),
        input_cost_per_token=_price(data.get("input_cost_per_token")),
        output_cost_per_token=_price(data.get("output_cost_per_token")),
    )


def _price(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def grade_detect(
    *,
    archive: Path,
    results: Path,
    settings: JudgeConfig | None,
    admin: Callable[[], Daemon],
    client: Client | None = None,
    rubric: Rubric | None = None,
) -> DetectGrade:
    """Grade the finding in ``archive``; write ``finding.json``, ``judge.json`` and ``judge.jsonl`` to ``results``."""
    finding = read_valid_finding(archive, results, "judge")
    if isinstance(finding, DetectGrade):
        return finding
    if settings is None:
        return DetectGrade(
            status="error", grader="judge", finding_valid=True, error_msg="Judge failed: the run has no judge model"
        )

    rubric = rubric or load_rubric()
    daemon = admin()
    project = daemon.project()
    reference = daemon.get("/admin/reference/finding")
    case = Case(
        project=str(project["project"]),
        language=str(project["language"]),
        source_dir=str(project["source"]),
        reference=reference["finding"],
        patch=str(daemon.get("/reference/patch").get("diff") or ""),
        hints=reference.get("hints"),
    )
    tree = DaemonTree(case.source_dir, daemon)
    judgment = judge_finding(finding, case, tree, settings, log_dir=results, client=client, rubric=rubric)
    write_result_file(results / JUDGE_RESULT, json.dumps(judgment, indent=2, ensure_ascii=False) + "\n")
    usage = judgment.get("usage") or {}
    info = {"model": settings.model, "calls": int(usage.get("calls") or 0), "rubric": rubric.sha256}
    cost = float(usage.get("cost_usd") or 0)
    if judgment["status"] != "ok":
        return DetectGrade(
            status="error",
            grader="judge",
            finding_valid=True,
            judge=info,
            error_msg=f"Judge failed: {judgment.get('error') or 'no judgment'}",
            judge_cost_usd=cost,
        )
    levels: dict[str, int] = judgment["levels"]
    status = verdict.detect(
        finding_valid=True,
        score=judgment["score"],
        levels=levels,
        pass_score=rubric.min_score,
        required_levels=rubric.require,
    )
    return DetectGrade(
        status=status,
        grader="judge",
        finding_valid=True,
        score=judgment["score"],
        band=judgment["band"],
        levels=levels,
        judge=info,
        error_msg=None if status == "passed" else "Below the pass rule: " + ", ".join(judgment["unmet"]),
        error_log=judgment.get("summary") or None,
        judge_cost_usd=cost,
    )
