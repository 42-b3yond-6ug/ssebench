"""The source archive keeps the agent's tree and leaves installed Node packages out."""

import importlib.util
import sys
import tarfile
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


def load_archive() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "ssebench_evaluator_archive", Path(__file__).parents[1] / "archive.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_node_modules_are_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "src"
    # sse.project asks the daemon for the task when it is imported.
    monkeypatch.setitem(sys.modules, "sse.project", SimpleNamespace(metadata=SimpleNamespace(source=str(source))))
    archive = load_archive()
    for path in ("src/index.ts", "node_modules/dep/index.js", "packages/a/node_modules/b/x.js", "packages/a/a.ts"):
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (source / path).write_text("x\n")
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setenv("SSE_RESULTS", str(results))

    archive.backup_src()

    with tarfile.open(results / "source.tar.gz") as tar:
        files = sorted(m.name for m in tar.getmembers() if m.isfile())
    assert files == ["./packages/a/a.ts", "./src/index.ts"]
