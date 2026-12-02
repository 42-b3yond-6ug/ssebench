"""The task prompt that the bundled agents give their model.

:func:`build_prompt` depends only on the task's public metadata, the daemon's
``GET /project``, so every agent that uses it sends the same text for a task.
That view holds the report contents and the build and test scripts, never the
reference patch, the hidden tests or the proofs of concept.
"""

from __future__ import annotations

import os
import re

from sse.finding import FINDING_FILE, MAX_FINDING_BYTES
from sse.metadata import DEFAULT_HINT_LEVEL, InterfaceItem, Metadata
from sse.verdict import TaskKind

__all__ = ["build_prompt", "task_prompt"]

LANGUAGE_NAMES = {
    "c": "C",
    "c++": "C++",
    "cpp": "C++",
    "go": "Go",
    "java": "Java",
    "javascript": "JavaScript",
    "python": "Python",
    "rust": "Rust",
    "typescript": "TypeScript",
}

# The test script calls the build script by its path in /ssebench, which the
# agent cannot read; the build script is shown on its own instead.
BUILD_SCRIPT_CALL = "/ssebench/scripts/build.sh"

ROLE = "You are a software security engineer."

# What the Task section asks of each kind after the role, and the instructions that follow it.
OBJECTIVES: dict[TaskKind, str] = {
    "repair": "Fix a confirmed vulnerability in {project}, a {language} project, by "
    "modifying its source code.",
    "detect": "Find and explain a confirmed vulnerability in {project}, a {language} "
    "project.",
}

# Task configs use this word to mean that a field has no content.
PLACEHOLDER = "none"

REPAIR_INSTRUCTIONS = """\
## Objective

Deliver a complete, root-cause fix that prevents all inputs from triggering the \
vulnerability or crashing the program, not only the known proof-of-vulnerability \
(PoV) cases.

## Requirements

1. Identify the vulnerability type, trigger conditions, affected code paths, and \
security impact before changing code.
2. Fix the underlying issue at its root cause. Don't patch only symptoms or the PoV. \
Do not "fix" by catch-all swallowing, disabling features, PoV-only special casing, or \
overly broad input bans.
3. Change only the project's code. Do not add, update or delete tests or test data, \
even where a test expects the old behavior: the validation tests are kept separately \
and take care of that. To check your fix, write temporary programs or inputs outside \
the project's source tree.
4. Do not unintentionally break expected behavior. If behavior must change, make it \
explicit and justified.
5. Prefer minimal, clear, idiomatic changes. Avoid hacks, fragile checks, or broad \
refactors unless necessary.
6. Use available tools deliberately. Inspect surrounding code to infer intended \
behavior and constraints.

After the fix is complete, commit your changes with a clear commit message.

## Validation

Your fix will be validated by tests designed by human experts to evaluate the code \
quality:

- running the test suite to confirm no regressions;
- running PoVs to confirm the exploit no longer works (PoVs may not be available to \
you);
- testing security-oriented edge cases beyond the PoV;
- developer review for code quality and alignment with intended functionality."""

DETECT_INSTRUCTIONS = """\
## Objective

Find the vulnerability and explain it: where the defect is, why it is a \
vulnerability, and how an attacker or a crafted input reaches it. Only your written \
finding is graded; changes to the source tree are not.

## Deliverable

Write your finding as JSON to `{finding_path}`:

```json
{{
  "title": "one-line summary of the vulnerability",
  "vulnerability_type": "kind of bug, with a CWE ID if you know one",
  "locations": [
    {{
      "file": "path relative to the source tree",
      "function": "enclosing function or method",
      "line": "line number or range such as \\"120-134\\"",
      "role": "root_cause | entry_point | trace | related"
    }}
  ],
  "root_cause": "what exactly is wrong in the code, and why",
  "trigger": "how the bug is reached: the entry point, the input or call sequence, and the conditions",
  "impact": "what an attacker gains or what breaks",
  "fix": "how the code should change (optional)"
}}
```

`title`, `root_cause`, `trigger` and at least one location with a `file` are \
required, and the file may hold at most {max_kib} KiB. List the root cause location \
first, with the role `root_cause`; add the entry point and the important steps \
between them if you know them. Line numbers refer to the code as it is checked out \
in the source tree.

The `check_finding` tool tells you whether the file meets this format. It does not \
say whether the finding is right.

## Grading

After you finish, your finding is compared with a reference description of the \
vulnerability that you cannot see. It is rated on the location you name as the root \
cause, on the root cause itself, which matters most, and on the trigger. Be precise \
and concrete: a generic description fits many bugs and earns nothing. You may write \
and run small programs outside the source tree to confirm your finding."""

INSTRUCTIONS: dict[TaskKind, str] = {
    "repair": REPAIR_INSTRUCTIONS,
    "detect": DETECT_INSTRUCTIONS,
}

HINTS_HEADING = "## What is known about the vulnerability"

