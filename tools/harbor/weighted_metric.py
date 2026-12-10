# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""An example Harbor metric for SSEBench exports: a weighted score from the rewards' named signals.

Harbor runs it once per job with ``uv run weighted_metric.py -i rewards.jsonl -o metric.json``, when the
job's config lists it as a ``uv-script`` metric (see docs/guides/harbor.md). ``rewards.jsonl`` holds one
line per trial: its ``reward.json``, or ``null`` for a trial that was not graded.

Harbor's built-in mean counts a signal that a trial lacks as 0, which would mix kinds: a detect trial
has no ``repair.build``, and a repair task without tests has no ``repair.intent_tests``. This script
skips a missing signal instead. It writes:

- ``reward``: the mean headline reward, an ungraded trial counted as 0, as Harbor counts it;
- ``weighted``: the mean of each trial's weighted score, the weighted mean of the signals in
  :data:`WEIGHTS` that the trial has, or its ``reward`` when it has none; an ungraded trial counts as 0;
- one mean per signal, over the trials that have it;
- ``trials`` and ``ungraded``, the counts.

Change :data:`WEIGHTS` to weight the signals as an experiment needs.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

WEIGHTS: dict[str, float] = {
    "repair.build": 0.2,
    "repair.attack_blocked": 0.5,
    "repair.intent_tests": 0.3,
}
"""The weight of each signal in a trial's weighted score; a signal not listed is only averaged.

A trial with none of them, an exploit or a detect trial, scores its ``reward``: the exploit's pass or fail, the
detect finding's F1 or the judge's verdict."""


def trial_score(rewards: dict[str, float], weights: dict[str, float] = WEIGHTS) -> float:
    """The weighted mean of the trial's signals that have a weight, skipping those it lacks."""
    present = {key: w for key, w in weights.items() if key in rewards and w}
    total = sum(present.values())
    if not total:
        return float(rewards.get("reward", 0.0))
    return sum(w * rewards[key] for key, w in present.items()) / total


def compute(trials: Sequence[dict[str, float] | None], weights: dict[str, float] = WEIGHTS) -> dict[str, float | int]:
    """The job's metrics from every trial's rewards, ``None`` for an ungraded trial."""
    graded = [t for t in trials if t is not None]
    n = len(trials)
    metrics: dict[str, float | int] = {
        "reward": sum(t.get("reward", 0.0) for t in graded) / n if n else 0.0,
        "weighted": sum(trial_score(t, weights) for t in graded) / n if n else 0.0,
    }
    for key in sorted({k for t in graded for k in t} - {"reward"}):
        values = [t[key] for t in graded if key in t]
        metrics[key] = sum(values) / len(values)
    return metrics | {"trials": n, "ungraded": n - len(graded)}


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    _ = parser.add_argument("-i", "--input", type=Path, required=True, help="rewards.jsonl: one trial per line")
    _ = parser.add_argument("-o", "--output", type=Path, required=True, help="metric.json to write")
    args = parser.parse_args(argv)
    lines = Path(args.input).read_text().splitlines()
    trials: list[dict[str, float] | None] = [json.loads(line) for line in lines if line.strip()]
    _ = Path(args.output).write_text(json.dumps(compute(trials)) + "\n")


if __name__ == "__main__":
    main()
