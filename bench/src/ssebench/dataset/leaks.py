"""The checks of a task's hints file and contract text against the reference material.

They are deterministic and catch quotes, not paraphrases: a backstop for the author, who must still
read each level for what it gives away. Ported from govuln-gym's annotation checks (its invariants
I17, I19 and I20) and extended with the per-level rules of docs/concepts/hint-levels.md.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ssebench.tasks.hints import Hints, InterfaceItem
from ssebench.tasks.metadata import TaskMetadata

MIN_LEAK_LINE = 24
"""Lines shorter than this, once whitespace is collapsed, are too generic (`return nil, err`) to prove a leak."""
MAX_MEANING = 200
MIN_COMMIT_PREFIX = 7

_URL = re.compile(r"https?://|www\.", re.I)
_ADVISORY = re.compile(
    r"\b(?:CVE-\d{4}-\d{4,}|GHSA(?:-[0-9a-z]{4}){3}|GO-\d{4}-\d{3,}|RUSTSEC-\d{4}-\d{4}|PYSEC-\d{4}-\d+"
    r"|OSV-\d{4}-\d+|GMS-\d{4}-\d+|SNYK-[A-Z0-9-]+-\d+)\b",
    re.I,
)
_FENCE = re.compile(r"^\s*(?:```|~~~)", re.M)
# What a meaning must not say: it states what an identifier is for, never why the change is made.
_BUG_WORDS = re.compile(
    r"vulnerab|exploit|attack|malicious|security|secure|bypass|inject|xss|\bdos\b|denial"
    r"|traversal|overflow|\bfix|\bpatch|\bbug|\bcve\b|\bghsa\b|timing|constant.time",
    re.I,
)
_NAME = re.compile(r"[\w$]+(?:\.[\w$]+)?")
# A function's signature ends before its body; a type's may hold braces (`interface { io.Closer }`).
_FUNCTION_BODY = re.compile(r"^\s*(?:export\s+|pub\s+|async\s+)*(?:func|function|fn)\b.*\{(?!\s*\})")


@dataclass(frozen=True)
class _Language:
    """What the checks need to know about a task's language."""

    poc_boilerplate: re.Pattern[str]
    """PoC lines too generic to prove a leak."""
    functions: tuple[re.Pattern[str], ...]
    """Patterns whose first group is the function a hunk header names, tried in order."""
    body: re.Pattern[str]
    """Statements that betray a body in an interface signature."""


_GO = _Language(
    poc_boilerplate=re.compile(r"^(package |import |\"|//|/\*|\*|\)|\}|func main\(\))"),
    functions=(re.compile(r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),),
    body=re.compile(r":=|\breturn\b|\bif\b|\bfor\b|\bswitch\b|\bgo\b|\bdefer\b"),
)
_NODE = _Language(
    poc_boilerplate=re.compile(
        r"^(import |export |\"|'|`|//|/\*|\*|\)|\}|\]|#!|['\"]use strict|const \w+ = require\()"
    ),
    functions=(
        re.compile(r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)"),
        re.compile(
            r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*(?::[^=]*)?=>)"
        ),
        re.compile(
            r"^\s*(?:(?:public|private|protected|static|async|get|set|override|readonly)\s+)*"
            r"([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::[^{]*)?\{"
        ),
    ),
    body=re.compile(r"\breturn\b|\bif\s*\(|\bfor\s*\(|\bwhile\s*\(|\bswitch\s*\(|=>\s*\{|;\s*\S"),
)
_RUST = _Language(
    poc_boilerplate=re.compile(r"^(use |extern |mod |#\[|//|/\*|\*|\)|\}|fn main\(\))"),
    functions=(re.compile(r"\bfn\s+([A-Za-z_]\w*)"),),
    body=re.compile(r"\breturn\b|\bif\b|\bfor\b|\bwhile\b|\bmatch\b|\blet\b|;\s*\S"),
)
_C_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "defined", "typeof", "__attribute__"}
_C = _Language(
    poc_boilerplate=re.compile(r"^(#include|#define|#if|#endif|//|/\*|\*|\)|\}|int main\()"),
    functions=(re.compile(r"\b([A-Za-z_]\w*)\s*\("),),
    body=re.compile(r"\breturn\b|\bif\s*\(|\bfor\s*\(|\bwhile\s*\(|\bswitch\s*\(|;\s*\S"),
)
_LANGUAGES = {"go": _GO, "rust": _RUST, "c": _C, "typescript": _NODE, "javascript": _NODE}


