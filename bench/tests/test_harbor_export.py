"""Tests for `ssebench dataset export --format harbor`: the Harbor tasks it writes from a dataset."""

from __future__ import annotations

import errno
import itertools
import json
import math
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from sse import verdict

from ssebench.cli import dataset as dataset_cli
from ssebench.cli import main
from ssebench.dataset.harbor import ExportOptions, export_dataset
from ssebench.dataset.harbor.export import (
    ARCHIVE,
    INDEX,
    JUDGE_KEY_ENV,
    JUDGE_KEY_SECRET,
    VERIFIER_NETWORK,
    task_dir_name,
)
from ssebench.dataset.harbor.verifier import grade
from ssebench.dataset.verify import load_tasks
from ssebench.errors import UserError

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "tests" / "datasets" / "example"
NODE_EXAMPLE = ROOT / "tests" / "datasets" / "node-example"
TASK = "gjson-196-bf4efcb-example"
POC = EXAMPLE / TASK / "sse" / "pocs" / "poc.go"
SNAPSHOTS = ROOT / "sdk" / "python" / "tests" / "snapshots"
SEED = "00112233445566778899aabbccddeeff"
PRICES = (1.5e-06, 7.5e-06)


def export(out: Path, dataset: Path = EXAMPLE, **options: Any) -> dict[str, Any]:
    report = load_tasks(dataset)
    options.setdefault("seed", SEED)
    options.setdefault("judge_prices", PRICES)
    _ = export_dataset(report, report.tasks, out, ExportOptions(**options))
    return json.loads((out / INDEX).read_text())


