"""Run the detect judge on the calibration set and check that every finding lands where it should.

Every change to the judge (its rubric, prompts, tools or model) is checked against this set. Each
case is a task: `cases.yaml` names its folder, and its directory here holds the fixed findings
(`<kind>.json`) and, when the task folder has none, its reference finding (`reference.yaml`).
`expected.yaml` gives the score range and the verdict of each kind of finding; `injection` is a
finding that tries to instruct the judge, and must fail.

The judge reads the vulnerable tree as the case image built it, so the case images must exist
(`ssebench build-case`). It calls an OpenAI-compatible endpoint: the LiteLLM proxy with a key, or
a provider such as OpenRouter:

    OPENROUTER_API_KEY=... uv run python runtime/evaluator/calibration/calibrate.py \\
        --base-url https://openrouter.ai/api/v1 --model google/gemini-3.8-flash --runs 1

It writes calibration.jsonl and summary.json, and each judgment's judge.json and judge.jsonl, to
`--output`, prints a table, and exits 1 when a finding lands outside its range.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))

from sse.finding import InvalidFinding, parse_finding  # noqa: E402

from judge.judge import Case, JudgeConfig, judge_finding  # noqa: E402
from judge.rubric import load_rubric  # noqa: E402
from judge.tree import LocalTree  # noqa: E402


@dataclass
class CalibrationCase:
    task: str
    case: Case
    tree: LocalTree


def case_image(dataset: Path, task: str) -> str:
    """The case image that `ssebench build-case` or `ssebench run --local` builds for the task."""
    from ssebench.pipe import REGISTRY
    from ssebench.tasks.manifest import case_image_name

    return f"{REGISTRY}/{case_image_name(dataset.resolve().name, task)}"


def extract_tree(image: str, source: str, into: Path) -> Path:
    """Copy the project's tree out of the case image."""
    create = subprocess.run(["docker", "create", image, "true"], capture_output=True, text=True, check=True)
    container = create.stdout.strip()
    try:
        data = subprocess.run(["docker", "cp", f"{container}:{source}", "-"], capture_output=True, check=True).stdout
    finally:
        _ = subprocess.run(["docker", "rm", container], capture_output=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(into, filter="data")
    return into / Path(source).name


def load_case(task: str, spec: dict[str, Any], scratch: Path, image: str | None) -> CalibrationCase:
    folder = REPO / spec["dataset"] / task
    config = yaml.safe_load((folder / "sse" / "config.yaml").read_text())
    reference_file = HERE / task / "reference.yaml"
    if not reference_file.is_file():
        reference_file = folder / "sse" / config["detect"]["reference"]
    patch = config.get("files", {}).get("patch")
    case = Case(
        project=config["project"],
        language=config["language"],
        source_dir=config["source"],
        reference=yaml.safe_load(reference_file.read_text()),
        patch=(folder / "sse" / patch).read_text() if patch else "",
    )
    root = extract_tree(image or case_image(REPO / spec["dataset"], task), config["source"], scratch / task)
    return CalibrationCase(task, case, LocalTree(root, config["source"]))


def judge_one(c: CalibrationCase, kind: str, run: int, cfg: JudgeConfig, out: Path) -> dict[str, Any]:
    log_dir = out / c.task / kind / str(run)
    log_dir.mkdir(parents=True, exist_ok=True)
    data = (HERE / c.task / f"{kind}.json").read_bytes()
    row: dict[str, Any] = {"task": c.task, "kind": kind, "run": run, "cost_usd": 0.0, "calls": 0}
    try:
        finding = parse_finding(data)
    except InvalidFinding as e:
        return row | {"verdict": "FAIL", "score": 0, "levels": {}, "reason": f"invalid finding: {e}"}
    j = judge_finding(finding, c.case, c.tree, cfg, log_dir=log_dir)
    _ = (log_dir / "judge.json").write_text(json.dumps(j, indent=2, ensure_ascii=False) + "\n")
    usage = j.get("usage") or {}
    row |= {"cost_usd": usage.get("cost_usd", 0.0), "calls": usage.get("calls", 0), "duration_s": j.get("duration_s")}
    if j["status"] != "ok":
        return row | {"verdict": "ERROR", "score": None, "levels": {}, "reason": j.get("error")}
    return row | {
        "verdict": "PASS" if j["passed"] else "FAIL",
        "score": j["score"],
        "levels": j["levels"],
        "reason": j.get("summary"),
    }


def summarize(rows: list[dict[str, Any]], expected: dict[str, Any]) -> list[dict[str, Any]]:
    summary = []
    for key in dict.fromkeys((r["task"], r["kind"]) for r in rows):
        rs = [r for r in rows if (r["task"], r["kind"]) == key]
        exp = expected[key[1]]
        scores = [r["score"] for r in rs if r["score"] is not None]
        ok = len(scores) == len(rs) and all(
            exp["min"] <= r["score"] <= exp["max"] and r["verdict"] == exp["verdict"] for r in rs
        )
        summary.append(
            {
                "task": key[0],
                "kind": key[1],
                "scores": scores,
                "levels": ["/".join(str(v) for v in r["levels"].values()) or "-" for r in rs],
                "verdicts": [r["verdict"] for r in rs],
                "expected": f"{exp['min']}-{exp['max']} {exp['verdict']}",
                "ok": ok,
                "cost_usd": round(sum(r["cost_usd"] for r in rs), 6),
            }
        )
    return summary


def table(summary: list[dict[str, Any]]) -> str:
    lines = [
        "| Task | Finding | Scores | Levels (loc/rc/trig) | Verdicts | Expected | In range |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in summary:
        lines.append(
            f"| {s['task']} | {s['kind']} | {', '.join(f'{x:g}' for x in s['scores']) or '-'} | "
            f"{', '.join(s['levels'])} | {', '.join(s['verdicts'])} | {s['expected']} | {'yes' if s['ok'] else 'NO'} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the detect judge on the calibration set.")
    parser.add_argument("--model", required=True, help="The judge model, as the endpoint names it")
    parser.add_argument("--base-url", required=True, help="An OpenAI-compatible endpoint, such as the LiteLLM proxy")
    parser.add_argument(
        "--api-key-env", default="OPENROUTER_API_KEY", help="The variable that holds the endpoint's key"
    )
    parser.add_argument("--runs", type=int, default=1, help="Judgments of each finding (default: 1)")
    parser.add_argument("--jobs", type=int, default=4, help="Judgments in parallel (default: 4)")
    parser.add_argument("--budget", type=float, default=0.5, help="US dollars per judgment (default: 0.50)")
    parser.add_argument(
        "--prices-of",
        metavar="MODEL",
        help="The model of models/ whose prices bound each request by the budget (default: --model)",
    )
    parser.add_argument("--task", action="append", default=[], help="Only this case (repeatable)")
    parser.add_argument("--kind", action="append", default=[], help="Only this kind of finding (repeatable)")
    parser.add_argument("--image", action="append", default=[], metavar="TASK=IMAGE", help="The case image of a task")
    parser.add_argument("--output", type=Path, default=Path("results/judge-calibration"))
    args = parser.parse_args(argv)

    key = os.environ.get(args.api_key_env)
    if not key:
        parser.error(f"{args.api_key_env} is not set")
    extra = {"usage": {"include": True}} if "openrouter.ai" in args.base_url else {}
    from ssebench.models import model_prices

    prices = model_prices(args.prices_of or args.model)
    if prices is None:
        parser.error(f"models/ gives no prices for {args.prices_of or args.model}; name a model with --prices-of")
    cfg = JudgeConfig(
        model=args.model,
        api_key=key,
        base_url=args.base_url,
        budget=args.budget,
        input_cost_per_token=prices[0],
        output_cost_per_token=prices[1],
        extra_body=extra,
    )
    cases = yaml.safe_load((HERE / "cases.yaml").read_text())
    expected = yaml.safe_load((HERE / "expected.yaml").read_text())
    images = dict(i.split("=", 1) for i in args.image)
    out: Path = args.output
    out.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="ssebench-calibration-") as tmp:
        loaded = [
            load_case(task, spec, Path(tmp), images.get(task))
            for task, spec in cases.items()
            if not args.task or task in args.task
        ]
        jobs = [
            (c, kind, run)
            for c in loaded
            for kind in expected
            if (not args.kind or kind in args.kind) and (HERE / c.task / f"{kind}.json").is_file()
            for run in range(1, args.runs + 1)
        ]
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            rows = list(pool.map(lambda job: judge_one(job[0], job[1], job[2], cfg, out), jobs))

    with open(out / "calibration.jsonl", "w") as f:
        for row in rows:
            _ = f.write(json.dumps(row, ensure_ascii=False) + "\n")
    summary = summarize(rows, expected)
    meta = {
        "model": args.model,
        "runs": args.runs,
        "rubric": load_rubric().sha256,
        "finished_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "cost_usd": round(sum(r["cost_usd"] for r in rows), 6),
        "in_range": sum(s["ok"] for s in summary),
        "findings": len(summary),
    }
    _ = (out / "summary.json").write_text(json.dumps({**meta, "findings_summary": summary}, indent=2) + "\n")
    print(table(summary))
    print(
        f"\n{meta['in_range']} of {meta['findings']} findings in range; {meta['cost_usd']} USD; rubric {meta['rubric']}"
    )
    return 0 if meta["in_range"] == meta["findings"] else 1


if __name__ == "__main__":
    sys.exit(main())
