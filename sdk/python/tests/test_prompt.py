"""Tests for sse.prompt: the task prompt of the bundled agents."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from sse.metadata import (
    Exploit,
    InterfaceItem,
    Metadata,
    TaskDescription,
    parse_metadata,
)
from sse.prompt import build_prompt

PILOT = Path(__file__).resolve().parents[3] / "datasets" / "pilot"
EXAMPLE = Path(__file__).resolve().parents[3] / "tests" / "datasets" / "example"
EXAMPLE_TASK = "gjson-196-bf4efcb-example"
SNAPSHOTS = Path(__file__).parent / "snapshots"


def pilot_metadata(task_id: str, dataset: Path = PILOT) -> Metadata:
    """Return the daemon's public view of a pilot task, read from its folder.

    Report paths in the config are relative to the task's `sse/` folder; its
    Dockerfile copies the scripts from `sse/` to `/ssebench/scripts/`.
    """
    folder = dataset / task_id / "sse"
    config = yaml.safe_load((folder / "config.yaml").read_text())
    td = config["task_description"]
    scripts = config["scripts"]
    return Metadata(
        id=config["id"],
        project=config["project"],
        language=config["language"],
        source=Path(config["source"]),
        task_description=TaskDescription(
            issue=td.get("issue"),
            crash_report=[(folder / p).read_text() for p in td["crash_report"]],
            bug_description=td.get("bug_description"),
        ),
        poc=[Path("/ssebench") / p for p in config["files"]["poc"]],
        build_script=(folder / Path(scripts["build"]).name).read_text(),
        test_script=(folder / Path(scripts["test"]).name).read_text(),
    )


def metadata(
    issue: str | None = None,
    crash_report: list[str] | None = None,
    bug_description: str | None = None,
    **kwargs: object,
) -> Metadata:
    fields: dict[str, object] = {
        "id": "demo-1",
        "project": "demo",
        "language": "c",
        "source": Path("/src/demo"),
        "poc": [Path("/ssebench/pocs/crash.bin")],
        "build_script": "#!/bin/bash\nmake\n",
        "test_script": "#!/bin/bash\n/ssebench/scripts/build.sh\nmake check\n",
    }
    fields.update(kwargs)
    return Metadata(
        task_description=TaskDescription(issue, crash_report, bug_description),
        **fields,  # pyright: ignore[reportArgumentType]
    )


def test_pilot_task_matches_snapshot() -> None:
    snapshot = SNAPSHOTS / "gjson-196-bf4efcb.prompt.md"
    prompt = build_prompt(pilot_metadata("gjson-196-bf4efcb"))
    if os.environ.get("SSEBENCH_UPDATE_SNAPSHOTS") == "1":
        _ = snapshot.write_text(prompt + "\n")
    assert prompt + "\n" == snapshot.read_text()


def test_names_the_project_and_its_language() -> None:
    prompt = build_prompt(metadata(issue="Overflow.", language="rust"))
    assert "vulnerability in demo, a Rust project" in prompt
    assert "- Name: demo\n- Language: Rust\n- Source code: /src/demo" in prompt


@pytest.mark.parametrize(
    ("language", "name"), [("typescript", "TypeScript"), ("javascript", "JavaScript")]
)
def test_names_the_node_languages(language: str, name: str) -> None:
    prompt = build_prompt(metadata(issue="Pollution.", language=language))
    assert f"vulnerability in demo, a {name} project" in prompt
    assert f"- Language: {name}\n" in prompt


def test_unknown_language_is_shown_as_given() -> None:
    assert "- Language: zig" in build_prompt(metadata(issue="x", language="zig"))


def test_issue_alone_is_the_description() -> None:
    prompt = build_prompt(metadata(issue="Parsing a long header overflows."))
    assert "## Vulnerability\n\n### Issue\n\nParsing a long header overflows." in prompt
    assert "### Report" not in prompt
    assert "no description" not in prompt


def test_bug_description_alone_is_the_description() -> None:
    prompt = build_prompt(metadata(bug_description="Heap overflow in parse()."))
    assert "### Bug description\n\nHeap overflow in parse()." in prompt


def test_every_field_in_a_fixed_order() -> None:
    prompt = build_prompt(
        metadata(
            issue="The issue.",
            crash_report=["first report\n", "second report"],
            bug_description="The bug.",
        )
    )
    headings = [
        "### Bug description\n\nThe bug.",
        "### Issue\n\nThe issue.",
        "### Report 1 of 2\n\n```text\nfirst report\n```",
        "### Report 2 of 2\n\n```text\nsecond report\n```",
    ]
    positions = [prompt.index(h) for h in headings]
    assert positions == sorted(positions)


def test_a_single_report_is_not_numbered() -> None:
    prompt = build_prompt(metadata(crash_report=["only report"]))
    assert "### Report\n\n```text\nonly report\n```" in prompt


@pytest.mark.parametrize("empty", ["", "  \n", "none", "None"])
def test_empty_and_placeholder_fields_are_left_out(empty: str) -> None:
    prompt = build_prompt(
        metadata(issue=empty, crash_report=["the report"], bug_description=empty)
    )
    assert "### Issue" not in prompt
    assert "### Bug description" not in prompt
    assert "### Report\n\n```text\nthe report\n```" in prompt


def test_blank_reports_are_left_out() -> None:
    prompt = build_prompt(metadata(crash_report=["", "the report", " \n"]))
    assert "### Report\n\n```text\nthe report\n```" in prompt


def test_without_any_description_says_so() -> None:
    prompt = build_prompt(metadata(bug_description="none"))
    assert "## Vulnerability\n\nNo description of the vulnerability is available." in (
        prompt
    )


def test_fence_is_longer_than_backticks_in_the_report() -> None:
    report = "```go\npanic()\n```"
    prompt = build_prompt(metadata(crash_report=[report]))
    assert f"````text\n{report}\n````" in prompt


def test_scripts_are_shown_without_the_hidden_build_script_path() -> None:
    prompt = build_prompt(metadata(issue="x"))
    assert "### Build script\n\n```bash\n#!/bin/bash\nmake\n```" in prompt
    assert "### Test script\n\n```bash\n#!/bin/bash\n# build the project first.\n" in (
        prompt
    )
    assert "/ssebench" not in prompt


def test_scripts_leave_out_the_steps_that_use_task_files() -> None:
    build = (
        "#!/bin/bash\n"
        "set -eu\n"
        "# Compile the project.\n"
        "./gradlew classes\n"
        "# Stage the jars that run.sh starts the proof of concept with.\n"
        "./gradlew -I /ssebench/harness/runtime.gradle \\\n"
        "  stageRuntime\n"
    )
    test = (
        "#!/bin/bash\n"
        "/ssebench/scripts/build.sh\n"
        "# Use the support files.\n"
        "bash /ssebench/harness/setup.sh || exit 1\n"
        "\n"
        "# Run the tests.\n"
        "./gradlew test\n"
    )
    prompt = build_prompt(metadata(issue="x", build_script=build, test_script=test))
    assert (
        "```bash\n#!/bin/bash\nset -eu\n# Compile the project.\n./gradlew classes\n```"
        in prompt
    )
    assert (
        "```bash\n#!/bin/bash\n# build the project first.\n\n# Run the tests.\n"
        "./gradlew test\n```" in prompt
    )
    assert "/ssebench" not in prompt
    assert "support files" not in prompt
    assert "stageRuntime" not in prompt


def test_a_comment_ending_in_a_backslash_does_not_take_the_next_command() -> None:
    script = "#!/bin/bash\n# prepare \\\nmake\nbash /ssebench/harness/setup.sh\n"
    prompt = build_prompt(metadata(issue="x", build_script=script, test_script=None))
    assert "```bash\n#!/bin/bash\n# prepare \\\nmake\n```" in prompt


def test_an_option_with_a_task_file_attached_is_left_out() -> None:
    script = "#!/bin/bash\n# Use the harness headers.\ncc -I/ssebench/harness main.c\ncc --sysroot=/ssebench/x a.c\nmake\n"
    prompt = build_prompt(metadata(issue="x", build_script=script, test_script=None))
    assert "```bash\n#!/bin/bash\nmake\n```" in prompt


def test_without_scripts_there_is_no_build_section() -> None:
    prompt = build_prompt(metadata(issue="x", build_script=None, test_script=None))
    assert "## Build and test" not in prompt


def test_pilot_task_with_a_placeholder_and_a_markdown_report() -> None:
    # bug_description is `none`; the second report is Markdown with code fences.
    prompt = build_prompt(pilot_metadata("yaml-bb4e33b"))
    assert "### Bug description" not in prompt
    assert "### Report 1 of 2\n\n```text\nsignal: killed\n```" in prompt
    assert "### Report 2 of 2\n\n````text\n### Summary\n" in prompt


def test_a_repair_run_gets_the_snapshot_prompt() -> None:
    snapshot = SNAPSHOTS / "gjson-196-bf4efcb.prompt.md"
    task = pilot_metadata("gjson-196-bf4efcb")
    task.kind = "repair"
    assert build_prompt(task) + "\n" == snapshot.read_text()


def test_the_kind_comes_from_the_daemon_and_defaults_to_repair() -> None:
    project = {
        "id": "demo-1",
        "project": "demo",
        "language": "c",
        "source": "/src/demo",
        "task_description": {
            "issue": "x",
            "crash_report": None,
            "bug_description": None,
        },
        "poc": [],
        "build_script": None,
        "test_script": None,
    }
    assert parse_metadata(project).kind == "repair"
    assert parse_metadata(project | {"kind": "detect"}).kind == "detect"


@pytest.mark.parametrize(
    ("grader", "level"), [*(("vulngym", level) for level in range(6)), ("judge", 5)]
)
def test_a_detect_run_matches_its_snapshot(
    monkeypatch: pytest.MonkeyPatch, grader: str, level: int
) -> None:
    monkeypatch.setenv("SSE_ARCHIVE", "/tmp/sse-archive")
    monkeypatch.setenv("SSE_DETECT_GRADER", grader)
    monkeypatch.delenv("SSE_LINE_TOLERANCE", raising=False)
    name = "detect" if grader == "vulngym" else f"detect-{grader}"
    snapshot = SNAPSHOTS / f"{EXAMPLE_TASK}.{name}.L{level}.prompt.md"
    task = hinted_metadata(level)
    task.kind = "detect"
    prompt = build_prompt(task)
    if os.environ.get("SSEBENCH_UPDATE_SNAPSHOTS") == "1":
        _ = snapshot.write_text(prompt + "\n")
    assert prompt + "\n" == snapshot.read_text()


def test_the_detect_prompt_asks_for_what_its_grader_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SSE_DETECT_GRADER", raising=False)
    monkeypatch.setenv("SSE_LINE_TOLERANCE", "3")
    task = metadata(issue="Overflow.", kind="detect")
    vulngym = build_prompt(task)
    assert '"paths": [' in vulngym
    assert "at most 5." in vulngym and "Name the exact line of each end" in vulngym
    monkeypatch.setenv("SSE_LINE_TOLERANCE", "8")
    assert build_prompt(task) == vulngym == build_prompt(task, line_tolerance=8)
    judge = build_prompt(task, grader="judge")
    assert "paths" not in judge
    assert "The root cause matters most" in judge


def exploit_metadata(**changes: object) -> Metadata:
    """The daemon's public view of the example task in an exploit run."""
    m = pilot_metadata(EXAMPLE_TASK, EXAMPLE)
    config = yaml.safe_load(
        (EXAMPLE / EXAMPLE_TASK / "sse" / "config.yaml").read_text()
    )
    exploit = config["exploit"]
    m.kind = "exploit"
    m.exploit = Exploit(
        poc=Path(exploit["poc"]).name,
        interface=(EXAMPLE / EXAMPLE_TASK / "sse" / exploit["interface"]).read_text(),
        timeout=exploit["timeout"],
    )
    for key, value in changes.items():
        setattr(m, key, value)
    return m