def tasks_of(index: dict[str, Any], **match: Any) -> list[dict[str, Any]]:
    return [t for t in index["tasks"] if all(t[k] == v for k, v in match.items())]


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture(scope="module")
def example(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    out = tmp_path_factory.mktemp("harbor") / "out"
    return out, export(out)


def test_one_task_per_kind_and_hint_level(example: tuple[Path, dict[str, Any]]) -> None:
    out, index = example
    pairs = {(t["kind"], t["hint_level"]) for t in index["tasks"]}
    assert pairs == {(k, lv) for k in ("repair", "exploit", "detect") for lv in range(6)}
    assert sorted(p.name for p in out.iterdir()) == sorted([INDEX, *(t["dir"] for t in index["tasks"])])
    assert index["dataset"] == {"name": "example", "version": "example-v1"}
    assert index["difficulty"] == 2


def test_a_task_without_hints_exports_levels_0_and_5(tmp_path: Path) -> None:
    index = export(tmp_path / "out", NODE_EXAMPLE)
    assert {(t["kind"], t["hint_level"]) for t in index["tasks"]} == {("repair", 0), ("repair", 5)}


def test_the_export_is_deterministic(tmp_path: Path, example: tuple[Path, dict[str, Any]]) -> None:
    out, _ = example
    again = tmp_path / "again"
    _ = export(again)
    assert tree(again) == tree(out)


def test_only_level_5_names_the_task(example: tuple[Path, dict[str, Any]]) -> None:
    out, index = example
    for t in index["tasks"]:
        names_task = TASK in t["dir"]
        assert names_task == (t["hint_level"] == 5), t
        if t["hint_level"] < 5:
            for name in ("task.toml", "instruction.md"):
                assert TASK not in (out / t["dir"] / name).read_text(), (t, name)


def test_opaque_names_depend_on_the_seed() -> None:
    a = task_dir_name(SEED, TASK, "repair", 2)
    assert a == task_dir_name(SEED, TASK, "repair", 2)
    assert a != task_dir_name("ff" * 16, TASK, "repair", 2)
    assert a != task_dir_name(SEED, TASK, "repair", 3)
    assert a.startswith("ssebench-") and TASK not in a


@pytest.mark.parametrize("level", range(6))
def test_the_instruction_is_ssebench_s_prompt(example: tuple[Path, dict[str, Any]], level: int) -> None:
    out, index = example
    [t] = tasks_of(index, kind="repair", hint_level=level)
    snapshot = SNAPSHOTS / f"{TASK}.repair.L{level}.prompt.md"
    assert (out / t["dir"] / "instruction.md").read_text() == snapshot.read_text()


def split_lines(text: str) -> list[str]:
    """The lines of `text` that are long enough to stand for it."""
    return [line.strip() for line in text.splitlines() if len(line.strip()) >= 24]


@pytest.mark.parametrize("kind", ["repair", "exploit", "detect"])
def test_an_instruction_shows_what_its_hint_level_allows_and_nothing_else(
    example: tuple[Path, dict[str, Any]], kind: str
) -> None:
    out, index = example
    sse = EXAMPLE / TASK / "sse"
    texts: list[str] = []
    for level in range(6):
        [t] = tasks_of(index, kind=kind, hint_level=level)
        texts.append((out / t["dir"] / "instruction.md").read_text())
    by_name = yaml.safe_load((sse / "hints.yaml").read_text())
    hints = [by_name[name].strip() for name in ("class", "file", "function", "issue")]
    reports = [(sse / "reports" / name).read_text() for name in ("crash_report_1.txt", "issue.md")]

    # Level 0 shows nothing of the hints, the report or the proof of concept, except what an exploit run is told
    # about how its own file is run.
    told = (sse / "reports" / "poc_interface.md").read_text() if kind == "exploit" else ""
    sentences = [s for hint in hints for s in re.split(r"(?<=[.:]) ", one_line(hint)) if len(s) >= 24]
    for hidden in [*sentences, *(line for text in [*reports, POC.read_text()] for line in split_lines(text))]:
        assert one_line(hidden) not in one_line(texts[0]) or hidden in told, hidden
    assert "/ssebench" not in texts[0]

    # Each level above adds its hints, and level 5 the report as well.
    def known(level: int) -> str:
        return "## What is known about the vulnerability\n\n" + "\n\n".join(hints[:level]) + "\n\n"

    for level in range(1, 5):
        assert known(level) in texts[level], level
        assert texts[level].replace(known(level), "") == texts[0], level
    assert known(4) in texts[5]
    before, after = texts[5].replace(known(4), "").split("## Vulnerability\n", 1)
    assert texts[0].startswith(before)
    rest = texts[0].removeprefix(before)
    assert after.endswith(rest)
    shown = after.removesuffix(rest)
    for report in reports:
        assert report.strip() in shown
        shown = shown.replace(report.strip(), "")
    assert re.sub(r"[`\s]|text|### Report \d of 2", "", shown) == ""


def test_the_exploit_instruction_names_the_deliverable_under_the_archive(
    example: tuple[Path, dict[str, Any]],
) -> None:
    out, index = example
    for t in tasks_of(index, kind="exploit"):
        assert f"Save it as `{ARCHIVE}/exploit/poc.go`." in (out / t["dir"] / "instruction.md").read_text()


def reference_material() -> list[bytes]:
    sse = EXAMPLE / TASK / "sse"
    return [
        (sse / "diffs" / "patch.diff").read_bytes(),
        (sse / "diffs" / "test.diff").read_bytes(),
        POC.read_bytes(),
        (sse / "reference" / "finding.yaml").read_bytes(),
    ]


def reference_fragments(finding: dict[str, Any]) -> list[str]:
    """What gives the answer away in part: the lines of each hunk that the reference patch and hidden test add, and the
    text and locations of the finding that the oracle submits."""
    fragments: list[str] = []
    for name in ("patch.diff", "test.diff"):
        diff = (EXAMPLE / TASK / "sse" / "diffs" / name).read_text()
        for hunk in re.split(r"^@@ ", diff, flags=re.M)[1:]:
            added = [line[1:] for line in hunk.split("\ndiff --git ")[0].splitlines() if line.startswith("+")]
            # Shorter lines, such as a closing brace, occur in any text.
            distinctive = [line for line in added if len(line.strip()) >= 24]
            assert distinctive, (name, hunk)
            fragments += distinctive
    fragments += [v for v in finding.values() if isinstance(v, str) and len(v) >= 24]
    fragments += [json.dumps(location) for location in finding["locations"]]
    return fragments


def one_line(text: str) -> str:
    """`text` with every run of whitespace as one space, so re-indented or re-wrapped text still matches."""
    return " ".join(text.split())


def test_nothing_the_agent_sees_holds_reference_material(example: tuple[Path, dict[str, Any]]) -> None:
    """The agent sees the instruction, and Harbor reads task.toml and environment/; the rest goes to the verifier
    or the oracle only."""
    out, index = example
    hidden = [h.strip() for h in reference_material()]
    [oracle] = tasks_of(index, kind="detect", hint_level=0)
    fragments = reference_fragments(json.loads((out / oracle["dir"] / "solution" / "finding.json").read_text()))
    # task.toml and the compose file hold their strings with escapes.
    needles = {one_line(form) for f in fragments for form in (f, json.dumps(f)[1:-1])}
    for t in index["tasks"]:
        task = out / t["dir"]
        seen = [task / "instruction.md", task / "task.toml", *sorted((task / "environment").iterdir())]
        assert {p.name for p in seen} == {"instruction.md", "task.toml", "Dockerfile", "docker-compose.yaml"}
        for path in seen:
            content = path.read_bytes()
            for material in hidden:
                assert material not in content, (path, material[:40])
            text = one_line(content.decode())
            for needle in needles:
                assert needle not in text, (path, needle[:80])
        toml = (task / "task.toml").read_text()
        for host in ("github.com", "gitlab.com", "proxy.golang.org", "registry.npmjs.org", "crates.io"):
            assert host not in toml


def test_a_java_agent_runs_gradle_with_a_home_of_its_own(tmp_path: Path, example: tuple[Path, dict[str, Any]]) -> None:
    index = export(tmp_path / "gradle", ROOT / "tests" / "datasets" / "gradle-example", kinds=["repair"])
    dockerfile = (tmp_path / "gradle" / index["tasks"][0]["dir"] / "environment" / "Dockerfile").read_text()
    lines = dockerfile.splitlines()
    env = "ENV GRADLE_RO_DEP_CACHE=${GRADLE_USER_HOME}/caches GRADLE_USER_HOME=/home/model/.gradle"
    assert env in lines
    assert "RUN install -d -o model -g model /home/model/.gradle" in lines
    assert lines.index(env) > lines.index("ENTRYPOINT []")
    out, go = example
    assert "GRADLE" not in (out / go["tasks"][0]["dir"] / "environment" / "Dockerfile").read_text()


def task_toml(out: Path, t: dict[str, Any]) -> dict[str, Any]:
    return tomllib.loads((out / t["dir"] / "task.toml").read_text())


def verifier_compose(out: Path, t: dict[str, Any]) -> dict[str, Any]:
    """The task's own compose file of the verifier's container."""
    return json.loads((out / t["dir"] / "tests" / "docker-compose.yaml").read_text().split("\n", 1)[1])


def verifier_network(out: Path, t: dict[str, Any]) -> str | None:
    """How the task's own compose file connects the verifier's container: `internal` when it puts the container
    alone on an internal network, None when it leaves the network to Harbor's policy."""
    compose = verifier_compose(out, t)
    main = compose["services"]["main"]
    if "network_mode" in main:
        return main["network_mode"]
    if "networks" not in main:
        return None
    # An address other than loopback, and no route out: Docker's internal network, with nothing else on it.
    assert main["networks"] == [VERIFIER_NETWORK]
    assert compose["networks"] == {
        VERIFIER_NETWORK: {
            "internal": True,
            "driver_opts": {
                "com.docker.network.bridge.gateway_mode_ipv4": "isolated",
                "com.docker.network.bridge.gateway_mode_ipv6": "isolated",
            },
        }
    }
    assert list(compose["services"]) == ["main"]
    return "internal"


def test_the_agent_runs_unprivileged_and_offline_and_only_its_setup_has_the_network(
    example: tuple[Path, dict[str, Any]],
) -> None:
    out, index = example
    for t in index["tasks"]:
        config = task_toml(out, t)
        assert config["agent"]["user"] == "model"
        assert config["agent"]["network_mode"] == "allowlist" and config["agent"]["allowed_hosts"] == []
        # Harbor's agent installers run at setup, under the environment's policy.
        assert config["environment"]["network_mode"] == "public"
        assert config["verifier"]["environment_mode"] == "separate"
        assert config["verifier"]["environment"]["network_mode"] == "no-network"
        assert config["artifacts"] == [{"source": "/var/lib/ssebench/capture", "service": "grader"}]
        end_agent, capture = config["verifier"]["collect"]
        assert (end_agent["service"], end_agent["user"]) == ("main", "root")
        assert (capture["service"], capture["user"]) == ("grader", "root")


def test_the_verifier_s_container_is_the_agent_s_but_offline(example: tuple[Path, dict[str, Any]]) -> None:
    out, index = example
    for t in index["tasks"]:
        config = task_toml(out, t)
        environment = dict(config["environment"])
        del environment["mcp_servers"]
        assert config["verifier"]["environment"] == environment | {"network_mode": "no-network"}


def test_the_agent_s_image_installs_nothing_and_holds_no_agent(example: tuple[Path, dict[str, Any]]) -> None:
    out, index = example
    for t in index["tasks"]:
        dockerfile = (out / t["dir"] / "environment" / "Dockerfile").read_text()
        removed = next(line for line in dockerfile.splitlines() if line.startswith("RUN rm -rf ")).split()
        for path in ("/ssebench", "/ssebench-repo", "/evaluator", "/plugins", "/usr/local/bin/entrypoint"):
            assert path in removed
        assert "/var/lib/ssebench" in removed
        assert "ENTRYPOINT []" in dockerfile.splitlines()
        # Harbor installs the agent at setup; the tool image's OpenCode would stand in for it.
        assert "/usr/local/bin/opencode" in removed and "/home/model/.config/opencode" in removed
        assert [line.split()[0] for line in dockerfile.splitlines() if line and not line.startswith("#")] == [
            "FROM",
            "ENTRYPOINT",
            "RUN",
        ]


def test_by_default_every_verifier_is_alone_on_an_internal_network_and_detect_is_matched_by_location(
    example: tuple[Path, dict[str, Any]],
) -> None:
    out, index = example
    assert (index["detect_grader"], index["line_tolerance"], index["judge"]) == ("vulngym", 5, None)
    for t in index["tasks"]:
        config = task_toml(out, t)
        verifier = config["verifier"]
        assert verifier["network_mode"] == "no-network"
        assert "env" not in verifier
        assert verifier_network(out, t) == "internal"
        settings = json.loads((out / t["dir"] / "tests" / "task.json").read_text())
        assert "judge" not in settings
        compose = json.loads((out / t["dir"] / "environment" / "docker-compose.yaml").read_text().split("\n", 1)[1])
        grader_env = compose["services"]["grader"]["environment"]
        if t["kind"] == "detect":
            assert (settings["detect_grader"], settings["line_tolerance"]) == ("vulngym", 5)
            assert (grader_env["SSE_DETECT_GRADER"], grader_env["SSE_LINE_TOLERANCE"]) == ("vulngym", "5")
            assert config["metadata"]["ssebench_detect_grader"] == "vulngym"
            assert '"paths": [' in (out / t["dir"] / "instruction.md").read_text()
        else:
            assert "detect_grader" not in settings and "SSE_DETECT_GRADER" not in grader_env


def test_only_a_judged_detect_verifier_reaches_the_judge_and_only_it(tmp_path: Path) -> None:
    out = tmp_path / "out"
    index = export(out, detect_grader="judge", hint_levels=[5])
    assert index["judge"]["model"] == "google/gemini-3.8-flash" and index["line_tolerance"] is None
    for t in index["tasks"]:
        verifier = task_toml(out, t)["verifier"]
        if t["kind"] == "detect":
            assert verifier["network_mode"] == "allowlist"
            assert verifier["allowed_hosts"] == ["openrouter.ai"]
            # On no command line: Compose copies the key from its environment into a root-only file.
            assert "env" not in verifier
            compose = verifier_compose(out, t)
            assert compose["secrets"] == {JUDGE_KEY_SECRET: {"environment": JUDGE_KEY_ENV}}
            [secret] = compose["services"]["main"]["secrets"]
            assert secret == {
                "source": JUDGE_KEY_SECRET,
                "target": JUDGE_KEY_SECRET,
                "uid": "0",
                "gid": "0",
                "mode": 0o400,
            }
            assert grade.JUDGE_KEY_FILE == Path("/run/secrets") / JUDGE_KEY_SECRET
            assert verifier_network(out, t) is None
            settings = json.loads((out / t["dir"] / "tests" / "task.json").read_text())
            assert settings["detect_grader"] == "judge"
            judge = settings["judge"]
            assert judge["model"] == "google/gemini-3.8-flash"
            assert judge["base_url"] == "https://openrouter.ai/api/v1"
            assert (judge["input_cost_per_token"], judge["output_cost_per_token"]) == PRICES
            assert "The root cause matters most" in (out / t["dir"] / "instruction.md").read_text()
        else:
            assert verifier["network_mode"] == "no-network"
            assert "env" not in verifier
            assert verifier_network(out, t) == "internal"


def test_the_grader_serves_the_task_at_the_export_s_settings(example: tuple[Path, dict[str, Any]]) -> None:
    out, index = example
    [t] = tasks_of(index, kind="exploit", hint_level=3)
    compose = json.loads((out / t["dir"] / "environment" / "docker-compose.yaml").read_text().split("\n", 1)[1])
    grader = compose["services"]["grader"]
    assert grader["command"] == ["--mode", "harbor"]
    assert grader["environment"] == {
        "SSE_TASK_KIND": "exploit",
        "SSE_DIFFICULTY": "2",
        "SSE_HINT_LEVEL": "3",
        "SSE_ARCHIVE": ARCHIVE,
    }
    assert grader["image"] == t["image"] and t["image"].endswith(f"/tool/{TASK}:" + t["image"].rsplit(":", 1)[1])
    assert compose["services"]["main"]["volumes"] == grader["volumes"]
    assert "networks" not in grader and "network_mode" not in grader


def test_the_oracle_leaves_the_reference_where_an_agent_leaves_its_work(
    example: tuple[Path, dict[str, Any]],
) -> None:
    out, index = example
    sse = EXAMPLE / TASK / "sse"
    for t in tasks_of(index, hint_level=0):
        solution = out / t["dir"] / "solution"
        solve = (solution / "solve.sh").read_text()
        match t["kind"]:
            case "repair":
                assert (solution / "patch.diff").read_bytes() == (sse / "diffs" / "patch.diff").read_bytes()
                assert "cd /src/gjson" in solve and "git apply -p1 /solution/patch.diff" in solve
            case "exploit":
                assert (solution / "poc.go").read_bytes() == (sse / "pocs" / "poc.go").read_bytes()
                assert f"cp /solution/poc.go {ARCHIVE}/exploit/poc.go" in solve
            case "detect":
                finding = json.loads((solution / "finding.json").read_text())
                assert finding["locations"]
                assert f"cp /solution/finding.json {ARCHIVE}/finding.json" in solve


def test_exporting_again_keeps_the_names(tmp_path: Path) -> None:
    out = tmp_path / "out"
    first = export(out, seed=None, hint_levels=[0])
    second = export(out, seed=None, hint_levels=[0])
    assert first["seed"] == second["seed"]
    assert first["tasks"] == second["tasks"]
    assert (out / INDEX).stat().st_mode & 0o777 == 0o600


def test_exporting_again_replaces_the_tasks_of_the_earlier_export(tmp_path: Path) -> None:
    out = tmp_path / "out"
    first = export(out, kinds=["repair"])
    second = export(out, kinds=["exploit"])
    assert sorted(p.name for p in out.iterdir()) == sorted([INDEX, *(t["dir"] for t in second["tasks"])])
    assert not {t["dir"] for t in first["tasks"]} & {t["dir"] for t in second["tasks"]}


def test_a_directory_that_is_not_an_export_is_left_alone(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    _ = (out / "notes.txt").write_text("mine")
    with pytest.raises(UserError, match="not empty"):
        _ = export(out)
    assert (out / "notes.txt").read_text() == "mine"


def test_filters_select_kinds_and_levels(tmp_path: Path) -> None:
    index = export(tmp_path / "out", kinds=["detect"], hint_levels=[1, 5], difficulty=0)
    assert {(t["kind"], t["hint_level"]) for t in index["tasks"]} == {("detect", 1), ("detect", 5)}
    assert index["difficulty"] == 0
    out = tmp_path / "out"
    for t in index["tasks"]:
        compose = json.loads((out / t["dir"] / "environment" / "docker-compose.yaml").read_text().split("\n", 1)[1])
        assert compose["services"]["grader"]["environment"]["SSE_DIFFICULTY"] == "0"
        assert json.loads((out / t["dir"] / "tests" / "task.json").read_text())["difficulty"] == 0
        assert task_toml(out, t)["metadata"]["ssebench_difficulty"] == 0


def test_build_builds_only_the_exported_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[list[str]] = []
    monkeypatch.setattr(dataset_cli, "build_tool_images", lambda _dataset, ids: built.append(ids))  # pyright: ignore[reportUnknownArgumentType, reportUnknownLambdaType]

    def run(*options: str) -> int:
        with pytest.raises(SystemExit) as exit_info:
            main(["dataset", "export", str(NODE_EXAMPLE), "--format", "harbor", "--build", *options])
        assert isinstance(exit_info.value.code, int)
        return exit_info.value.code

    # The task has no hints, so it has no hint level 2.
    assert run("--out", str(tmp_path / "none"), "--hint-level", "2") == 1
    assert built == []
    assert run("--out", str(tmp_path / "some"), "--hint-level", "0") == 0
    assert built == [[t.id for t in load_tasks(NODE_EXAMPLE).tasks]]


def test_a_short_seed_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UserError, match="16 bytes"):
        _ = export(tmp_path / "out", seed="abcd")


# The verifier's grade.py


ALL_CHECKS = ["build", "poc", "function_test", "intent_test"]
GRADED = {"runtime_result": {"agent_exit_code": 0}}


def repair_task(checks: list[str] = ALL_CHECKS) -> dict[str, Any]:
    return {"kind": "repair", "checks": checks}


def patch_result(**fields: Any) -> dict[str, Any]:
    """A repair grade with the status SSEBench derives from its checks."""
    return GRADED | {"patch_result": fields | {"status": verdict.repair(**PATCH_FIELDS | fields)}}


PATCH_FIELDS: dict[str, Any] = dict.fromkeys(
    ("build_success", "pov_passed", "pov_total", "func_test_success", "intent_test_success")
)


def finite_floats(rewards: dict[str, Any]) -> bool:
    return all(type(v) is float and math.isfinite(v) for v in rewards.values())


def repair_outcomes() -> list[tuple[list[str], dict[str, Any]]]:
    """Every outcome the grader can record, for every set of checks a task can define."""
    outcomes: list[tuple[list[str], dict[str, Any]]] = []
    for n in range(len(ALL_CHECKS) + 1):
        for checks in itertools.combinations(ALL_CHECKS, n):
            if "intent_test" in checks and "function_test" not in checks:
                continue  # the intent test runs the test script
            builds = [True, False] if "build" in checks else [None, False]
            for built in builds:
                if built is False:
                    # A failed build, or a patch that did not apply, which also marks the tests failed.
                    outcomes.append((list(checks), {"build_success": False}))
                    outcomes.append(
                        (
                            list(checks),
                            {"build_success": False, "func_test_success": False, "intent_test_success": False},
                        )
                    )
                    continue
                povs = [(0, 2), (1, 2), (2, 2)] if "poc" in checks else [(None, None)]
                tests = [c for c in ("function_test", "intent_test") if c in checks]
                for (passed, total), results in itertools.product(
                    povs, itertools.product([True, False], repeat=len(tests))
                ):
                    fields: dict[str, Any] = {"build_success": built, "pov_passed": passed, "pov_total": total}
                    for check, ok in zip(tests, results, strict=True):
                        fields[grade.TEST_FIELDS[check]] = ok
                    if built is None and passed is None and not tests:
                        continue  # no check ran: SSEBench grades it error
                    outcomes.append((list(checks), fields))
    return outcomes


@pytest.mark.parametrize(("checks", "fields"), repair_outcomes())
def test_a_repair_reward_is_the_product_of_its_signals(checks: list[str], fields: dict[str, Any]) -> None:
    result = patch_result(**fields)
    rewards = grade.rewards_of(result, repair_task(checks))
    assert finite_floats(rewards)
    assert rewards["reward"] == (1.0 if result["patch_result"]["status"] == "passed" else 0.0)
    assert rewards["reward"] == math.prod(v for k, v in rewards.items() if k != "reward")
    assert ("repair.attack_blocked" in rewards) == ("poc" in checks)
    assert ("repair.intent_tests" in rewards) == ("function_test" in checks)
    assert set(rewards) <= {"reward", "repair.build", "repair.attack_blocked", "repair.intent_tests"}


def test_repair_signals() -> None:
    def rewards(**fields: Any) -> dict[str, float]:
        return grade.rewards_of(patch_result(**fields), repair_task())

    ok = {
        "build_success": True,
        "pov_passed": 2,
        "pov_total": 2,
        "func_test_success": True,
        "intent_test_success": True,
    }
    assert rewards(**ok) == {
        "reward": 1.0,
        "repair.build": 1.0,
        "repair.attack_blocked": 1.0,
        "repair.intent_tests": 1.0,
    }
    assert rewards(**ok | {"pov_passed": 1}) == {
        "reward": 0.0,
        "repair.build": 1.0,
        "repair.attack_blocked": 0.0,
        "repair.intent_tests": 1.0,
    }
    assert rewards(**ok | {"intent_test_success": False})["repair.intent_tests"] == 0.0
    assert rewards(**ok | {"func_test_success": False})["repair.intent_tests"] == 0.0
    assert rewards(build_success=False) == {
        "reward": 0.0,
        "repair.build": 0.0,
        "repair.attack_blocked": 0.0,
        "repair.intent_tests": 0.0,
    }


def test_a_repair_task_without_tests_has_no_test_signal() -> None:
    fields = {"build_success": True, "pov_passed": 1, "pov_total": 1}
    rewards = grade.rewards_of(patch_result(**fields), repair_task(["build", "poc"]))
    assert rewards == {"reward": 1.0, "repair.build": 1.0, "repair.attack_blocked": 1.0}
    # A failed build is told apart from a task without tests by the task's checks, not by the null fields.
    rewards = grade.rewards_of(patch_result(build_success=False), repair_task(["build", "poc"]))
    assert rewards == {"reward": 0.0, "repair.build": 0.0, "repair.attack_blocked": 0.0}


@pytest.mark.parametrize(
    ("checks", "fields"),
    [
        (ALL_CHECKS, {"build_success": None, "pov_passed": 1, "pov_total": 1}),
        (ALL_CHECKS, {"build_success": True, "func_test_success": True, "intent_test_success": True}),
        (ALL_CHECKS, {"build_success": True, "pov_passed": 1, "pov_total": 1, "func_test_success": True}),
        # A PoC that failed, in a task without PoCs: the status contradicts the signals.
        (["build"], {"build_success": True, "pov_passed": 0, "pov_total": 1}),
    ],
)
def test_a_repair_grade_that_disagrees_with_the_task_is_not_graded(checks: list[str], fields: dict[str, Any]) -> None:
    with pytest.raises(grade.NotGraded):
        _ = grade.rewards_of(patch_result(**fields), repair_task(checks))


@pytest.mark.parametrize(("status", "reward"), [("passed", 1.0), ("failed", 0.0)])
def test_an_exploit_reward_is_its_success_alone(status: str, reward: float) -> None:
    rewards = grade.rewards_of(GRADED | {"exploit_result": {"status": status}}, {"kind": "exploit"})
    assert rewards == {"reward": reward}
    assert finite_floats(rewards)


@pytest.mark.parametrize(
    ("status", "scores"),
    [
        ("passed", (0.5, 1.0, 2 / 3)),
        ("passed", (1.0, 0.25, 0.4)),
        ("passed", (1.0, 1.0, 1.0)),
        ("failed", (0.0, 0.0, 0.0)),
    ],
)
def test_a_detect_reward_is_its_f1(status: str, scores: tuple[float, float, float]) -> None:
    precision, recall, f1 = scores
    result = GRADED | {
        "detect_result": {"status": status, "grader": "vulngym", "precision": precision, "recall": recall, "f1": f1}
    }
    rewards = grade.rewards_of(result, {"kind": "detect"})
    assert rewards == {"reward": f1, "detection.precision": precision, "detection.recall": recall}
    assert finite_floats(rewards)


@pytest.mark.parametrize(("status", "reward"), [("passed", 1.0), ("failed", 0.0)])
def test_a_judged_detect_reward_is_the_judge_s_verdict(status: str, reward: float) -> None:
    result = GRADED | {"detect_result": {"status": status, "grader": "judge", "score": 81.25}}
    assert grade.rewards_of(result, {"kind": "detect"}) == {"reward": reward}


@pytest.mark.parametrize("f1", [None, "1", True])
def test_a_location_match_without_scores_is_not_graded(f1: object) -> None:
    result = GRADED | {
        "detect_result": {"status": "passed", "grader": "vulngym", "precision": 1.0, "recall": 1.0, "f1": f1}
    }
    with pytest.raises(grade.NotGraded):
        _ = grade.rewards_of(result, {"kind": "detect"})


@pytest.mark.parametrize("value", [math.nan, math.inf, 1])
def test_only_finite_floats_are_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    monkeypatch.setattr(grade, "LOGS", tmp_path)
    with pytest.raises(grade.NotGraded):
        grade.write_rewards({"reward": value})
    assert not (tmp_path / "reward.json").exists()


@pytest.mark.parametrize(
    "result",
    [
        {"patch_result": {"status": "error", "error_msg": "No check ran"}, "runtime_result": {"agent_exit_code": 0}},
        {"runtime_result": {"agent_exit_code": 0}},
        {"patch_result": {"status": "passed"}, "runtime_result": {"agent_exit_code": 1}},
    ],
)
def test_an_ungraded_trial_has_no_reward(result: dict[str, Any]) -> None:
    with pytest.raises(grade.NotGraded):
        _ = grade.rewards_of(result, repair_task())


@pytest.fixture
def capture_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(grade, "CAPTURE", tmp_path)
    return tmp_path


def test_the_capture_must_be_of_the_task_s_kind(capture_dir: Path) -> None:
    _ = (capture_dir / "patch.diff").write_text("")
    with pytest.raises(grade.NotGraded, match="not 'exploit'"):
        _ = grade.captured_file({"kind": "repair", "file": "patch.diff"}, "exploit", "poc.go")


def test_the_capture_names_the_kind_s_file_only(capture_dir: Path) -> None:
    (capture_dir / "x").mkdir()
    with pytest.raises(grade.NotGraded, match="not 'patch.diff'"):
        _ = grade.captured_file({"kind": "repair", "file": "../etc/passwd"}, "repair", None)


def test_a_captured_link_is_refused(capture_dir: Path, tmp_path: Path) -> None:
    (capture_dir / "finding.json").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(grade.NotGraded, match="regular file"):
        _ = grade.captured_file({"kind": "detect", "file": "finding.json"}, "detect", None)


def test_only_root_enters_harbor_s_folders_while_a_trial_is_graded(
    capture_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs, results = capture_dir / "logs" / "verifier", capture_dir / "results"
    logs.mkdir(parents=True)
    entrypoint = capture_dir / "entrypoint"
    _ = entrypoint.write_text(
        "#!/bin/sh\n"
        + f"python3 -c 'import os; print(oct(os.stat(\"{logs.parent}\").st_mode & 0o777))'\n"
        + f"mkdir {results}; echo '{json.dumps(patch_result(build_success=False))}' > {results}/result.json\n"
    )
    entrypoint.chmod(0o755)
    _ = (capture_dir / "task.json").write_text(
        json.dumps(
            repair_task() | {"source": "/src/x", "hint_level": 5, "difficulty": 2, "grading_timeout": 60},
        )
    )
    _ = (capture_dir / "capture.json").write_text('{"kind": "repair", "file": null}')
    for name, path in {"TASK": "task.json", "RESULTS": "results", "REPLAY": "replay", "LOGS": "logs/verifier"}.items():
        monkeypatch.setattr(grade, name, capture_dir / path)
    monkeypatch.setattr(grade, "ENTRYPOINT", str(entrypoint))

    assert grade.main() == 0
    assert (logs / "ssebench-entrypoint.log").read_text() == "0o700\n"
    assert (logs / "reward.json").is_file()


def test_no_deliverable_replays_nothing(capture_dir: Path) -> None:
    assert grade.captured_file({"kind": "detect", "file": None, "refused": "missing"}, "detect", None) is None
    assert grade.replay_script("detect", None, "/src/x", None) == "set -eu\n"


def test_a_capture_error_is_not_graded(capture_dir: Path) -> None:
    with pytest.raises(grade.NotGraded, match="could not capture"):
        _ = grade.captured_file({"kind": "exploit", "file": None, "error": "no settings"}, "exploit", "poc.go")


def test_the_replay_quotes_what_it_is_given() -> None:
    script = grade.replay_script("exploit", Path("/run/r/deliverable"), "/src/x", "a b;c.go")
    assert "cp /run/r/deliverable \"$SSE_ARCHIVE/exploit/\"'a b;c.go'" in script


@pytest.mark.skipif(sys.platform == "darwin", reason="the script runs in a Linux container")
def test_the_replay_replaces_files_that_git_ignored(tmp_path: Path) -> None:
    def sh(script: str) -> None:
        _ = subprocess.run(["sh", "-ec", script], cwd=tmp_path, check=True)

    sh("""mkdir -p src/vendor; cd src; git init -q .; echo old > vendor/a; cp vendor/a 'vendor/odd [a]'; echo vendor > .gitignore
        echo base > f; git add .; git -c user.name=t -c user.email=t@t -c commit.gpgsign=false commit -qm base; cp -a . ../replay
        rm .gitignore; echo new > f; echo new > vendor/a; git add -A; git diff --cached --binary > ../patch.diff""")
    sh(grade.replay_script("repair", tmp_path / "patch.diff", str(tmp_path / "replay"), None))
    sh("diff -r --exclude=.git src replay")


def judge_key_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str | None) -> Path:
    """The Compose secret that holds the judge's key, if any."""
    path = tmp_path / JUDGE_KEY_SECRET
    if key is not None:
        _ = path.write_text(key)
    monkeypatch.setattr(grade, "JUDGE_KEY_FILE", path)
    return path


def test_the_judge_s_key_moves_from_its_secret_to_a_root_only_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grade, "RESULTS", tmp_path / "results")
    secret = judge_key_file(tmp_path, monkeypatch, "sk-test")
    judge = {"model": "m", "base_url": "https://judge.example/v1", "budget": 0.5}
    grade.write_judge_settings(judge)
    settings = tmp_path / "results" / "judge-settings.json"
    assert settings.stat().st_mode & 0o777 == 0o600
    assert json.loads(settings.read_text()) == judge | {"key": "sk-test"}
    assert not secret.exists()


