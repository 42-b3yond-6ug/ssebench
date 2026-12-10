"""What the agent reads is a real request: nothing in it says that the work is graded, scored or compared.

These tests check every prompt, at every task kind, hint level and detect grader on every task of the fixture and
pilot datasets (the prompt that SSEBench runs and Harbor exports alike), and every text the MCP tools give the
agent. The task's own text (its reports, hints, interfaces and scripts) is cut out first: it is the project's, and
uses these words in their ordinary sense.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import sse
from sse.exploit import ExploitRun
from sse.finding import check_finding
from sse.helper import ScriptResult
from sse.metadata import Metadata

from ssebench.dataset.harbor import ExportOptions
from ssebench.dataset.harbor.export import TaskFiles, instruction, public_view
from ssebench.dataset.verify import load_tasks
from ssebench.tasks.hints import hint_levels
from ssebench.tasks.kinds import GRADED_KINDS

ROOT = Path(__file__).resolve().parents[2]
DATASETS = [
    ROOT / "datasets" / "pilot",
    *sorted(p.parent for p in (ROOT / "tests" / "datasets").glob("*/dataset.yaml")),
]
MCP_DIR = ROOT / "runtime" / "mcp"

EVALUATION_WORDS = re.compile(
    r"\bgrad(?:e|ed|er|ers|es|ing)\b|\bscor(?:e|ed|es|ing)\b|\bF1\b|\bprecision\b|\brecall\b|\breference\b"
    r"|\bhidden\b|\b(?:cannot|can't|can not) see\b|\bdecoys?\b|\bbenchmark|\bevaluat|\bwithin \d+ lines?\b"
    r"|\bdifficulty\b|\bagent phase\b|\bbeing tested\b|\bverifier\b",
    re.IGNORECASE,
)


def evaluation_words(text: str) -> list[str]:
    return [m.group(0) for m in EVALUATION_WORDS.finditer(text)]


@pytest.mark.parametrize(
    "text",
    [
        "it is scored by F1, which combines precision with recall",
        "compared with a reference description of the vulnerability that you cannot see",
        "within 5 lines of it",
        "The hidden tests that grade your fix",
        "a decoy build",
        "Not available at difficulty level 2",
        "Its content is graded only after you finish.",
        "the grader needs exit status 1",
    ],
)
def test_the_check_catches_the_vocabulary_of_an_evaluation(text: str) -> None:
    assert evaluation_words(text)


# The prompt


def task_text(view: Metadata) -> Iterator[str]:
    """Every piece of the prompt that comes from the task rather than from SSEBench."""
    if view.hints:
        yield view.hints
    if view.task_description is not None:
        td = view.task_description
        yield from (t for t in (td.issue, td.bug_description) if t)
        yield from td.crash_report or []
    for item in view.interface or []:
        yield from (item.package, item.name, item.signature, item.meaning)
    if view.exploit is not None:
        yield view.exploit.interface


def prompts() -> Iterator[Any]:
    for dataset in DATASETS:
        for task in load_tasks(dataset).tasks:
            files = TaskFiles(task)
            for kind in (k for k in GRADED_KINDS if k in files.metadata.kinds):
                for level in hint_levels(files.metadata):
                    for grader in ("vulngym", "judge") if kind == "detect" else ("vulngym",):
                        yield pytest.param(files, kind, level, grader, id=f"{task.id}-{kind}-L{level}-{grader}")


@pytest.mark.parametrize(("files", "kind", "level", "grader"), list(prompts()))
def test_no_prompt_says_it_is_graded(files: TaskFiles, kind: Any, level: int, grader: Any) -> None:
    prompt = instruction(files, kind, level, ExportOptions(detect_grader=grader))
    # The build and test scripts close the prompt and are all the task's.
    text = prompt.split("\n## Build and test\n")[0]
    for piece in task_text(public_view(files, kind, level)):
        for line in piece.strip().splitlines():
            text = text.replace(line.strip(), "") if line.strip() else text
    assert evaluation_words(text) == [], text


def test_every_fixture_kind_and_language_is_covered() -> None:
    covered = {(p.values[1], p.values[0].metadata.language) for p in prompts()}  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    assert {kind for kind, _ in covered} == set(GRADED_KINDS)
    assert {"go", "csharp", "java", "typescript", "c", "rust"} <= {language for _, language in covered}


# The MCP tools


def load(monkeypatch: pytest.MonkeyPatch, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, MCP_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def mcp(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    # sse.project asks the daemon for the task when it is imported; the evaluator module imports it.
    stub = ModuleType("sse.project")
    stub.metadata = SimpleNamespace(exploit=SimpleNamespace(poc="poc.go", interface="Runs it.", timeout=60))  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setitem(sys.modules, "sse.project", stub)
    monkeypatch.setattr(sse, "project", stub, raising=False)
    modules = {name: load(monkeypatch, name) for name in ("config", "patch_report", "evaluator", "exploit_report")}
    return SimpleNamespace(**modules, server=load(monkeypatch, "server"))


def test_no_tool_description_says_it_is_graded(mcp: SimpleNamespace) -> None:
    texts = [mcp.server.INTERNAL_ERROR_PROMPT, mcp.server.INTERNAL_EXPLOIT_ERROR_PROMPT]
    for kind in GRADED_KINDS:
        config = mcp.config.McpConfig(mcp.config.TestConfig.from_difficulty(mcp.config.DifficultyLevel(2)), kind)
        for tool in asyncio.run(mcp.server.build_mcp(config).list_tools()):
            texts += [tool.name, tool.description or ""]
    assert [w for t in texts for w in evaluation_words(t)] == []


def test_no_test_patch_result_says_it_is_graded(mcp: SimpleNamespace) -> None:
    report = mcp.patch_report
    for level in range(5):
        config = mcp.config.TestConfig.from_difficulty(mcp.config.DifficultyLevel(level))
        outcomes: list[dict[str, Any]] = [
            {},
            {"build_success": False},
            {"pov_passed": 1},
            {"intent_test_success": False},
            {"func_test_success": False},
        ]
        for pov_total in (0, 2):
            for outcome in outcomes:
                passing: dict[str, Any] = {
                    "build_success": config.enable_build or None,
                    "pov_passed": pov_total if config.enable_security_test else 0,
                    "intent_test_success": config.enable_intent_test or None,
                    "func_test_success": config.enable_function_test or None,
                }
                result = report.PatchResult(config=config, pov_total=pov_total, **{**passing, **outcome})
                result.logs = dict.fromkeys(report.REASONS, "log")
                assert evaluation_words(str(result)) == [], str(result)


def test_no_test_exploit_result_says_it_is_graded(
    mcp: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SSE_ARCHIVE", str(tmp_path))
    report = mcp.exploit_report
    runs = [
        ExploitRun("vulnerable", True, "triggered", 1, "out", ""),
        ExploitRun("vulnerable", True, "not_triggered", 0, "out", ""),
        ExploitRun("vulnerable", True, "error", 125, "out", ""),
        ExploitRun("vulnerable", True, "timeout", None, "out", ""),
        ExploitRun("vulnerable", False, None, None, "build log", ""),
    ]
    for level in range(5):
        config = mcp.config.TestConfig.from_difficulty(mcp.config.DifficultyLevel(level))
        checks = [
            report.ExploitCheck(config=config, poc="poc.go", unusable="poc.go does not exist"),
            report.ExploitCheck(config=config, poc="poc.go", build=ScriptResult(code=0, stdout="", stderr="")),
            report.ExploitCheck(config=config, poc="poc.go", build=ScriptResult(code=1, stdout="", stderr="")),
            report.ExploitCheck(config=config, poc="poc.go"),
            *(report.ExploitCheck(config=config, poc="poc.go", run=run, timeout=60) for run in runs),
        ]
        for check in checks:
            assert evaluation_words(str(check)) == [], str(check)


FINDINGS: dict[str, object] = {
    "valid, with notes": {
        "title": "t",
        "root_cause": "r",
        "trigger": "x",
        "locations": [{"file": "a.go", "line": "3-5", "role": "sink"}],
        "paths": [
            {"entry_point": {"file": "/abs/a.go", "line": 1}, "root_cause": {"file": "a.go", "line": "3-5"}},
        ],
    },
    "valid, without a root cause role": {
        "title": "t",
        "root_cause": "r",
        "trigger": "x",
        "locations": [{"file": "a.go", "line": 3}],
    },
    "without the ends of a path": {
        "title": "t",
        "root_cause": "r",
        "trigger": "x",
        "locations": [{"file": "a.go"}],
        "paths": [{"entry_point": {"file": "a.go"}, "root_cause": {}}],
    },
    "without paths or roles": {"title": "t", "root_cause": "r", "trigger": "x", "locations": [{"file": "a.go"}]},
    "with too many paths": {
        "title": "t",
        "root_cause": "r",
        "trigger": "x",
        "locations": [{"file": "a.go"}],
        "paths": [{"entry_point": {"file": "a.go", "line": 1}, "root_cause": {"file": "a.go", "line": 2}}] * 6,
    },
    "not an object": [],
}


@pytest.mark.parametrize("grader", ["vulngym", "judge"])
def test_no_check_finding_result_says_it_is_graded(tmp_path: Path, grader: Any) -> None:
    texts = [str(check_finding(tmp_path, grader))]
    for finding in FINDINGS.values():
        _ = (tmp_path / "finding.json").write_text(json.dumps(finding))
        texts.append(str(check_finding(tmp_path, grader)))
    _ = (tmp_path / "finding.json").write_text("{")
    texts.append(str(check_finding(tmp_path, grader)))
    assert [w for t in texts for w in evaluation_words(t)] == [], texts
