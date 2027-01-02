"""The source archive keeps the agent's tree and leaves installed Node packages out."""

import importlib.util
import os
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


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The module, the agent's source tree and the results directory of a run."""
    source, results = tmp_path / "src", tmp_path / "results"
    source.mkdir()
    results.mkdir()
    # sse.project asks the daemon for the task when it is imported.
    monkeypatch.setitem(sys.modules, "sse.project", SimpleNamespace(metadata=SimpleNamespace(source=source)))
    monkeypatch.setenv("SSE_RESULTS", str(results))
    return SimpleNamespace(archive=load_archive(), source=source, results=results)


def test_node_modules_are_left_out(run: SimpleNamespace) -> None:
    for path in ("src/index.ts", "node_modules/dep/index.js", "packages/a/node_modules/b/x.js", "packages/a/a.ts"):
        (run.source / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (run.source / path).write_text("x\n")

    run.archive.backup_src()

    with tarfile.open(run.results / "source.tar.gz") as tar:
        files = sorted(m.name for m in tar.getmembers() if m.isfile())
    assert files == ["./packages/a/a.ts", "./src/index.ts"]


def test_an_archive_that_is_cut_off_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setitem(sys.modules, "sse.project", SimpleNamespace(metadata=SimpleNamespace(source=str(tmp_path))))
    archive = load_archive()
    tar = tmp_path / "bin" / "tar"
    tar.parent.mkdir()
    _ = tar.write_text('#!/bin/sh\necho half > "$2"\necho "tar: No space left on device" >&2\nexit 2\n')
    tar.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tar.parent}{os.pathsep}{os.environ['PATH']}")
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setenv("SSE_RESULTS", str(results))

    archive.backup_src()

    assert list(results.iterdir()) == []
    assert "No space left on device" in caplog.text


def test_a_sparse_file_counts_with_its_holes(run: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    with (run.source / "core.bin").open("wb") as f:
        _ = f.truncate(run.archive.MAX_SOURCE_BYTES + 1)

    run.archive.backup_src()

    assert list(run.results.iterdir()) == []
    assert "did not pack the source: it holds 42949" in caplog.text


def test_an_archive_that_takes_too_long_is_removed(
    run: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(run.archive, "ARCHIVE_SECONDS", 0.3)
    with (run.source / "core.bin").open("wb") as f:
        _ = f.truncate(run.archive.MAX_SOURCE_BYTES - 2**20)

    run.archive.backup_src()

    assert list(run.results.iterdir()) == []
    assert "could not pack the source: it took more than" in caplog.text


def test_an_archive_that_grows_too_large_is_removed(
    run: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(run.archive, "MAX_ARCHIVE_BYTES", 2**20)
    _ = (run.source / "core.bin").write_bytes(os.urandom(2**22))

    run.archive.backup_src()

    assert list(run.results.iterdir()) == []
    assert "could not pack the source" in caplog.text