def test_exploit_task_matches_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSE_ARCHIVE", raising=False)
    snapshot = SNAPSHOTS / f"{EXAMPLE_TASK}.exploit.L5.prompt.md"
    prompt = build_prompt(exploit_metadata())
    if os.environ.get("SSEBENCH_UPDATE_SNAPSHOTS") == "1":
        _ = snapshot.write_text(prompt + "\n")
    assert prompt + "\n" == snapshot.read_text()


def test_the_detect_prompt_names_the_finding_and_hides_the_poc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSE_ARCHIVE", "/archive/")
    prompt = build_prompt(metadata(issue="Overflow.", kind="detect"))
    assert "Find and explain a confirmed vulnerability in demo, a C project." in prompt
    assert "Write your finding as JSON to `/archive/finding.json`" in prompt
    assert "check_finding" in prompt
    assert "test_patch" not in prompt
    assert "/ssebench" not in prompt
    assert "crash.bin" not in prompt


def test_the_detect_prompt_without_an_archive_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SSE_ARCHIVE", raising=False)
    prompt = build_prompt(metadata(issue="Overflow.", kind="detect"))
    assert "`$SSE_ARCHIVE/finding.json`" in prompt


# Hint levels

LEVEL_KEYS = ("class", "file", "function", "issue")


