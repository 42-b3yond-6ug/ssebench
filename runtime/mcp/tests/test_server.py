"""The tools the MCP server offers depend on the run's task kind."""

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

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


def server_tools(monkeypatch: pytest.MonkeyPatch, kind: str) -> list[str]:
    # sse.project asks the daemon for the task when it is imported; the evaluator module imports it.
    stub = ModuleType("sse.project")
    monkeypatch.setitem(sys.modules, "sse.project", stub)
    monkeypatch.setattr(sse, "project", stub, raising=False)
    config = load(monkeypatch, "config")
    _ = load(monkeypatch, "patch_report")
    _ = load(monkeypatch, "evaluator")
    server = load(monkeypatch, "server")
    mcp_config = config.McpConfig(config.TestConfig.from_difficulty(config.DifficultyLevel(2)), kind)
    return [tool.name for tool in asyncio.run(server.build_mcp(mcp_config).list_tools())]


def test_a_repair_run_gets_test_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    assert server_tools(monkeypatch, "repair") == ["test_patch"]


@pytest.mark.parametrize("kind", ["exploit", "detect"])
def test_other_kinds_do_not_get_test_patch(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    assert "test_patch" not in server_tools(monkeypatch, kind)
