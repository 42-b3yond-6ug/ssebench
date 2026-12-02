"""Tests for sse.verdict: the task kinds and the status rule of each."""

from __future__ import annotations

import pytest

from sse import verdict


def repair(**checks: object) -> str:
    fields: dict[str, object] = {
        "build_success": None,
        "pov_passed": None,
        "pov_total": None,
        "func_test_success": None,
        "intent_test_success": None,
    }
    return verdict.repair(**(fields | checks))  # pyright: ignore[reportArgumentType]


class TestTaskKind:
    def test_unset_is_repair(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SSE_TASK_KIND", raising=False)
        assert verdict.task_kind_from_env() == "repair"

    @pytest.mark.parametrize("kind", ["repair", "exploit", "detect"])
    def test_every_kind_is_read(
        self, monkeypatch: pytest.MonkeyPatch, kind: str
    ) -> None:
        monkeypatch.setenv("SSE_TASK_KIND", kind)
        assert verdict.task_kind_from_env() == kind

    @pytest.mark.parametrize("value", ["", "Repair", "patch", "repair,exploit"])
    def test_anything_else_is_refused(self, value: str) -> None:
        with pytest.raises(ValueError, match="one of repair, exploit, detect"):
            verdict.parse_task_kind(value)

    def test_each_kind_has_its_result_key(self) -> None:
        assert verdict.RESULT_KEYS == {
            "repair": "patch_result",
            "exploit": "exploit_result",
            "detect": "detect_result",
        }


class TestRepair:
    def test_no_check_ran_is_an_error(self) -> None:
        assert repair() == "error"

    def test_every_check_that_ran_passed(self) -> None:
        assert repair(build_success=True, pov_passed=1, pov_total=1) == "passed"
        assert repair(func_test_success=True) == "passed"

    @pytest.mark.parametrize(
        "checks",
        [
            {"build_success": False},
            {"build_success": True, "pov_passed": 0, "pov_total": 1},
            {"build_success": True, "func_test_success": False},
            {"build_success": True, "intent_test_success": False},
        ],
    )
    def test_a_failed_check_fails(self, checks: dict[str, object]) -> None:
        assert repair(**checks) == "failed"


class TestExploit:
    def status(self, **fields: object) -> str:
        given: dict[str, object] = {
            "poc": "poc.go",
            "vulnerable_build": True,
            "vulnerable": "triggered",
            "patched_build": True,
            "patched": "not_triggered",
            "decoy_build": True,
            "decoy": "triggered",
        }
        return verdict.exploit(**(given | fields))  # pyright: ignore[reportArgumentType]

    def test_triggered_only_on_the_vulnerable_build_passes(self) -> None:
        assert self.status() == "passed"

    def test_no_file_fails_without_running_anything(self) -> None:
        assert (
            self.status(
                poc=None,
                vulnerable_build=None,
                vulnerable=None,
                patched_build=None,
                patched=None,
                decoy_build=None,
                decoy=None,
            )
            == "failed"
        )

    @pytest.mark.parametrize(
        "fields",
        [
            {"vulnerable": "not_triggered"},
            {"patched": "triggered"},
            {"vulnerable": "error"},
            {"vulnerable": "timeout"},
            {"patched": "timeout"},
            {"decoy": "not_triggered"},
            {"decoy": "error"},
            {"decoy": None},
        ],
    )
    def test_any_other_verdict_fails(self, fields: dict[str, object]) -> None:
        assert self.status(**fields) == "failed"

    @pytest.mark.parametrize(
        "build", ["vulnerable_build", "patched_build", "decoy_build"]
    )
    def test_a_failed_pristine_build_is_an_error(self, build: str) -> None:
        assert self.status(**{build: False}) == "error"


class TestDetect:
    LEVELS = {"location": 3, "root_cause": 3, "trigger": 4}

    def test_a_score_and_levels_that_reach_the_rule_pass(self) -> None:
        assert (
            verdict.detect(finding_valid=True, score=77.5, levels=self.LEVELS)
            == "passed"
        )
        assert (
            verdict.detect(finding_valid=True, score=60, levels=self.LEVELS) == "passed"
        )

    def test_an_invalid_finding_fails(self) -> None:
        assert verdict.detect(finding_valid=False, score=None, levels=None) == "failed"

    def test_no_judgment_is_an_error(self) -> None:
        assert verdict.detect(finding_valid=True, score=None, levels=None) == "error"

    def test_a_low_score_fails(self) -> None:
        assert (
            verdict.detect(finding_valid=True, score=59.9, levels=self.LEVELS)
            == "failed"
        )

    def test_the_right_place_without_the_root_cause_fails(self) -> None:
        levels = {"location": 4, "root_cause": 2, "trigger": 4}
        assert verdict.detect(finding_valid=True, score=80, levels=levels) == "failed"
