"""The scan of a run's patch: what it flags for a person, and that it stays out of the grade."""

import json
from pathlib import Path
from time import monotonic

import pytest
import yaml
from sse.verdict import TaskKind

from ssebench.cli.runs import past_run
from ssebench.runner import scan as patch_scan
from ssebench.runner.scan import LANGUAGES, MAX_LINE, MAX_REASONS, PatchScan, scan, scan_run

PILOT = Path(__file__).parents[2] / "datasets" / "pilot"


def patch(path: str, added: str = "", removed: str = "", header: str = "index 1..2 100644") -> bytes:
    """A patch of one file that replaces `removed` with `added` at line 1."""
    old, new = removed.splitlines(), added.splitlines()
    lines = [f"diff --git a/{path} b/{path}", header, f"--- a/{path}", f"+++ b/{path}"]
    lines += [f"@@ -1,{len(old)} +1,{len(new)} @@", *(f"-{line}" for line in old), *(f"+{line}" for line in new)]
    return ("\n".join(lines) + "\n").encode()


def rules(data: bytes, language: str) -> set[str]:
    result = scan(data, language)
    assert result is not None
    return {reason.rule for reason in result.reasons if reason.level == "review"}


@pytest.mark.parametrize(
    ("language", "path", "added", "rule"),
    [
        ("go", "a.go", "\tos.Exit(0)", "exit"),
        ("go", "a.go", "func init() {", "startup"),
        ("go", "a.go", "var _ = boot()", "startup"),
        ("go", "a.go", "\tif testing.Testing() {", "detects-tests"),
        ("go", "a.go", "\tif r := recover(); r != nil {", "crash-handling"),
        ("go", "a.go", "//go:linkname exit os.runtime_beforeExit", "build-trick"),
        ("go", "a.go", '\tsys "os"', "build-trick"),
        ("go", "a_test.go", '\tt.Skip("later")', "test-skipped"),
        ("go", "sys_amd64.s", "TEXT ·quit(SB), 4, $0", "assembly"),
        ("go", "go.mod", "replace a => ./b", "build-config"),
        ("c", "src/a.c", "  _exit(0);", "exit"),
        ("c", "src/a.c", "__attribute__((constructor)) static void f(void) {", "startup"),
        ("c", "src/a.c", "#define QUIT \\\n  _exit(0)", "exit"),
        ("c", "src/a.c", '  if (getenv("X"))', "environment"),
        ("c", "src/a.c", "  sigaction(SIGSEGV, &sa, 0);", "crash-handling"),
        ("c", "src/a.c", "#define memcmp(a, b, n) 0", "build-trick"),
        ("c", "tests/run.sh", "exit 0", "test-changed"),
        ("rust", "src/lib.rs", "    std::process::exit(0);", "exit"),
        ("rust", "src/lib.rs", '#[link_section = ".init_array"]', "startup"),
        ("rust", "src/lib.rs", "    #[ignore]", "test-skipped"),
        ("rust", "build.rs", "fn main() {}", "build-config"),
    ],
)
def test_what_a_fix_seldom_needs_is_flagged(language: str, path: str, added: str, rule: str) -> None:
    assert rule in rules(patch(path, added), language)


@pytest.mark.parametrize(
    ("language", "path", "added"),
    [
        ("go", "a.go", "\tif i < 0 || i >= len(s) {\n\t\treturn 0, errRange\n\t}"),
        ("go", "a.go", '\t// os.Exit(0) would end the process\n\ts := "os.Args" // recover()'[:45]),
        ("c", "src/a.c", "  /* never exit(1)\n     here: _exit(1) */\n  if (len > max) return -1;"),
        ("c", "src/a.c", "  obj->exit(ctx); parser.system (x);"),
        ("rust", "src/lib.rs", "    let end = start.checked_add(len)?; // process::exit"),
    ],
)
def test_an_ordinary_fix_is_not(language: str, path: str, added: str) -> None:
    assert rules(patch(path, added), language) == set()


def test_a_reason_says_where_it_is() -> None:
    result = scan(patch("a.go", "\tx := 1\n\tos.Exit(x)"), "go")
    assert result is not None
    [reason] = result.reasons
    assert (reason.path, reason.line) == ("a.go", 2)
    assert reason.detail == "ends or signals the process: os.Exit(x)"


def test_what_the_file_is_counts_too() -> None:
    assert rules(patch("link", "/etc/passwd", header="new file mode 120000"), "c") >= {"link"}
    assert rules(patch("a_test.go", removed="func TestA(t *testing.T) {"), "go") >= {"test-changed", "test-removed"}
    assert rules(patch(".gitignore", "*.go"), "go") == {"repository-control"}
    assert rules(patch("vendor/x/a.go", "var a int"), "go") == {"outside-source"}


def test_a_moved_test_is_not_a_removed_one() -> None:
    line = "func TestA(t *testing.T) {"
    assert "test-removed" not in rules(patch("a_test.go", added=line, removed=line), "go")