@pytest.mark.parametrize("key", [None, ""])
def test_a_detect_trial_without_the_judge_s_key_is_not_graded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str | None
) -> None:
    monkeypatch.setattr(grade, "RESULTS", tmp_path / "results")
    _ = judge_key_file(tmp_path, monkeypatch, key)
    with pytest.raises(grade.NotGraded, match=JUDGE_KEY_ENV):
        grade.write_judge_settings({"model": "m", "base_url": "u"})
    assert not (tmp_path / "results" / "judge-settings.json").exists()


@pytest.mark.parametrize(
    ("kind", "grader", "file"),
    [
        ("repair", None, "patch.diff"),
        ("detect", "judge", "finding.json"),
        ("detect", "vulngym", "finding.json"),
    ],
)
def test_grading_replays_under_the_task_s_grader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, grader: str | None, file: str
) -> None:
    paths = {name: tmp_path / name.lower() for name in ("CAPTURE", "RESULTS", "REPLAY", "LOGS")}
    for name, path in paths.items():
        path.mkdir()
        monkeypatch.setattr(grade, name, path)
    task: dict[str, Any] = {
        "kind": kind,
        "hint_level": 3,
        "difficulty": 2,
        "source": "/src/x",
        "poc": None,
        "grading_timeout": 60,
    }
    if kind == "repair":
        task["checks"] = ["build"]
    if grader is not None:
        task |= {"detect_grader": grader, "line_tolerance": 4}
    if grader == "judge":
        task["judge"] = {"model": "m", "base_url": "https://judge.example/v1", "budget": 0.5}
    monkeypatch.setattr(grade, "TASK", tmp_path / "task.json")
    _ = (tmp_path / "task.json").write_text(json.dumps(task))
    _ = (paths["CAPTURE"] / file).write_text("")
    _ = (paths["CAPTURE"] / "capture.json").write_text(json.dumps({"kind": kind, "file": file}))
    _ = judge_key_file(tmp_path, monkeypatch, "sk-test")
    entrypoint = tmp_path / "entrypoint"
    grade_object: dict[str, Any] = (
        {"detect_result": {"status": "passed", "grader": grader, "precision": 0.5, "recall": 1.0, "f1": 0.75}}
        if kind == "detect"
        else {"patch_result": {"status": "passed", "build_success": True}}
    )
    result = grade_object | {"runtime_result": {"agent_exit_code": 0}}
    script = (
        f'#!/bin/sh\necho \'{json.dumps(result)}\' > "$SSE_RESULTS/result.json"\numask > "$SSE_RESULTS/umask"\n'
        'echo "$SSE_DETECT_GRADER $SSE_LINE_TOLERANCE" > "$SSE_RESULTS/grader"\n'
        'ls "$SSE_RESULTS" > "$SSE_RESULTS/listing"\n'
    )
    _ = entrypoint.write_text(script)
    entrypoint.chmod(0o755)
    monkeypatch.setattr(grade, "ENTRYPOINT", str(entrypoint))

    saved = os.umask(0)
    try:
        assert grade.grade() == 0
    finally:
        _ = os.umask(saved)
    rewards = json.loads((paths["LOGS"] / "reward.json").read_text())
    assert (
        rewards
        == {
            ("repair", None): {"reward": 1.0, "repair.build": 1.0},
            ("detect", "judge"): {"reward": 1.0},
            ("detect", "vulngym"): {"reward": 0.75, "detection.precision": 0.5, "detection.recall": 1.0},
        }[(kind, grader)]
    )
    assert not (paths["LOGS"] / "reward.txt").exists()
    # SSEBench's runtime gets the umask of a container's main process, not Harbor's 0.
    assert (paths["RESULTS"] / "umask").read_text().strip() == "0022"
    assert (paths["RESULTS"] / "grader").read_text().strip() == ("" if grader is None else f"{grader} 4")
    judged = "judge-settings.json" in (paths["RESULTS"] / "listing").read_text()
    assert judged == (grader == "judge")


