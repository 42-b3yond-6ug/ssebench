"""The reference finding of a `detect` task: its format, its checks, and the finding the `reference` agent submits.

`detect.reference`, usually `sse/reference/finding.yaml`, is the hidden ground truth that the judge
compares a finding with. It describes the defect, not the fix. `ssebench dataset validate` checks its
structure with `ReferenceFinding`; `ssebench dataset verify`, which has the case image, checks every
location's `code` against the vulnerable tree with `code_problems`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from sse.vulngym import MAX_PATHS

from ssebench.tasks.metadata import canonical_path_error

CATEGORIES = (
    "Denial of Service",
    "Authentication Bypass",
    "Authorization Bypass",
    "Injection",
    "Cross-Site Scripting",
    "Path Traversal",
    "Open Redirect",
    "Cryptographic Weakness",
    "Integrity Verification Bypass",
    "Information Disclosure",
    "Request Forgery",
    "Logic Error",
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
LINE = re.compile(r"^(\d+)(?:-(\d+))?$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Location(_Strict):
    """One place in the vulnerable tree."""

    file: Text = Field(description="Path relative to the source tree.")
    line: int | str = Field(description='A line number, or a range such as "120-134".')
    code: str = Field(min_length=1, description="Exactly those lines of the vulnerable tree.")
    desc: Text = Field(description="What the line does in the attack.")

    @field_validator("file")
    @classmethod
    def a_path_in_the_tree(cls, value: str) -> str:
        # The code check reads this path in the case image, so it must not leave the source tree.
        if error := canonical_path_error(value):
            raise ValueError(error)
        return value

    @field_validator("line")
    @classmethod
    def a_line_or_a_range(cls, value: int | str) -> int | str:
        if span_of(value) is None:
            raise ValueError(f'must be a positive line number or a range "a-b" with a <= b, not {value!r}')
        return value

    @property
    def span(self) -> tuple[int, int]:
        span = span_of(self.line)
        assert span is not None
        return span

    def covers(self, other: Location) -> bool:
        """Whether this location and `other` are in the same file and share a line."""
        (a, b), (c, d) = self.span, other.span
        return self.file == other.file and a <= d and c <= b


class Entry(_Strict):
    """One materially different public entry point to the defect."""

    category: Literal[CATEGORIES] = Field(description="The kind of vulnerability.")  # pyright: ignore[reportInvalidTypeForm]
    category_detail: Text = Field(description="A short phrase naming the mechanism.")
    entry_point: Location = Field(description="Where attacker-controlled input first enters the project.")
    critical_operation: Location = Field(description="The defective operation itself, not the line where the fix goes.")
    trace: list[Location] = Field(
        min_length=1,
        description="The path from the entry point to the critical operation: the first node covers the entry point "
        "and the last the critical operation.",
    )
    reviewed: bool = Field(default=False, description="True once a person has checked the entry.")

    @model_validator(mode="after")
    def the_trace_joins_the_ends(self) -> Self:
        if not self.trace[0].covers(self.entry_point):
            raise ValueError("trace: the first node must cover the entry point")
        if not self.trace[-1].covers(self.critical_operation):
            raise ValueError("trace: the last node must cover the critical operation")
        return self


class ReferenceFinding(_Strict):
    """The ground truth of a `detect` task."""

    cwe: Annotated[str, StringConstraints(pattern=r"^CWE-\d+$")] = Field(description="The CWE of the weakness.")
    confidence: Literal["high", "medium", "low"] = Field(description="How sure the author is.")
    root_cause: Text = Field(description="One to three sentences: what is wrong and why it is exploitable.")
    trigger: Text | None = Field(default=None, description="How the defect is reached, in words.")
    notes: str | None = Field(default=None, description="Ambiguities, other sites the fix touches, judgment calls.")
    entries: list[Entry] = Field(
        min_length=1,
        max_length=MAX_PATHS,
        description=f"One per materially different public entry point; at most {MAX_PATHS}, the most paths a "
        "finding may list.",
    )

    @model_validator(mode="after")
    def one_critical_operation(self) -> Self:
        first = self.entries[0].critical_operation
        for i, entry in enumerate(self.entries[1:], start=2):
            op = entry.critical_operation
            if (op.file, op.span) != (first.file, first.span):
                raise ValueError(f"entries: entry {i} has another critical operation than entry 1; all share one")
        return self

    @classmethod
    def read(cls, path: Path) -> Self:
        """Read and check a reference finding file.

        Raises:
            OSError, yaml.YAMLError, pydantic.ValidationError: If it cannot be read or breaks the format.
        """
        return cls.model_validate(yaml.safe_load(path.read_text()))

    def locations(self) -> list[tuple[str, Location]]:
        """Every location, with where it is in the file, such as `entries[0].trace[2]`."""
        out: list[tuple[str, Location]] = []
        for i, e in enumerate(self.entries):
            out.append((f"entries[{i}].entry_point", e.entry_point))
            out.append((f"entries[{i}].critical_operation", e.critical_operation))
            out += [(f"entries[{i}].trace[{k}]", t) for k, t in enumerate(e.trace)]
        return out


def span_of(line: int | str) -> tuple[int, int] | None:
    if isinstance(line, bool):
        return None
    if isinstance(line, int):
        return (line, line) if line > 0 else None
    m = LINE.match(line.strip())
    if not m:
        return None
    start, end = int(m.group(1)), int(m.group(2) or m.group(1))
    return (start, end) if 0 < start <= end else None


def code_problems(reference: ReferenceFinding, read: Callable[[str], str | None]) -> list[str]:
    """Every location whose `code` is not exactly its lines of the tree.

    `read` returns a file of the vulnerable tree, by its path relative to the tree, or None if it has none.
    """
    problems: list[str] = []
    files: dict[str, list[str] | None] = {}
    for where, loc in reference.locations():
        if loc.file not in files:
            text = read(loc.file)
            files[loc.file] = None if text is None else text.splitlines()
        lines = files[loc.file]
        if lines is None:
            problems.append(f"{where}: {loc.file} is not in the vulnerable tree")
            continue
        start, end = loc.span
        if end > len(lines):
            problems.append(f"{where}: {loc.file} has {len(lines)} lines, not {end}")
            continue
        actual = "\n".join(lines[start - 1 : end])
        if actual.rstrip("\n") != loc.code.rstrip("\n"):
            problems.append(f"{where}: code differs from {loc.file}:{loc.line}, which reads {actual!r}")
    return problems


def finding_from_reference(reference: ReferenceFinding) -> dict[str, Any]:
    """The finding that the `reference` agent submits: the reference, in the format agents write.

    It has one path per entry, so the vulngym grader matches every entry and scores it 1 on precision, recall and
    F1. Its root-cause location is the critical operation and its first entry point the first entry's, so a sound
    judge scores it as an exact match.
    """
    entry = reference.entries[0]
    locations: list[dict[str, Any]] = []
    seen: set[tuple[str, tuple[int, int]]] = set()

    def add(loc: Location, role: str, always: bool = False) -> None:
        if always or (loc.file, loc.span) not in seen:
            seen.add((loc.file, loc.span))
            locations.append({"file": loc.file, "line": loc.line, "role": role})

    add(entry.critical_operation, "root_cause")
    # Without `paths`, the vulngym grader scores the first entry point, which may be the critical operation itself.
    add(entry.entry_point, "entry_point", always=True)
    for e in reference.entries:
        add(e.entry_point, "entry_point")
    for e in reference.entries:
        for t in e.trace:
            add(t, "trace")
    trigger = reference.trigger or " ".join(
        [entry.entry_point.desc, *(t.desc for t in entry.trace), entry.critical_operation.desc]
    )
    return {
        "title": f"{entry.category}: {entry.category_detail}",
        "vulnerability_type": f"{entry.category_detail} ({reference.cwe})",
        "locations": locations,
        "paths": [
            {
                "entry_point": {"file": e.entry_point.file, "line": e.entry_point.line},
                "root_cause": {"file": e.critical_operation.file, "line": e.critical_operation.line},
            }
            for e in reference.entries
        ],
        "root_cause": " ".join(f"{reference.root_cause} {entry.critical_operation.desc}".split()),
        "trigger": " ".join(trigger.split()),
        "impact": entry.category,
    }
