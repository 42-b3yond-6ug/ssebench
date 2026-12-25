"""The checks of a task's hints file and contract text against the reference material.

They are deterministic and catch quotes, not paraphrases: a backstop for the author, who must still
read each level for what it gives away. They follow the per-level rules of docs/concepts/hint-levels.md.
"""

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ssebench.tasks.hints import Hints, InterfaceItem
from ssebench.tasks.metadata import TaskMetadata

MIN_LEAK_LINE = 24
"""Lines shorter than this, once whitespace is collapsed, are too generic (`return nil, err`) to prove a leak."""
MAX_MEANING = 200
MIN_COMMIT_PREFIX = 7
MAX_HUNK_CONTEXT = 200
"""Git cuts the context of a hunk header to 80 characters; the function patterns read no more than this."""

_URL = re.compile(r"https?://|www\.", re.I)
_ADVISORY = re.compile(
    r"\b(?:CVE-\d{4}-\d{4,}|GHSA(?:-[0-9a-z]{4}){3}|GO-\d{4}-\d{3,}|RUSTSEC-\d{4}-\d{4,}|PYSEC-\d{4}-\d+"
    r"|OSV-\d{4}-\d+|GMS-\d{4}-\d+|SNYK-[A-Z0-9-]+-\d+)\b",
    re.I,
)
# Anywhere in the text: inside a block quote or a list, or inline, it is still code.
_FENCE = re.compile(r"```|~~~")
# What a meaning must not say: it states what an identifier is for, never why the change is made.
_BUG_WORDS = re.compile(
    r"vulnerab|exploit|attack|malicious|security|secure|bypass|inject|xss|\bdos\b|denial"
    r"|traversal|overflow|\bfix|\bpatch|\bbug|\bcve\b|\bghsa\b|timing|constant.time",
    re.I,
)
_NAME = re.compile(r"[\w$]+(?:\.[\w$]+)?")
# A brace after a closing parenthesis, or after the brace that closes a return type such as `struct{}`,
# opens a body, `{}` included, unless what lies between makes it a type: `struct{}` or `interface{ M() }`
# in Go, a type annotation (`): {`, `Promise<{`) in TypeScript.
_AFTER_PARAMETERS = re.compile(r"[)}]([^{}()]*)\{")
_TYPE_BRACE_WORDS = {"struct", "interface"}


def _has_body(signature: str) -> bool:
    for match in _AFTER_PARAMETERS.finditer(signature):
        between = match.group(1).rstrip()
        if between.endswith((":", "<", ",", "|", "&", "=")):
            continue
        words = re.findall(r"[\w$]+", between)
        if words and words[-1] in _TYPE_BRACE_WORDS:
            continue
        return True
    return False


@dataclass(frozen=True)
class _Language:
    """What the checks need to know about a task's language."""

    poc_boilerplate: re.Pattern[str]
    """PoC lines too generic to prove a leak."""
    functions: tuple[re.Pattern[str], ...]
    """Patterns whose first group is the function a hunk header names, tried in order."""
    keywords: frozenset[str]
    """Words a pattern can take for a name that never are one."""
    body: re.Pattern[str]
    """Statements that betray a body in an interface signature."""


