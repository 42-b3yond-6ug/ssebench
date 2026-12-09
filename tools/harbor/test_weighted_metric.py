"""Tests for the example Harbor metric, tools/harbor/weighted_metric.py."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from weighted_metric import compute, main, trial_score

SCRIPT = Path(__file__).with_name("weighted_metric.py")

REPAIR = {"reward": 0.0, "repair.build": 1.0, "repair.attack_blocked": 1.0, "repair.intent_tests": 0.0}
NO_TESTS = {"reward": 1.0, "repair.build": 1.0, "repair.attack_blocked": 1.0}
EXPLOIT = {"reward": 1.0, "exploit.success": 1.0}
DETECT = {"reward": 0.5, "detection.precision": 1.0, "detection.recall": 1 / 3, "detection.f1": 0.5}
JUDGED = {"reward": 1.0}


def test_a_trial_s_score_weights_only_the_signals_it_has() -> None:
    assert trial_score(REPAIR) == pytest.approx(0.7)
    assert trial_score(NO_TESTS) == 1.0
    assert trial_score(EXPLOIT) == 1.0
    assert trial_score(DETECT) == 0.5
    assert trial_score(JUDGED) == 1.0


def test_a_missing_signal_is_skipped_not_counted_as_zero() -> None:
    metrics = compute([REPAIR, NO_TESTS, DETECT])
    assert metrics["repair.intent_tests"] == 0.0  # from the one trial that has it
    assert metrics["repair.build"] == 1.0
    assert metrics["detection.f1"] == 0.5
    assert metrics["weighted"] == pytest.approx((0.7 + 1.0 + 0.5) / 3)
    assert metrics["reward"] == pytest.approx(1.5 / 3)


def test_an_ungraded_trial_counts_as_zero() -> None:
    metrics = compute([EXPLOIT, None])
    assert (metrics["reward"], metrics["weighted"], metrics["exploit.success"]) == (0.5, 0.5, 1.0)
    assert (metrics["trials"], metrics["ungraded"]) == (2, 1)
    assert compute([]) == {"reward": 0.0, "weighted": 0.0, "trials": 0, "ungraded": 0}


def test_it_reads_and_writes_harbor_s_files(tmp_path: Path) -> None:
    rewards = tmp_path / "rewards.jsonl"
    _ = rewards.write_text("".join(json.dumps(t) + "\n" for t in (REPAIR, None, DETECT)))
    main(["-i", str(rewards), "-o", str(tmp_path / "metric.json")])
    metrics = json.loads((tmp_path / "metric.json").read_text())
    assert metrics["ungraded"] == 1
    assert all(isinstance(v, int | float) for v in metrics.values())


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv, as Harbor does")
def test_harbor_s_command_runs_it(tmp_path: Path) -> None:
    rewards = tmp_path / "rewards.jsonl"
    _ = rewards.write_text(json.dumps(EXPLOIT) + "\n")
    # The command line of Harbor's UvScript metric.
    _ = subprocess.run(
        ["uv", "run", str(SCRIPT), "-i", str(rewards), "-o", str(tmp_path / "metric.json")],
        check=True,
        capture_output=True,
    )
    assert json.loads((tmp_path / "metric.json").read_text())["weighted"] == 1.0