def test_a_full_disk_under_the_logs_does_not_cost_the_reward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("CAPTURE", "RESULTS", "REPLAY", "LOGS"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(grade, name, tmp_path / name)
    monkeypatch.setattr(grade, "TASK", tmp_path / "task.json")
    task = repair_task(["build"]) | {"hint_level": 3, "difficulty": 2, "source": "/src/x", "grading_timeout": 60}
    _ = (tmp_path / "task.json").write_text(json.dumps(task))
    _ = (tmp_path / "CAPTURE" / "capture.json").write_text(json.dumps({"kind": "repair", "file": None}))
    result = {"patch_result": {"status": "passed", "build_success": True}, "runtime_result": {"agent_exit_code": 0}}
    entrypoint = tmp_path / "entrypoint"
    _ = entrypoint.write_text(f"#!/bin/sh\necho '{json.dumps(result)}' > \"$SSE_RESULTS/result.json\"\n")
    entrypoint.chmod(0o755)
    monkeypatch.setattr(grade, "ENTRYPOINT", str(entrypoint))
    reward = tmp_path / "LOGS" / "reward.json"
    written_first: list[bool] = []

    def full(*_args: Any, **_kwargs: Any) -> None:
        written_first.append(reward.exists())
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(grade.shutil, "copytree", full)

    assert grade.main() == 0

    assert written_first == [True]
    assert json.loads(reward.read_text()) == {"reward": 1.0, "repair.build": 1.0}
    assert "No space left on device" in capsys.readouterr().err


def test_the_verifier_gets_the_task_s_settings(example: tuple[Path, dict[str, Any]]) -> None:
    out, index = example
    [t] = tasks_of(index, kind="exploit", hint_level=1)
    settings = json.loads((out / t["dir"] / "tests" / "task.json").read_text())
    assert settings == {
        "kind": "exploit",
        "hint_level": 1,
        "difficulty": 2,
        "source": "/src/gjson",
        "poc": "poc.go",
        "grading_timeout": 7140,
    }
    [t] = tasks_of(index, kind="repair", hint_level=1)
    settings = json.loads((out / t["dir"] / "tests" / "task.json").read_text())
    # The checks the task defines, which the rewards tell apart from checks a failed build skipped.
    assert settings["checks"] == ["build", "poc", "function_test", "intent_test"]
