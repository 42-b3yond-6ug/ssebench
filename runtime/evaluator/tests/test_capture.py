"""Tests for capture.py: what the grader of a Harbor task hands the verifier is what the evaluator would grade."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from sse.error import SDKError, UngradablePatch
from sse.exploit import MAX_POC_BYTES


def load_capture() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "ssebench_evaluator_capture", Path(__file__).parents[1] / "capture.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


capture = load_capture()


class FakeDaemon:
    """The admin socket's `prepare_grading`: writes the agent's diff to final.patch."""

    def __init__(self, results: Path, patch: bytes):
        self.results = results
        self.patch = patch
        self.calls = 0

    def prepare_grading(self) -> None:
        self.calls += 1
        _ = (self.results / "final.patch").write_bytes(self.patch)


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    out, archive, results = tmp_path / "out", tmp_path / "archive", tmp_path / "results"
    for d in (out, archive, results):
        d.mkdir()
    return out, archive, results


def record(out: Path) -> dict[str, object]:
    return json.loads((out / "capture.json").read_text())


def test_repair_captures_the_patch_the_daemon_prepared(
    dirs: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    out, archive, results = dirs
    monkeypatch.setenv("SSE_TASK_KIND", "repair")
    daemon = FakeDaemon(results, b"diff --git a/x b/x\n")

    _ = capture.capture(out, archive=archive, results=results, admin=daemon)

    assert daemon.calls == 1
    assert (out / "patch.diff").read_bytes() == b"diff --git a/x b/x\n"
    assert record(out) == {"kind": "repair", "file": "patch.diff"}


def test_a_tree_without_a_gradable_patch_is_refused(
    dirs: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    out, archive, results = dirs
    monkeypatch.setenv("SSE_TASK_KIND", "repair")

    def answer(error: SDKError) -> SimpleNamespace:
        def prepare_grading() -> None:
            raise error

        return SimpleNamespace(prepare_grading=prepare_grading)

    with pytest.raises(SDKError, match="No space left"):
        _ = capture.capture(out, archive=archive, results=results, admin=answer(SDKError("No space left", 500)))
    assert not (out / "capture.json").exists()

    _ = capture.capture(out, archive=archive, results=results, admin=answer(UngradablePatch("git took too long", 422)))
    assert record(out) == {"kind": "repair", "file": None, "refused": "git took too long"}


def exploit_run(monkeypatch: pytest.MonkeyPatch, poc: str = "poc.go") -> None:
    monkeypatch.setenv("SSE_TASK_KIND", "exploit")
    project = ModuleType("sse.project")
    project.metadata = SimpleNamespace(exploit=SimpleNamespace(poc=poc))  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setitem(sys.modules, "sse.project", project)


def test_exploit_captures_the_poc(dirs: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    out, archive, results = dirs
    exploit_run(monkeypatch)
    (archive / "exploit").mkdir()
    _ = (archive / "exploit" / "poc.go").write_text("package main\n")

    _ = capture.capture(out, archive=archive, results=results)

    assert (out / "exploit" / "poc.go").read_text() == "package main\n"
    assert record(out) == {"kind": "exploit", "file": "exploit/poc.go"}


def test_a_symlinked_poc_is_refused_not_followed(
    dirs: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out, archive, results = dirs
    exploit_run(monkeypatch)
    secret = tmp_path / "secret"
    _ = secret.write_text("hidden")
    (archive / "exploit").mkdir()
    (archive / "exploit" / "poc.go").symlink_to(secret)

    _ = capture.capture(out, archive=archive, results=results)

    assert not (out / "exploit").exists()
    got = record(out)
    assert got["file"] is None and got["refused"]


def test_an_oversized_poc_is_refused(dirs: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    out, archive, results = dirs
    exploit_run(monkeypatch)
    (archive / "exploit").mkdir()
    _ = (archive / "exploit" / "poc.go").write_bytes(b"x" * (MAX_POC_BYTES + 1))

    _ = capture.capture(out, archive=archive, results=results)

    assert record(out)["file"] is None


def test_a_missing_poc_is_recorded_not_an_error(dirs: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    out, archive, results = dirs
    exploit_run(monkeypatch)

    _ = capture.capture(out, archive=archive, results=results)

    got = record(out)
    assert got["file"] is None and got["refused"]


def test_detect_captures_the_finding(dirs: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    out, archive, results = dirs
    monkeypatch.setenv("SSE_TASK_KIND", "detect")
    _ = (archive / "finding.json").write_text('{"summary": "x"}')

    _ = capture.capture(out, archive=archive, results=results)

    assert (out / "finding.json").read_text() == '{"summary": "x"}'
    assert record(out) == {"kind": "detect", "file": "finding.json"}


def test_the_capture_never_writes_through_a_link(
    dirs: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out, archive, results = dirs
    monkeypatch.setenv("SSE_TASK_KIND", "detect")
    _ = (archive / "finding.json").write_text("{}")
    target = tmp_path / "elsewhere"
    (out / "finding.json").symlink_to(target)

    with pytest.raises(OSError):
        _ = capture.capture(out, archive=archive, results=results)
    assert not target.exists()