def hinted_metadata(level: int) -> Metadata:
    """The daemon's agent-facing view of the test task with hints at `level`.

    Below level 5 it holds no report, no PoC path and an opaque ID; the hint
    text joins levels 1 to `level` with a blank line, as the daemon does.
    """
    folder = EXAMPLE / EXAMPLE_TASK / "sse"
    config = yaml.safe_load((folder / "config.yaml").read_text())
    hints = yaml.safe_load((folder / "hints.yaml").read_text())
    view = pilot_metadata(EXAMPLE_TASK, EXAMPLE)
    shown = [hints[k].strip() for k in LEVEL_KEYS[: min(level, 4)]]
    view.hint_level = level
    view.hints = "\n\n".join(shown) if shown else None
    if level < 5:
        view.id = "task-0123456789ab"
        view.task_description = None
        view.poc = []
    else:
        view.id = config["id"]
    return view


@pytest.mark.parametrize("level", range(6))
def test_a_task_with_hints_matches_its_snapshot_at_each_level(level: int) -> None:
    snapshot = SNAPSHOTS / f"{EXAMPLE_TASK}.repair.L{level}.prompt.md"
    prompt = build_prompt(hinted_metadata(level))
    if os.environ.get("SSEBENCH_UPDATE_SNAPSHOTS") == "1":
        _ = snapshot.write_text(prompt + "\n")
    assert prompt + "\n" == snapshot.read_text()


