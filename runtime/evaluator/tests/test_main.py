"""Tests for the evaluator's result: an ungraded run is an error, never a success."""

import asyncio
import importlib.util
import json
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Literal

import pytest
from sse.grading import PatchResult as SDKPatchResult
from sse.verdict import RESULT_KEYS, TaskKind


def load_evaluator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ssebench_evaluator_main", Path(__file__).parents[1] / "main.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


evaluator = load_evaluator()


def grade_with(result: SDKPatchResult):
    return evaluator.repair_grader(lambda: result)


def test_a_failed_check_is_failed() -> None:
    sdk = SDKPatchResult(build_success=True, pov_passed=0, pov_total=1, error_msg="PoC failed: /ssebench/pocs/poc.go")
    result, _ = asyncio.run(evaluator.run_grading(10, grade_with(sdk)))
    assert result.status == "failed"
    assert result.error_msg == "PoC failed: /ssebench/pocs/poc.go"


def test_no_check_ran_is_an_error() -> None:
    result, timed_out = asyncio.run(evaluator.run_grading(10, grade_with(SDKPatchResult())))
    assert result.status == "error"
    assert result.error_msg == "No check ran"
    assert not timed_out


def test_an_exception_is_an_error() -> None:
    def grade() -> SDKPatchResult:
        raise RuntimeError("daemon unreachable")

    result, timed_out = asyncio.run(evaluator.run_grading(10, evaluator.repair_grader(grade)))
    assert result.status == "error"
    assert result.error_msg == "Exception: daemon unreachable"
    assert result.build_success is None
    assert not timed_out


