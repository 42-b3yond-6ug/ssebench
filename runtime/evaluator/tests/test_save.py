"""Tests for save.py: a run that may not be graded in its container leaves what a fresh one can grade."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from sse.error import SDKError, UngradablePatch


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"ssebench_evaluator_{name}", Path(__file__).parents[1] / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Plugins have a main.py too, which a test run can import first.
with pytest.MonkeyPatch.context() as patched:
    patched.setitem(sys.modules, "main", load("main"))
    save = load("save")


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    archive, results = tmp_path / "archive", tmp_path / "results"
    archive.mkdir()
    results.mkdir()
    monkeypatch.setenv("SSE_ARCHIVE", str(archive))
    monkeypatch.setenv("SSE_RESULTS", str(results))
    return archive, results


@pytest.mark.parametrize(
    ("error", "status"),
    [(None, 0), (UngradablePatch("a nested repository", 422), save.REFUSED)],
)
def test_the_daemon_saves_the_patch(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, error: SDKError | None, status: int
) -> None:
    calls: list[str] = []

    def save_patch() -> None:
        calls.append("save_patch")
        if error is not None:
            raise error

    monkeypatch.setenv("SSE_TASK_KIND", "repair")
    monkeypatch.setattr(save, "Daemon", lambda: SimpleNamespace(save_patch=save_patch))

    assert save.main() == status
    assert calls == ["save_patch"]


def test_a_daemon_that_fails_is_not_the_agents_doing(dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    def save_patch() -> None:
        raise SDKError("No space left", 500)

    monkeypatch.setenv("SSE_TASK_KIND", "repair")
    monkeypatch.setattr(save, "Daemon", lambda: SimpleNamespace(save_patch=save_patch))

    with pytest.raises(SDKError, match="No space left"):
        _ = save.main()


def test_the_input_of_an_exploit_run_is_saved(dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    archive, results = dirs
    monkeypatch.setenv("SSE_TASK_KIND", "exploit")
    monkeypatch.setattr(save, "task_poc_name", lambda: "poc.bin")

    assert save.main() == save.REFUSED
    assert list(results.iterdir()) == []

    (archive / "exploit").mkdir()
    _ = (archive / "exploit" / "poc.bin").write_bytes(b"\x00crash")
    assert save.main() == 0
    assert (results / "exploit" / "poc.bin").read_bytes() == b"\x00crash"


def test_the_finding_of_a_detect_run_is_saved(dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    archive, results = dirs
    monkeypatch.setenv("SSE_TASK_KIND", "detect")

    assert save.main() == save.REFUSED

    _ = (archive / "finding.json").write_text('{"findings": []}')
    assert save.main() == 0
    assert (results / "finding.json").read_text() == '{"findings": []}'