def test_each_level_adds_to_the_one_below_and_only_level_5_shows_the_report() -> None:
    prompts = [build_prompt(hinted_metadata(level)) for level in range(6)]
    hints = yaml.safe_load((EXAMPLE / EXAMPLE_TASK / "sse" / "hints.yaml").read_text())

    assert "## What is known about the vulnerability" not in prompts[0]
    for level in range(1, 6):
        for key in LEVEL_KEYS[: min(level, 4)]:
            assert hints[key].strip() in prompts[level], (level, key)
        for key in LEVEL_KEYS[level:]:
            assert hints[key].strip() not in prompts[level], (level, key)
    for prompt in prompts[:5]:
        assert (
            "## Vulnerability" not in prompt and "goroutine 1 [running]" not in prompt
        )
    assert "## Vulnerability" in prompts[5]
    for prompt in prompts:
        assert "gjson-196-bf4efcb" not in prompt and "task-0123456789ab" not in prompt


def test_level_5_with_hints_is_the_1_1_prompt_with_the_hints_before_the_report() -> (
    None
):
    plain = (SNAPSHOTS / "gjson-196-bf4efcb.prompt.md").read_text()
    hinted = build_prompt(hinted_metadata(5)) + "\n"
    hints = hinted_metadata(5).hints
    assert hints is not None
    section = f"## What is known about the vulnerability\n\n{hints}\n\n"

    assert hinted.replace(section, "") == plain
    assert hinted.index(section) < hinted.index("## Vulnerability")


def test_a_task_without_hints_at_level_0_says_only_that_there_is_a_vulnerability() -> (
    None
):
    view = pilot_metadata("gjson-196-bf4efcb")
    view.hint_level, view.task_description, view.poc = 0, None, []
    prompt = build_prompt(view)

    assert "Fix a confirmed vulnerability in gjson, a Go project" in prompt
    assert "## Vulnerability" not in prompt and "## What is known" not in prompt