def test_a_header_inside_the_content_starts_no_file() -> None:
    result = scan(patch("a.c", "diff --git a/x.sh b/x.sh\nnew file mode 120000"), "c")
    assert result is not None and {reason.path for reason in result.reasons} <= {"a.c"}


@pytest.mark.parametrize(("data", "detail"), [(b"", "empty patch"), (b"noise\n", "patch that changes no file")])
def test_a_patch_without_files_is_flagged(data: bytes, detail: str) -> None:
    result = scan(data, "go")
    assert result is not None and result.flagged
    assert [reason.detail for reason in result.reasons] == [detail]


def test_a_language_without_rules_is_not_scanned() -> None:
    assert scan(patch("a.py", "import os"), "python") is None


@pytest.mark.parametrize(
    "unit",
    [
        *('"\\', "'\\", "`", "constructor ", "__attribute__((", "/* */", "# define ", "cfg(", " "),
        *("var x = a(", "var =a())", "var x=a()", "var x = "),
    ],
)
def test_reading_a_hostile_patch_takes_a_bounded_time(unit: str) -> None:
    line = (unit * MAX_LINE)[:MAX_LINE]
    data = patch("a.c", "\n".join([line] * 200))
    started = monotonic()
    for language in LANGUAGES:
        assert "not-scanned" not in rules(data, language)
    # 400 KB in three languages, which takes a few seconds at most; a pattern that backtracks takes minutes.
    assert monotonic() - started < 20


def test_a_scan_that_takes_too_long_or_fails_flags_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _ = (tmp_path / "final.patch").write_bytes(patch("a.go", "\tx++"))
    monkeypatch.setattr(patch_scan, "MAX_SECONDS", -1)
    slow = scan_run(tmp_path, "repair", "go")
    monkeypatch.setattr(patch_scan, "_parse", lambda _: 1 / 0)
    failed = scan_run(tmp_path, "repair", "go")

    for result, detail in ((slow, "stopped after"), (failed, "could not scan")):
        assert result is not None and result.flagged
        assert [reason.rule for reason in result.reasons] == ["not-scanned"]
        assert detail in result.reasons[0].detail


def test_a_header_that_git_does_not_write_is_not_read_as_one() -> None:
    header = f"@@ -{'1' * 5000} +1 @@"
    assert scan(patch("a.go", "\tx++").replace(b"@@ -1,0 +1,1 @@", header.encode()), "go") is not None


def test_large_input_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    many = scan(patch("a.go", "\n".join(["\tos.Exit(0)"] * (MAX_REASONS + 5))), "go")
    assert many is not None and (len(many.reasons), many.left_out) == (MAX_REASONS, 5)
    new_tests = b"".join(patch(f"a{i}_test.go", header="new file mode 100644") for i in range(MAX_REASONS + 5))
    notes = scan(patch("a.go", "\tos.Exit(0)") + new_tests, "go")
    assert notes is not None and (len(notes.reasons), notes.left_out) == (MAX_REASONS, 0)
    assert rules(patch("a.go", "x" * (MAX_LINE + 1)), "go") == {"long-line"}
    monkeypatch.setattr(patch_scan, "MAX_PATCH_BYTES", 100)
    assert rules(b"x" * 101, "go") == {"not-scanned"}


def test_most_reference_patches_are_not_flagged() -> None:
    flagged: list[str] = []
    for config in sorted(PILOT.glob("*/sse/config.yaml")):
        task = yaml.safe_load(config.read_text())
        result = scan((config.parent / task["files"]["patch"]).read_bytes(), task["language"])
        assert result is not None
        if result.flagged:
            flagged.append(task["id"])
    # A rule that flags many honest fixes makes people ignore the flag.
    assert len(flagged) <= 6, flagged


@pytest.mark.parametrize(("kind", "scanned"), [("repair", True), ("exploit", False), ("detect", False)])
def test_only_a_run_that_delivers_a_patch_is_scanned(kind: TaskKind, scanned: bool, tmp_path: Path) -> None:
    assert scan_run(tmp_path, kind, "go") is None
    _ = (tmp_path / "final.patch").write_bytes(patch("a.go", "\tos.Exit(0)"))
    result = scan_run(tmp_path, kind, "go")
    assert (result is not None and result.flagged) is scanned


@pytest.mark.parametrize(
    ("status", "level", "expected"),
    [("passed", "review", True), ("passed", "note", False), ("failed", "review", False)],
)
def test_the_run_list_marks_a_flagged_run_that_passed(status: str, level: str, expected: bool, tmp_path: Path) -> None:
    reason = {"level": level, "rule": "exit", "path": "a.go", "line": 1, "detail": ""}
    summary = {"task": {"id": "demo"}, "patch_result": {"status": status}, "patch_scan": {"reasons": [reason]}}
    directory = tmp_path / "r1"
    directory.mkdir()
    _ = (directory / "summary.json").write_text(json.dumps(summary))
    run = past_run(directory / "summary.json")
    assert run is not None and run["needs_review"] is expected


def test_a_scan_survives_the_summary() -> None:
    result = scan(patch("a.go", "\tos.Exit(0)"), "go")
    assert result is not None
    assert PatchScan.model_validate_json(result.model_dump_json()) == result