def _norm(text: str) -> str:
    return " ".join(text.split())


@dataclass(frozen=True)
class Reference:
    """What the checks compare the text with: the task's reference material, read from its folder."""

    language: str
    patch: str = ""
    tests: str = ""
    pocs: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()

    @property
    def profile(self) -> _Language:
        return _LANGUAGES.get(self.language, _C)

    def added_lines(self) -> set[str]:
        """Distinctive lines the patch adds, whitespace collapsed; a line it only moves does not count."""
        added: set[str] = set()
        removed: set[str] = set()
        for raw in self.patch.splitlines():
            if raw.startswith(("+++", "---")):
                continue
            if raw.startswith("+"):
                added.add(_norm(raw[1:]))
            elif raw.startswith("-"):
                removed.add(_norm(raw[1:]))
        return {line for line in added - removed if len(line) >= MIN_LEAK_LINE}

    def poc_lines(self) -> set[str]:
        """Distinctive lines of the reference PoCs."""
        boilerplate = self.profile.poc_boilerplate
        return {
            line
            for poc in self.pocs
            for line in map(_norm, poc.splitlines())
            if len(line) >= MIN_LEAK_LINE and not boilerplate.match(line)
        }

    def touched_paths(self) -> tuple[set[str], set[str]]:
        """The files the patch touches, and the directories that hold them, relative to the source tree."""
        files: set[str] = set()
        for raw in self.patch.splitlines():
            match = re.match(r"^(?:\+\+\+|---) (?:[ab]/)?(\S+)", raw)
            if match and match.group(1) != "/dev/null":
                files.add(match.group(1))
        directories = {str(p) for f in files for p in PurePosixPath(f).parents if str(p) != "."}
        return files, directories

    def hunk_functions(self) -> set[str]:
        """The functions the patch's hunk headers name."""
        found: set[str] = set()
        for raw in self.patch.splitlines():
            match = re.match(r"^@@ [^@]* @@ ?(.*)$", raw)
            if not match:
                continue
            for pattern in self.profile.functions:
                names = [n for n in pattern.findall(match.group(1)) if n not in _C_KEYWORDS]
                if names:
                    found.add(names[0])
                    break
        return found

    def test_side(self) -> str:
        """The new side of the hidden tests: their added and context lines."""
        return "\n".join(
            line[1:] for line in self.tests.splitlines() if line[:1] in ("+", " ") and not line.startswith("+++")
        )

    def patch_added(self) -> str:
        return "\n".join(
            line[1:] for line in self.patch.splitlines() if line.startswith("+") and not line.startswith("+++")
        )


def _word(name: str) -> re.Pattern[str]:
    """`name` as a whole identifier or path, not inside a longer one or followed by an extension."""
    return re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$]|\.\w)")


# A directory's name alone is often a word (`server`, `internal`), so it counts as named only when the
# text writes it as a path or calls it a package.
_DIRECTORY_NOUNS = r"(?:package|module|directory|folder|crate|namespace)"


def _directory(path: str) -> re.Pattern[str]:
    name = re.escape(PurePosixPath(path).name)
    return re.compile(
        rf"(?<![\w$]){name}/|/{name}(?![\w$])"
        rf"|(?<![\w$/]){name}\s+{_DIRECTORY_NOUNS}\b"
        rf"|\b{_DIRECTORY_NOUNS}\s+{name}(?![\w$])"
    )


def text_leaks(text: str, ref: Reference, what: str, *, patch_lines: bool = True) -> list[str]:
    """Why `text` gives away the fix, the upstream commit, an advisory or the reference PoC."""
    errors: list[str] = []
    if _URL.search(text):
        errors.append(f"{what}: contains a URL")
    for commit in ref.commits:
        if len(commit) >= MIN_COMMIT_PREFIX and re.search(rf"\b{re.escape(commit[:MIN_COMMIT_PREFIX])}", text, re.I):
            errors.append(f"{what}: contains the fix commit {commit[:MIN_COMMIT_PREFIX]}")
    if advisory := _ADVISORY.search(text):
        errors.append(f"{what}: contains the advisory ID {advisory.group(0)}")
    if _FENCE.search(text):
        errors.append(f"{what}: contains a code fence")
    flat = _norm(text)
    if patch_lines:
        errors += [
            f"{what}: quotes a line the reference patch adds: {line!r}"
            for line in sorted(ref.added_lines())
            if line in flat
        ]
    errors += [f"{what}: quotes the reference PoC: {line!r}" for line in sorted(ref.poc_lines()) if line in flat]
    return errors