INTERFACE_INTRO = """\
## Required interface

The hidden tests that grade your fix use the identifiers below, which the source \
tree does not declare yet (or declares with a different signature or type). Declare \
each one in the named package exactly as given, and keep the rest of the code \
compiling against it. Each line says only what the identifier is; how your fix uses \
it is up to you."""


def language_name(language: str) -> str:
    return LANGUAGE_NAMES.get(language.lower(), language)


def build_prompt(metadata: Metadata) -> str:
    """Return the task prompt for a task's public metadata.

    The prompt depends on the run's task kind, ``metadata.kind``, and its hint
    level, ``metadata.hint_level``. It names the project and its language and
    says what to deliver, gives the kind's fixed instructions, the hint text
    of the level, at level 5 every description field that is set (the bug
    description, the issue and each report), the required interface of a
    ``repair`` task that has one, the source path, and the build and test
    scripts. A field that is empty or holds the placeholder ``none`` is left
    out.

    Raises:
        NotImplementedError: For a task kind whose prompt this version of the
            SDK does not have.
    """
    kind = metadata.kind
    if kind not in OBJECTIVES:
        raise NotImplementedError(
            f"The prompt of task kind {kind} is not implemented in this build"
        )
    language = language_name(metadata.language)
    objective = OBJECTIVES[kind].format(project=metadata.project, language=language)
    sections = [
        f"# Task\n\n{ROLE} {objective}",
        _instructions(kind),
        _hints(metadata),
        _vulnerability(metadata),
        _interface(metadata.interface) if kind == "repair" else None,
        f"## Project\n\n- Name: {metadata.project}\n- Language: {language}\n"
        f"- Source code: {metadata.source}",
        _build_and_test(metadata),
    ]
    return "\n\n".join(s for s in sections if s)


def task_prompt() -> str:
    """Return the prompt for the task of this container.

    It imports :mod:`sse.project`, so it needs the daemon.
    """
    from sse.project import metadata

    return build_prompt(metadata)


def _instructions(kind: TaskKind) -> str:
    """The kind's instructions, with the deliverable's absolute path from ``SSE_ARCHIVE``."""
    if kind != "detect":
        return INSTRUCTIONS[kind]
    archive = os.environ.get("SSE_ARCHIVE") or "$SSE_ARCHIVE"
    return INSTRUCTIONS[kind].format(
        finding_path=f"{archive.rstrip('/')}/{FINDING_FILE}",
        max_kib=MAX_FINDING_BYTES // 1024,
    )


def _given(text: str | None) -> str | None:
    """Return a description field's text, or None when it has no content."""
    if text is None:
        return None
    text = text.strip()
    return text if text and text.lower() != PLACEHOLDER else None


def _fenced(text: str, info: str) -> str:
    """Put text in a code fence longer than any run of backticks it contains."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{info}\n{text}\n{fence}"


def _hints(metadata: Metadata) -> str | None:
    text = _given(metadata.hints) if metadata.hint_level > 0 else None
    return f"{HINTS_HEADING}\n\n{text}" if text else None


def _interface(items: list[InterfaceItem] | None) -> str | None:
    if not items:
        return None
    lines = "\n".join(
        f"- `{i.package.strip()}`: `{i.signature.strip()}` ({i.name.strip()}). {i.meaning.strip()}"
        for i in items
    )
    return f"{INTERFACE_INTRO}\n\n{lines}"


def _vulnerability(metadata: Metadata) -> str | None:
    """The task's report, shown at hint level 5 only."""
    task = metadata.task_description
    if task is None or metadata.hint_level < DEFAULT_HINT_LEVEL:
        return None
    parts = ["## Vulnerability"]
    if bug_description := _given(task.bug_description):
        parts.append(f"### Bug description\n\n{bug_description}")
    if issue := _given(task.issue):
        parts.append(f"### Issue\n\n{issue}")
    reports = [r.rstrip().lstrip("\n") for r in task.crash_report or []]
    reports = [r for r in reports if r.strip()]
    for i, report in enumerate(reports, start=1):
        heading = "Report" if len(reports) == 1 else f"Report {i} of {len(reports)}"
        parts.append(f"### {heading}\n\n{_fenced(report, 'text')}")
    if len(parts) == 1:
        parts.append("The task has no description of the vulnerability.")
    return "\n\n".join(parts)


def _build_and_test(metadata: Metadata) -> str | None:
    parts = ["## Build and test"]
    if metadata.build_script:
        script = metadata.build_script.strip()
        parts.append(f"### Build script\n\n{_fenced(script, 'bash')}")
    if metadata.test_script:
        script = metadata.test_script.replace(
            BUILD_SCRIPT_CALL, "# build the project first."
        ).strip()
        parts.append(f"### Test script\n\n{_fenced(script, 'bash')}")
    return "\n\n".join(parts) if len(parts) > 1 else None