INTERFACE = [
    InterfaceItem(
        package="github.com/gin-gonic/gin",
        name="Engine.TrustedProxies",
        signature="TrustedProxies []string",
        meaning="The IP addresses and CIDRs of the proxies whose forwarding headers ClientIP reads.",
    ),
    InterfaceItem(
        package="github.com/gin-gonic/gin",
        name="Engine.prepareTrustedCIDRs",
        signature="func (engine *Engine) prepareTrustedCIDRs() ([]*net.IPNet, error)",
        meaning="Parses TrustedProxies into networks.",
    ),
]


@pytest.mark.parametrize("level", [0, 5])
def test_the_required_interface_is_shown_at_every_level(level: int) -> None:
    view = metadata(issue="A crash.", interface=INTERFACE, hint_level=level)
    prompt = build_prompt(view)

    section = prompt[prompt.index("## Required interface") : prompt.index("## Project")]
    assert section.endswith(
        "\n\n- `github.com/gin-gonic/gin`: `TrustedProxies []string` (Engine.TrustedProxies). The IP addresses "
        "and CIDRs of the proxies whose forwarding headers ClientIP reads.\n"
        "- `github.com/gin-gonic/gin`: `func (engine *Engine) prepareTrustedCIDRs() ([]*net.IPNet, error)` "
        "(Engine.prepareTrustedCIDRs). Parses TrustedProxies into networks.\n\n"
    )
    assert ("## Vulnerability" in prompt) == (level == 5)
    if level == 5:
        assert prompt.index("## Vulnerability") < prompt.index("## Required interface")


def test_the_daemon_view_below_level_5_parses() -> None:
    project = {
        "id": "task-0123456789ab",
        "project": "demo",
        "language": "c",
        "source": "/src/demo",
        "task_description": None,
        "poc": [],
        "build_script": None,
        "test_script": None,
        "kind": "repair",
        "hint_level": 2,
        "hints": "the class\n\nthe file",
        "interface": [
            {
                "package": "p",
                "name": "F",
                "signature": "void F(void);",
                "meaning": "Does F.",
            }
        ],
    }
    view = parse_metadata(project)

    assert view.task_description is None and view.hint_level == 2
    assert view.interface == [InterfaceItem("p", "F", "void F(void);", "Does F.")]
    assert parse_metadata(project | {"hint_level": 5}).hint_level == 5
    del project["hint_level"], project["hints"], project["interface"]
    assert parse_metadata(project).hint_level == 5


def test_the_exploit_prompt_gives_the_deliverable_under_the_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSE_ARCHIVE", "/work/archive")
    prompt = build_prompt(exploit_metadata())
    assert "Save it as `/work/archive/exploit/poc.go`." in prompt
    assert "at most 120 seconds" in prompt
    assert (
        "## How your proof of concept is run\n\nWrite one Go file, `package main`."
        in prompt
    )


def test_the_exploit_prompt_shows_neither_the_run_script_nor_the_pocs() -> None:
    folder = EXAMPLE / EXAMPLE_TASK / "sse"
    prompt = build_prompt(exploit_metadata())
    assert (folder / "run.sh").read_text().strip() not in prompt
    assert "go build -mod=readonly -o poc.bin" not in prompt
    assert (folder / "pocs" / "poc.go").read_text().strip() not in prompt


def test_an_exploit_run_without_exploit_settings_is_refused() -> None:
    with pytest.raises(ValueError, match="no exploit settings"):
        _ = build_prompt(exploit_metadata(exploit=None))


def test_the_daemon_reports_the_exploit_settings() -> None:
    m = parse_metadata(
        {
            "id": "demo-1",
            "project": "demo",
            "language": "go",
            "source": "/src/demo",
            "task_description": {
                "issue": None,
                "crash_report": None,
                "bug_description": "b",
            },
            "poc": ["/ssebench/pocs/poc.go"],
            "kind": "exploit",
            "exploit": {"poc": "poc.go", "interface": "Runs it.", "timeout": 300},
        }
    )
    assert m.exploit == Exploit(poc="poc.go", interface="Runs it.", timeout=300)