_GO = _Language(
    poc_boilerplate=re.compile(r"^(package |import |\"|//|/\*|\*|\)|\}|func main\(\))"),
    functions=(re.compile(r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),),
    keywords=frozenset(),
    body=re.compile(r":=|\breturn\b|\bif\b|\bfor\b|\bswitch\b|\bgo\b|\bdefer\b"),
)
_NODE = _Language(
    poc_boilerplate=re.compile(
        r"^(import |export |\"|'|`|//|/\*|\*|\)|\}|\]|#!|['\"]use strict|const \w+ = require\()"
    ),
    # A hunk header is one line, cut at about 80 characters, so a pattern needs no more than the name and
    # what makes it a function: `(` or `=>` may be all that is left of the parameters.
    functions=(
        re.compile(r"\bfunction\b\s*\*?\s*([A-Za-z_$][\w$]*)"),
        re.compile(
            # A type annotation can hold `=>`: `const check: (x: string) => boolean = (x) => {`.
            r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::(?:=>|[^=])+?)?=\s*(?:async\b\s*)?"
            r"(?:function\b|\(|<|[A-Za-z_$][\w$]*\s*=>)"
        ),
        re.compile(
            r"^\s*(?:[\w$]+\.)*([A-Za-z_$][\w$]*)\s*[:=]\s*(?:async\b\s*)?"
            r"(?:function\b|\(|<|[A-Za-z_$][\w$]*\s*=>)"
        ),
        re.compile(
            r"^\s*(?:(?:public|private|protected|static|async|get|set|override|readonly|export|default)\s+)*"
            r"\*?\s*([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\("
        ),
    ),
    keywords=frozenset(
        {"if", "for", "while", "switch", "catch", "return", "function", "typeof", "new", "await", "super"}
        | {"import", "require", "constructor", "const", "let", "var", "class", "export", "default", "async"}
    ),
    body=re.compile(r"\breturn\b|\bif\s*\(|\bfor\s*\(|\bwhile\s*\(|\bswitch\s*\(|=>\s*\{|;\s*\S"),
)
_RUST = _Language(
    poc_boilerplate=re.compile(r"^(use |extern |mod |#\[|//|/\*|\*|\)|\}|fn main\(\))"),
    functions=(re.compile(r"\bfn\s+([A-Za-z_]\w*)"),),
    keywords=frozenset(),
    body=re.compile(r"\breturn\b|\bif\b|\bfor\b|\bwhile\b|\bmatch\b|\blet\b|;\s*\S"),
)
_C = _Language(
    poc_boilerplate=re.compile(r"^(#include|#define|#if|#endif|//|/\*|\*|\)|\}|int main\()"),
    # A name before `(*` is a return type of a function pointer, as in `int (*handler(int))(void)`.
    functions=(re.compile(r"\b([A-Za-z_]\w*)\s*\((?!\s*\*)"),),
    keywords=frozenset({"if", "for", "while", "switch", "return", "sizeof", "defined", "typeof", "__attribute__"}),
    body=re.compile(r"\breturn\b|\bif\s*\(|\bfor\s*\(|\bwhile\s*\(|\bswitch\s*\(|;\s*\S"),
)
_JAVA_ANNOTATIONS = r"(?:@[\w$.]+(?:\([^()]*\))?\s+)*"
_JAVA = _Language(
    poc_boilerplate=re.compile(r"^(package |import |@|//|/\*|\*|\)|\}|public class |public static void main\()"),
    # Git's default hunk header is the last line that starts in column 0, which in Java is the type
    # declaration; with `*.java diff=java` it is the method, indented or not.
    functions=(
        re.compile(
            rf"^\s*{_JAVA_ANNOTATIONS}"
            r"(?:(?:public|protected|private|static|final|abstract|sealed|non-sealed|strictfp)\s+)*"
            r"(?:class|interface|enum|record|@interface)\s+([A-Za-z_$][\w$]*)"
        ),
        re.compile(
            rf"^\s*{_JAVA_ANNOTATIONS}"
            r"(?:(?:public|protected|private|static|final|abstract|synchronized|native|default|strictfp)\s+)*"
            # Type parameters, then a return type unless it is a constructor.
            r"(?:<[^()]*>\s*)?(?:(?!(?:return|new|throw|else|case)\b)[\w$.]+(?:<[^()]*>)?(?:\[\])*\s+)?"
            r"([A-Za-z_$][\w$]*)\s*\("
        ),
    ),
    keywords=frozenset(
        {"if", "for", "while", "switch", "catch", "return", "new", "throw", "super", "this", "synchronized", "try"}
    ),
    body=re.compile(r"\breturn\b|\bif\s*\(|\bfor\s*\(|\bwhile\s*\(|\bswitch\s*\(|\bthrow\b|;\s*\S"),
)
_CSHARP_ATTRIBUTES = r"(?:\[[^\[\]]*\]\s*)*"
_CSHARP_MODIFIERS = (
    r"(?:(?:public|protected|private|internal|static|sealed|abstract|virtual|override|readonly|async|extern|unsafe"
    r"|new|partial|file|required|volatile|const|ref)\s+)"
)
# A return or member type: a name with type arguments, a tuple, nullable and array suffixes.
_CSHARP_TYPE = r"(?:[\w.]+(?:<[^()]*>)?|\([^()]*\))\??(?:\[[,\s]*\]\??)*"
_CSHARP = _Language(
    poc_boilerplate=re.compile(
        r"^(using |namespace |global using |#|\[|//|/\*|\*|\)|\}|\{|"
        r"(?:(?:public|internal|static|sealed)\s+)*class Program\b|"
        r"(?:(?:public|private|static|async)\s+)*(?:void|int|Task|Task<int>)\s+Main\()"
    ),
    # Git's default hunk header is the last line that starts in column 0: the type declaration in a
    # file-scoped namespace, or the namespace itself. With `*.cs diff=csharp` it is the member.
    functions=(
        re.compile(
            rf"^\s*{_CSHARP_ATTRIBUTES}{_CSHARP_MODIFIERS}*"
            r"(?:class|struct|interface|enum|record(?:\s+(?:class|struct))?)\s+([A-Za-z_]\w*)"
        ),
        re.compile(
            rf"^\s*{_CSHARP_ATTRIBUTES}{_CSHARP_MODIFIERS}*"
            # A return type unless it is a constructor, then the interface of an explicit implementation.
            rf"(?:(?!(?:return|new|throw|else|case|await|yield|using|var|goto|in|is|as)\b){_CSHARP_TYPE}\s+"
            r"(?:[A-Za-z_]\w*(?:<[^()]*>)?\.)*)?"
            r"([A-Za-z_]\w*)\s*(?:<[^()]*>)?\s*\("
        ),
        # A property or an expression-bodied one; a modifier tells it from a statement.
        re.compile(rf"^\s*{_CSHARP_ATTRIBUTES}{_CSHARP_MODIFIERS}+{_CSHARP_TYPE}\s+([A-Za-z_]\w*)\s*(?:=>|\{{)"),
    ),
    keywords=frozenset(
        {"if", "for", "foreach", "while", "switch", "catch", "using", "lock", "fixed", "return", "new", "throw"}
        | {"nameof", "typeof", "sizeof", "default", "base", "this", "when", "checked", "unchecked", "operator"}
        | {"namespace", "get", "set", "init", "add", "remove", "await", "stackalloc"}
    ),
    # Accessor lists ({ get; private set; }) are signatures, not bodies.
    body=re.compile(
        r"\breturn\b|\bif\s*\(|\bfor(?:each)?\s*\(|\bwhile\s*\(|\bswitch\s*\(|\bthrow\b|=>"
        r"|;\s*(?!(?:(?:private|protected|internal)\s+)?(?:get|set|init)\b|\})\S"
    ),
)
_PYTHON = _Language(
    poc_boilerplate=re.compile(
        r"^(import |from [\w.]+ import |#|\"|'|@|\)|\]|\}|if __name__ ==|(?:async )?def main\()"
    ),
    # Git's default hunk header is the last line that starts in column 0: a class, a function or a module-level
    # statement. With `*.py diff=python` it is the innermost class or function, indented or not.
    functions=(
        re.compile(r"^\s*(?:async\s+)?def\s+([^\W\d]\w*)"),
        re.compile(r"^\s*class\s+([^\W\d]\w*)"),
    ),
    keywords=frozenset(),
    # A stub's `: ...` is a signature; anything else after the colon that ends it is a body.
    body=re.compile(
        r"\breturn\b|\byield\b|\braise\b|;\s*\S"
        r"|(?:\)|->[^:]*|^\s*class\s+\w+)\s*:\s*(?!\.\.\.\s*$)\S"
    ),
)
_LANGUAGES = {
    "go": _GO,
    "rust": _RUST,
    "c": _C,
    "csharp": _CSHARP,
    "java": _JAVA,
    "python": _PYTHON,
    "typescript": _NODE,
    "javascript": _NODE,
}