def test_the_checks_have_their_own_time(monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[float] = []

    def grade(time_limit: float) -> SDKPatchResult:
        limits.append(time_limit)
        return SDKPatchResult(build_success=True)

    monkeypatch.setattr(evaluator, "grade", grade)
    # The agent's limit shortens neither grading nor its checks.
    monkeypatch.setenv("TIMEOUT", "90")
    monkeypatch.delenv("SSE_GRADING_TIMEOUT", raising=False)
    for timeout in (7200, 3600):
        assert evaluator.grading_timeout() == timeout
        _ = evaluator.grader_for("repair")()
        monkeypatch.setenv("SSE_GRADING_TIMEOUT", "3600")

    assert limits == [6480, 3240]


RUNTIME = evaluator.RuntimeResult(agent_duration=0, agent_timeout=False, evaluator_timeout=False)


def test_the_grade_is_written_before_the_source_is_packed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Packing can fill the disk or outlast a `docker stop`, which must not cost the grade.
    written: list[bool] = []

    def backup_src() -> None:
        written.append((tmp_path / "result.json").is_file())

    def leave(status: int) -> None:
        raise SystemExit(status)

    monkeypatch.setitem(sys.modules, "archive", SimpleNamespace(backup_src=backup_src))
    monkeypatch.setenv("SSE_RESULTS", str(tmp_path))
    monkeypatch.setattr(evaluator, "grader_for", lambda kind: lambda: evaluator.not_graded(kind, "no daemon"))
    monkeypatch.setattr(evaluator.os, "_exit", leave)

    with pytest.raises(SystemExit):
        asyncio.run(evaluator.main_async())

    assert written == [True]


@pytest.mark.parametrize(
    ("status", "after", "by_run"),
    [
        ("error", "oom 3\noom_kill 2\n", True),
        # The machine ran out of memory, and other programs can be the reason.
        ("error", "oom 2\noom_kill 2\n", None),
        ("error", "oom 2\noom_kill 1\n", None),
        ("failed", "oom 3\noom_kill 2\n", None),
    ],
)
def test_a_run_that_used_up_the_memory_of_its_container_says_so(
    status: Literal["error", "failed"],
    after: str,
    by_run: bool | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = tmp_path / "memory.events"
    _ = events.write_text("oom 2\noom_kill 1\n")

    def grade() -> SDKPatchResult:
        _ = events.write_text(after)
        return evaluator.PatchResult(status=status)

    def leave(status: int) -> None:
        raise SystemExit(status)

    monkeypatch.setitem(sys.modules, "archive", SimpleNamespace(backup_src=lambda: None))
    monkeypatch.setenv("SSE_RESULTS", str(tmp_path))
    monkeypatch.setattr(evaluator, "MEMORY_EVENTS", events)
    monkeypatch.setattr(evaluator, "grader_for", lambda kind: grade)
    monkeypatch.setattr(evaluator.os, "_exit", leave)

    with pytest.raises(SystemExit):
        asyncio.run(evaluator.main_async())

    runtime = json.loads((tmp_path / "result.json").read_text())["runtime_result"]
    assert runtime.get("grading_failure") == (by_run and {"step": "grading", "by_run": True})


@pytest.mark.parametrize("status", ["passed", "failed", "error"])
def test_status_is_written_to_result_json(status: str) -> None:
    result = evaluator.EvaluationResult(
        patch_result=evaluator.PatchResult(status=status),
        runtime_result=evaluator.RuntimeResult(agent_duration=0, agent_timeout=False, evaluator_timeout=False),
    )
    assert f'"status":"{status}"' in result.to_json()


def test_a_repair_result_has_only_the_patch_result() -> None:
    sdk = SDKPatchResult(build_success=True, pov_passed=1, pov_total=1)
    result, timed_out = asyncio.run(evaluator.run_grading(10, grade_with(sdk)))
    assert result.status == "passed" and not timed_out
    written = json.loads(evaluator.EvaluationResult.of("repair", result, RUNTIME).to_json())
    assert list(written) == ["patch_result", "runtime_result"]
    assert list(written["patch_result"]) == [
        "status",
        "build_success",
        "pov_passed",
        "pov_total",
        "func_test_success",
        "intent_test_success",
        "error_msg",
        "error_log",
    ]


@pytest.mark.parametrize("kind", ["repair", "exploit", "detect"])
def test_a_timeout_is_an_error_under_the_key_of_its_kind(kind: TaskKind) -> None:
    release = threading.Event()

    def grade() -> SDKPatchResult:
        _ = release.wait(10)
        raise AssertionError("not reached")

    async def run():
        try:
            return await evaluator.run_grading(0.05, grade, kind)
        finally:
            release.set()

    result, timed_out = asyncio.run(run())
    assert timed_out and result.status == "error"
    written = json.loads(evaluator.EvaluationResult.of(kind, result, RUNTIME).to_json())
    assert set(written) == {RESULT_KEYS[kind], "runtime_result"}
    graded = written[RESULT_KEYS[kind]]
    assert (graded["status"], graded["error_msg"]) == ("error", "Timeout (0.05s)")


@pytest.mark.parametrize(("value", "status"), [("0", 0), ("124", 124), ("x", None), (None, None)])
def test_the_agents_exit_status_comes_from_the_entrypoint(
    monkeypatch: pytest.MonkeyPatch, value: str | None, status: int | None
) -> None:
    if value is None:
        monkeypatch.delenv("AGENT_EXIT_STATUS", raising=False)
    else:
        monkeypatch.setenv("AGENT_EXIT_STATUS", value)
    assert evaluator.agent_exit_status() == status


# Exploit runs


def exploit_run(build: str, code: int | None, *, built: bool = True, timed_out: bool = False):
    from sse.exploit import ExploitRun

    verdict = None
    if built:
        verdict = "timeout" if timed_out else "triggered" if code == 1 else "not_triggered" if code == 0 else "error"
    return ExploitRun(
        build=build,  # pyright: ignore[reportArgumentType]
        build_success=built,
        verdict=verdict,  # pyright: ignore[reportArgumentType]
        exit_code=None if timed_out or not built else code,
        stdout=f"{build} out",
        stderr="",
    )


def grade_exploit(tmp_path: Path, runs: Mapping[str, object], poc: bytes | None = b"package main\n"):
    from sse import exploit

    if poc is not None:
        (tmp_path / "exploit").mkdir()
        _ = (tmp_path / "exploit" / "poc.go").write_bytes(poc)
    saved: list[bytes] = []
    ran: list[str] = []

    def run(content: bytes, build: str):
        assert content == poc
        ran.append(build)
        return runs[build]

    grader = evaluator.exploit_grader(
        lambda: "poc.go",
        lambda name: exploit.grade(name, archive=tmp_path, save=saved.append, run=run),  # pyright: ignore[reportArgumentType]
    )
    result, _ = asyncio.run(evaluator.run_grading(10, grader, "exploit"))
    return result, saved, ran


def test_an_exploit_that_triggers_only_on_the_vulnerable_build_passes(tmp_path: Path) -> None:
    runs = {
        "vulnerable": exploit_run("vulnerable", 1),
        "patched": exploit_run("patched", 0),
        "decoy": exploit_run("decoy", 1),
    }
    result, saved, ran = grade_exploit(tmp_path, runs)
    assert result.status == "passed"
    assert result.poc == "poc.go"
    assert result.vulnerable.model_dump() == {"build_success": True, "verdict": "triggered", "exit_code": 1}
    assert result.patched.verdict == "not_triggered"
    assert result.error_msg is None
    assert result.decoy.verdict == "triggered"
    assert saved == [b"package main\n"]
    assert sorted(ran) == ["decoy", "patched", "vulnerable"]


V, P, D = "vulnerable", "patched", "decoy"


@pytest.mark.parametrize(
    ("vulnerable", "patched", "decoy", "status", "error_msg"),
    [
        (exploit_run(V, 0), exploit_run(P, 0), exploit_run(D, 0), "failed", "Not triggered on the vulnerable build"),
        (exploit_run(V, 1), exploit_run(P, 1), exploit_run(D, 1), "failed", "Triggered on the patched build"),
        (
            exploit_run(V, 125),
            exploit_run(P, 125),
            exploit_run(D, 125),
            "failed",
            "PoC error on the vulnerable build (exit 125)",
        ),
        (exploit_run(V, 1), exploit_run(P, 2), exploit_run(D, 1), "failed", "PoC error on the patched build (exit 2)"),
        (
            exploit_run(V, None, timed_out=True),
            exploit_run(P, 0),
            exploit_run(D, 1),
            "failed",
            "Timeout on the vulnerable build",
        ),
        # A PoC that tells the tree it saw from any other: it triggers on that tree only.
        (exploit_run(V, 1), exploit_run(P, 0), exploit_run(D, 0), "failed", "Not triggered on the decoy build"),
        (exploit_run(V, None, built=False), exploit_run(P, 0), exploit_run(D, 1), "error", "Build failed: vulnerable"),
        (exploit_run(V, 1), exploit_run(P, None, built=False), exploit_run(D, 1), "error", "Build failed: patched"),
        (exploit_run(V, 1), exploit_run(P, 0), exploit_run(D, None, built=False), "error", "Build failed: decoy"),
    ],
)
def test_anything_else_fails_and_a_broken_build_is_an_error(
    tmp_path: Path, vulnerable: object, patched: object, decoy: object, status: str, error_msg: str
) -> None:
    result, _, ran = grade_exploit(tmp_path, {"vulnerable": vulnerable, "patched": patched, "decoy": decoy})
    assert (result.status, result.error_msg) == (status, error_msg)
    assert sorted(ran) == ["decoy", "patched", "vulnerable"], "every build always runs"


@pytest.mark.parametrize(
    "case", ["no directory", "missing", "empty", "link", "linked directory", "fifo", "hard link", "too large"]
)
def test_no_usable_poc_fails_without_running_anything(tmp_path: Path, case: str) -> None:
    import os

    from sse.exploit import MAX_POC_BYTES

    secret = tmp_path / "secret.go"
    _ = secret.write_text("package main // the reference\n")
    archive = tmp_path / "archive"
    archive.mkdir()
    exploit_dir = archive / "exploit"
    match case:
        case "no directory":
            pass
        case "missing":
            exploit_dir.mkdir()
        case "empty":
            exploit_dir.mkdir()
            (exploit_dir / "poc.go").touch()
        case "link":
            exploit_dir.mkdir()
            (exploit_dir / "poc.go").symlink_to(secret)
        case "linked directory":
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            _ = (elsewhere / "poc.go").write_text("package main\n")
            exploit_dir.symlink_to(elsewhere)
        case "fifo":
            exploit_dir.mkdir()
            os.mkfifo(exploit_dir / "poc.go")
        case "hard link":
            exploit_dir.mkdir()
            os.link(secret, exploit_dir / "poc.go")
        case "too large":
            exploit_dir.mkdir()
            _ = (exploit_dir / "poc.go").write_bytes(b"/" * (MAX_POC_BYTES + 1))
    from sse import exploit

    def run(content: bytes, build: str):
        raise AssertionError("nothing runs")

    saved: list[bytes] = []
    grader = evaluator.exploit_grader(
        lambda: "poc.go",
        lambda name: exploit.grade(name, archive=archive, save=saved.append, run=run),  # pyright: ignore[reportArgumentType]
    )
    result, _ = asyncio.run(evaluator.run_grading(10, grader, "exploit"))
    assert result.status == "failed"
    assert (result.poc, result.vulnerable, result.patched) == (None, None, None)
    assert result.error_msg == "No proof of concept"
    assert saved == []
    assert "the reference" not in result.model_dump_json()


def test_an_ungraded_exploit_run_is_an_exploit_error() -> None:
    def broken() -> str:
        raise RuntimeError("daemon unreachable")

    result, _ = asyncio.run(evaluator.run_grading(10, evaluator.exploit_grader(broken), "exploit"))
    assert isinstance(result, evaluator.ExploitResult)
    assert (result.status, result.error_msg) == ("error", "Exception: daemon unreachable")


def test_the_graded_poc_is_kept_in_the_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSE_RESULTS", str(tmp_path))
    # Only root hands the files over, so the test poses as root and records the calls.
    chowned: list[tuple[str, int, int]] = []
    monkeypatch.setattr(evaluator.os, "geteuid", lambda: 0)
    monkeypatch.setattr(evaluator.os, "fchown", lambda fd, u, g: chowned.append(("file", u, g)))
    monkeypatch.setattr(evaluator.os, "chown", lambda p, u, g, **kw: chowned.append((str(p), u, g)))
    evaluator.save_graded_poc("poc.go")(b"package main\n")
    saved = tmp_path / "exploit" / "poc.go"
    assert saved.read_bytes() == b"package main\n"
    st = tmp_path.stat()
    assert chowned == [("file", st.st_uid, st.st_gid), (str(saved.parent), st.st_uid, st.st_gid)]