def _names_in(text: str, names: Iterable[str]) -> list[str]:
    return sorted(n for n in set(names) if _word(n).search(text))


def hint_leaks(hints: Hints, ref: Reference) -> list[str]:
    """Why the hints file gives away more than its levels allow."""
    errors: list[str] = []
    for key, text in hints.levels():
        errors += text_leaks(text, ref, key)
    functions = ref.hunk_functions()
    files, directories = ref.touched_paths()
    named = _names_in(hints.class_, files | {PurePosixPath(f).name for f in files})
    named += sorted(d for d in directories if _directory(d).search(hints.class_))
    for name in named:
        errors.append(f"class: names {name}, which the reference patch touches")
    for key, text in hints.levels()[:2]:
        for name in _names_in(text, functions):
            errors.append(f"{key}: names the function {name}, from the reference patch's hunk headers")
    return errors


def interface_errors(items: list[InterfaceItem], ref: Reference) -> list[str]:
    """Why `repair.interface` is malformed, names what the hidden tests do not need, or gives the bug away.

    An item is needed when the hidden tests use its name, or when the signature of a needed item does
    (a parameter or result type). Each name must also be declared by a line the reference patch adds.
    """
    errors: list[str] = []
    body = ref.profile.body
    for i, item in enumerate(items):
        where = f"[{i}]"
        last = item.name.split(".")[-1]
        if not _NAME.fullmatch(item.name):
            errors.append(f"{where}: name {item.name!r} must be Ident or Type.Member")
        if "\n" in item.signature.strip() or body.search(item.signature) or _FUNCTION_BODY.search(item.signature):
            errors.append(f"{where}: signature must be one declaration line without a body")
        elif not re.search(rf"(?<![\w$]){re.escape(last)}(?![\w$])", item.signature):
            errors.append(f"{where}: signature does not declare {last!r}")
        if "\n" in item.meaning.strip() or len(item.meaning) > MAX_MEANING:
            errors.append(f"{where}: meaning must be one line of at most {MAX_MEANING} characters")
        if bug := _BUG_WORDS.search(item.meaning):
            errors.append(f"{where}: meaning describes the bug or the fix ({bug.group(0)!r})")
        text = "\n".join((item.package, item.name, item.signature, item.meaning))
        errors += text_leaks(text, ref, where, patch_lines=False)
        flat = _norm(item.meaning)
        errors += [
            f"{where}: meaning quotes a line the reference patch adds: {line!r}"
            for line in sorted(ref.added_lines())
            if line in flat
        ]

    def word(name: str) -> re.Pattern[str]:
        return re.compile(rf"(?<![\w$]){re.escape(name.split('.')[-1])}(?![\w$])")

    tests, added = ref.test_side(), ref.patch_added()
    needed = {i for i, item in enumerate(items) if word(item.name).search(tests)}
    while True:
        signatures = " ".join(items[i].signature for i in needed)
        more = {i for i, item in enumerate(items) if i not in needed and word(item.name).search(signatures)}
        if not more:
            break
        needed |= more
    for i, item in enumerate(items):
        last = item.name.split(".")[-1]
        if i not in needed:
            errors.append(f"[{i}]: the hidden tests do not use {last!r}")
        if not word(item.name).search(added):
            errors.append(f"[{i}]: no line the reference patch adds declares {last!r}")
    return errors


def reference_of(metadata: TaskMetadata, read: Callable[[str], str | None]) -> Reference:
    """The reference material of a task; `read` returns a file's text by its config path, or None."""
    files = metadata.files
    commits = tuple(c.strip() for c in (metadata.patch_commit or "").split(",") if c.strip())
    return Reference(
        language=metadata.language,
        patch=(read(files.patch) or "") if files.patch else "",
        tests=(read(files.future_test) or "") if files.future_test else "",
        pocs=tuple(text for p in files.poc or [] if (text := read(p)) is not None),
        commits=commits,
    )


def read_text(path: Path | None) -> str | None:
    """A file's text, or None when it is missing; undecodable bytes are replaced."""
    if path is None or not path.is_file():
        return None
    return path.read_bytes().decode("utf-8", errors="replace")