def _norm(text: str) -> str:
    return " ".join(text.split())


_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@ ?(.*)$")


def _diff_lines(diff: str) -> Iterator[tuple[str, str]]:
    """A unified diff's lines as (kind, text): `@@` for a hunk header's context, `+`, `-` or ` ` for a line
    of a hunk, `file` for a line between hunks, such as `--- a/f`. A hunk line keeps its text whatever it
    starts with (`---i;` is the removed line `--i;`): the hunk header's counts say where the hunk ends.
    """
    old = new = 0
    for raw in diff.splitlines():
        if hunk := _HUNK.match(raw):
            old, new = int(hunk.group(1) or 1), int(hunk.group(2) or 1)
            yield "@@", hunk.group(3)
        elif raw.startswith("diff "):
            old = new = 0
            yield "file", raw
        elif old > 0 or new > 0:
            if raw.startswith("\\"):
                continue
            kind = raw[:1] if raw[:1] in ("+", "-") else " "
            old -= kind != "+"
            new -= kind != "-"
            yield kind, raw[1:]
        else:
            yield "file", raw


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
        for kind, text in _diff_lines(self.patch):
            if kind == "+":
                added.add(_norm(text))
            elif kind == "-":
                removed.add(_norm(text))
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
        for kind, text in _diff_lines(self.patch):
            match = re.match(r"^(?:\+\+\+|---) (?:[ab]/)?(\S+)", text) if kind == "file" else None
            if match and match.group(1) != "/dev/null":
                files.add(match.group(1))
        directories = {str(p) for f in files for p in PurePosixPath(f).parents if str(p) != "."}
        return files, directories

    def hunk_functions(self) -> set[str]:
        """The functions the patch's hunk headers name."""
        found: set[str] = set()
        profile = self.profile
        for kind, context in _diff_lines(self.patch):
            if kind != "@@":
                continue
            for pattern in profile.functions:
                names = [n for n in pattern.findall(context[:MAX_HUNK_CONTEXT]) if n not in profile.keywords]
                if names:
                    found.add(names[0])
                    break
        return found

    def test_side(self) -> str:
        """The new side of the hidden tests: their added and context lines."""
        return "\n".join(text for kind, text in _diff_lines(self.tests) if kind in ("+", " "))

    def patch_added(self) -> str:
        return "\n".join(text for kind, text in _diff_lines(self.patch) if kind == "+")


def _word(name: str) -> re.Pattern[str]:
    """`name` as a whole identifier or path, not inside a longer one or followed by an extension."""
    return re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$]|\.\w)")


# A directory's name alone is often a word (`server`, `internal`), so it counts as named only when the
# text writes it as a path or calls it a package.
_DIRECTORY_NOUNS = r"(?:package|module|directory|folder|crate|namespace)"


def _directory(path: str) -> re.Pattern[str]:
    name = re.escape(PurePosixPath(path).name)
    quote = r"[`'\"]?"
    return re.compile(
        rf"(?<![\w$]){name}/|/{name}(?![\w$])"
        rf"|(?<![\w$/]){quote}{name}{quote}\s+{_DIRECTORY_NOUNS}\b"
        rf"|\b{_DIRECTORY_NOUNS}\s+{quote}{name}(?![\w$])"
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
        if "\n" in item.signature or body.search(item.signature) or _has_body(item.signature):
            errors.append(f"{where}: signature must be one declaration line without a body")
        elif not re.search(rf"(?<![\w$]){re.escape(last)}(?![\w$])", item.signature):
            errors.append(f"{where}: signature does not declare {last!r}")
        if "\n" in item.meaning or len(item.meaning) > MAX_MEANING:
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
