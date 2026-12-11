"""The tools the MCP server offers depend on the run's task kind."""

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import sse

MCP_DIR = Path(__file__).parents[1]


def load(monkeypatch: pytest.MonkeyPatch, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, MCP_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


EXPLOIT = SimpleNamespace(poc="poc.go", interface="Runs it.", timeout=60)


def offered_tools(monkeypatch: pytest.MonkeyPatch, kind: str, level: int = 2, exploit: object = EXPLOIT) -> list[Any]:
    # sse.project asks the daemon for the task when it is imported; the evaluator module imports it.
    stub = ModuleType("sse.project")
    stub.metadata = SimpleNamespace(exploit=exploit)  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setitem(sys.modules, "sse.project", stub)
    monkeypatch.setattr(sse, "project", stub, raising=False)
    config = load(monkeypatch, "config")
    _ = load(monkeypatch, "patch_report")
    _ = load(monkeypatch, "evaluator")
    _ = load(monkeypatch, "exploit_report")
    server = load(monkeypatch, "server")
    mcp_config = config.McpConfig(config.TestConfig.from_difficulty(config.DifficultyLevel(level)), kind)
    return list(asyncio.run(server.build_mcp(mcp_config).list_tools()))


def server_tools(monkeypatch: pytest.MonkeyPatch, kind: str, exploit: object = EXPLOIT) -> list[str]:
    return [tool.name for tool in offered_tools(monkeypatch, kind, exploit=exploit)]


def test_a_repair_run_gets_test_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    assert server_tools(monkeypatch, "repair") == ["test_patch"]


def test_a_detect_run_gets_check_finding_only(monkeypatch: pytest.MonkeyPatch) -> None:
    assert server_tools(monkeypatch, "detect", exploit=None) == ["check_finding"]


def test_a_detect_run_of_a_task_with_exploit_also_gets_test_exploit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert server_tools(monkeypatch, "detect") == ["check_finding", "test_exploit"]


@pytest.mark.parametrize("level", range(5))
@pytest.mark.parametrize("kind", ["repair", "exploit", "detect"])
def test_every_tool_says_what_it_does(monkeypatch: pytest.MonkeyPatch, kind: str, level: int) -> None:
    tools = offered_tools(monkeypatch, kind, level)
    assert tools
    for tool in tools:
        assert (tool.description or "").strip(), tool.name


# What test_patch runs after the build at each difficulty level, in the words of its description.
AFTER_BUILD = {
    "proofs of concept": {0, 1},
    "tests of the behavior the project expects": {0},
    "the project's tests": {0, 1, 2},
}


@pytest.mark.parametrize("level", range(5))
def test_test_patch_names_the_checks_it_runs(monkeypatch: pytest.MonkeyPatch, level: int) -> None:
    [tool] = offered_tools(monkeypatch, "repair", level)
    description = tool.description
    assert ("builds the project from a copy of the tree" in description) == (level <= 3)
    for words, levels in AFTER_BUILD.items():
        assert (words in description) == (level in levels), (level, words)
    # The intent tests include the project's tests, so those run on their own only when the intent tests fail.
    assert ("the project's tests alone if that run fails" in description) == (level == 0)
    if level == 4:
        assert "no checks to run" in description


def test_check_finding_validates_the_archive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _ = server_tools(monkeypatch, "detect")
    server = sys.modules["server"]
    config = sys.modules["config"]
    mcp = server.build_mcp(config.McpConfig(config.TestConfig.from_difficulty(config.DifficultyLevel(4)), "detect"))
    monkeypatch.setenv("SSE_ARCHIVE", str(tmp_path))

    def call() -> str:
        result = asyncio.run(mcp.call_tool("check_finding", {}))
        return "".join(getattr(block, "text", "") for block in result.content)

    assert call().startswith("The finding is not valid: there is no")
    _ = (tmp_path / "finding.json").write_text(
        '{"title": "t", "root_cause": "r", "trigger": "x", "locations": [{"file": "a.go", "role": "root_cause"}]}'
    )
    assert call().startswith("The finding is not valid: no location has the role entry_point")
    _ = (tmp_path / "finding.json").write_text(
        '{"title": "t", "root_cause": "r", "trigger": "x", "locations": [{"file": "a.go", "line": 9, "role": '
        '"root_cause"}, {"file": "b.go", "line": 3, "role": "entry_point"}]}'
    )
    assert call() == "The finding is valid: it meets the required format. This check does not review its content."


def test_check_finding_follows_the_judge_grader(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _ = server_tools(monkeypatch, "detect")
    server = sys.modules["server"]
    config = sys.modules["config"]
    test_config = config.TestConfig.from_difficulty(config.DifficultyLevel(4))
    mcp = server.build_mcp(config.McpConfig(test_config, "detect", "judge"))
    monkeypatch.setenv("SSE_ARCHIVE", str(tmp_path))
    _ = (tmp_path / "finding.json").write_text(
        '{"title": "t", "root_cause": "r", "trigger": "x", "locations": [{"file": "a.go", "role": "root_cause"}]}'
    )
    result = asyncio.run(mcp.call_tool("check_finding", {}))
    text = "".join(getattr(block, "text", "") for block in result.content)
    assert text == "The finding is valid: it meets the required format. This check does not review its content."


@pytest.mark.parametrize("kind", ["exploit", "detect"])
def test_other_kinds_do_not_get_test_patch(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    assert "test_patch" not in server_tools(monkeypatch, kind)


def test_an_exploit_run_gets_test_exploit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert server_tools(monkeypatch, "exploit") == ["test_exploit"]


def test_a_detect_run_gets_test_exploit_when_the_task_declares_exploit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "test_exploit" in server_tools(monkeypatch, "detect")
    assert "test_exploit" not in server_tools(monkeypatch, "detect", exploit=None)


def test_a_repair_run_never_gets_test_exploit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "test_exploit" not in server_tools(monkeypatch, "repair")
