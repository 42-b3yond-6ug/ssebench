"""What the judge is shown besides the finding: the reference finding, rendered with the code it
points at, and the location check, which resolves each location the finding cites in the
vulnerable tree and relates it to the reference locations. Neither calls a model."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from judge.tree import SourceTree

PATCH_LIMIT = 16_000
"""Characters of the reference patch in the prompt."""
SNIPPET_LINES = 30
"""Code lines shown for each cited location."""
LINE_LIMIT = 400
"""Characters shown of a code line: a minified file has all its code on one, and the prompt has to fit the model."""
MAX_EVIDENCE_LOCATIONS = 8
"""Locations of a finding that the location check resolves."""

FENCES = {
    "go": "go",
    "c": "c",
    "c++": "cpp",
    "cpp": "cpp",
    "csharp": "csharp",
    "java": "java",
    "python": "python",
    "rust": "rust",
    "typescript": "ts",
    "javascript": "js",
}
LOCATION_ROLES = ("root_cause", "entry_point", "trace", "related")
JS_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


# -- functions of a source file ----------------------------------------------------------


@dataclass(frozen=True)
class Function:
    name: str
    """The bare identifier."""
    display: str
    """``(*Recv).Name``, ``Class.method`` or the name."""
    start: int
    """First line, 1-based."""
    end: int
    """Last line, inclusive."""


_GO_FUNC = re.compile(r"^func\s+(?:\(\s*(?:\w+\s+)?(\*?\s*[\w.]+)(?:\[[^\]]*\])?\s*\)\s*)?(\w+)")


def go_functions(text: str) -> list[Function]:
    """Top-level functions of gofmt'd Go source, with their line spans."""
    lines = text.splitlines()
    out: list[Function] = []
    for i, line in enumerate(lines):
        m = _GO_FUNC.match(line)
        if not m:
            continue
        recv, name = m.group(1), m.group(2)
        display = f"({recv.replace(' ', '')}).{name}" if recv else name
        end = len(lines)
        stripped = line.rstrip()
        if stripped.endswith("}") and stripped.count("{") == stripped.count("}"):
            end = i + 1
        else:
            for j in range(i + 1, len(lines)):
                if lines[j].rstrip() == "}":
                    end = j + 1
                    break
        out.append(Function(name, display, i + 1, end))
    return out


_JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "function", "with", "do", "else"}
_JS_MODS = (
    r"(?:(?:export|default|declare|public|private|protected|static|async|override|readonly"
    r"|abstract|get|set)\s+)*"
)
_JS_DECLS = (
    # function name(  /  export default async function* name<T>(
    re.compile(rf"^\s*{_JS_MODS}function\s*\*?\s*([\w$]+)\s*[(<]"),
    # const name = (…) =>  /  const name = async function  /  const name: T = x =>
    re.compile(
        rf"^\s*{_JS_MODS}(?:const|let|var)\s+([\w$]+)\s*(?::[^=]+)?=\s*(?:async\s+)?"
        r"(?:function\b|\([^)]*\)?\s*$|\([^)]*\)\s*(?::[^=]+)?=>|[\w$]+\s*=>)"
    ),
    # method(…) {  /  async *method<T>(  /  name = async (…) => {  (class members)
    re.compile(rf"^\s*{_JS_MODS}\*?\s*([\w$]+)\s*(?:<[^>]*>)?\s*\((?:[^;]*\)\s*(?::[^;{{]+)?\{{\s*$|[^)]*$)"),
    re.compile(rf"^\s*{_JS_MODS}([\w$]+)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[\w$]+)\s*(?::[^=]+)?=>"),
)
_JS_CLASS = re.compile(rf"^\s*{_JS_MODS}class\s+([\w$]+)")


def _js_block_end(lines: list[str], start: int) -> int | None:
    """0-based line where the block opened at or after ``start`` closes; None if the declaration
    ends (``;``) before any ``{``. Skips strings and comments. Braces inside parentheses before the
    body (a default ``= {}`` parameter) do not open it."""
    depth, opened, parens = 0, False, 0
    in_block_comment = False
    for i in range(start, len(lines)):
        line, j, quote = lines[i], 0, None
        while j < len(line):
            ch = line[j]
            if in_block_comment:
                if line.startswith("*/", j):
                    in_block_comment, j = False, j + 1
            elif quote:
                if ch == "\\":
                    j += 1
                elif ch == quote:
                    quote = None
            elif line.startswith("//", j):
                break
            elif line.startswith("/*", j):
                in_block_comment, j = True, j + 1
            elif ch in "'\"`":
                quote = ch
            elif not opened and ch in "()":
                parens += 1 if ch == "(" else -1
            elif not opened and parens > 0:
                pass
            elif ch == "{":
                depth, opened = depth + 1, True
            elif ch == "}":
                depth -= 1
                if opened and depth == 0:
                    return i
            elif ch == ";" and not opened and depth == 0:
                return None
            j += 1
        if not opened and i - start >= 15:
            return None
    return len(lines) - 1 if opened else None


def js_functions(text: str) -> list[Function]:
    """Functions, methods and arrow-function bindings in TypeScript or JavaScript source, innermost
    first, so :func:`enclosing` finds the closest one."""
    lines = text.splitlines()
    classes: list[tuple[str, int, int]] = []
    found: list[tuple[str, int, int]] = []
    for i, line in enumerate(lines):
        if m := _JS_CLASS.match(line):
            end = _js_block_end(lines, i)
            if end is not None:
                classes.append((m.group(1), i + 1, end + 1))
            continue
        for pat in _JS_DECLS:
            m = pat.match(line)
            if m and m.group(1) not in _JS_KEYWORDS:
                end = _js_block_end(lines, i)
                found.append((m.group(1), i + 1, (end if end is not None else i) + 1))
                break
    out: list[Function] = []
    for name, start, end in found:
        owner = [c for c in classes if c[1] < start <= c[2]]
        display = f"{min(owner, key=lambda c: c[2] - c[1])[0]}.{name}" if owner else name
        out.append(Function(name, display, start, end))
    return sorted(out, key=lambda f: (f.end - f.start, f.start))


def functions(path: str, text: str) -> list[Function]:
    """The functions of one source file, for the languages the location check knows."""
    if path.endswith(".go"):
        return go_functions(text)
    if path.endswith(JS_EXTENSIONS):
        return js_functions(text)
    return []


def enclosing(funcs: list[Function], line: int) -> Function | None:
    return next((f for f in funcs if f.start <= line <= f.end), None)


MAX_LINE = 10_000_000
"""The largest line number a location may give; a larger one is not a line of any source file."""
_LINE_NUMBER = re.compile(r"(?<![0-9])[0-9]{1,8}(?![0-9])")


def parse_span(line: object) -> tuple[int, int] | None:
    """``120``, ``"120-134"``, ``"L120"``, ``"~120"`` -> (start, end); None without a usable number.

    The agent writes the value, so only ASCII runs of up to 8 digits up to :data:`MAX_LINE` count, and
    a run any longer is no number at all: converting it would cost the evaluator, or fail.
    """
    if isinstance(line, bool):
        return None
    if isinstance(line, int):
        return (line, line) if 0 < line <= MAX_LINE else None
    if not isinstance(line, str):
        return None
    nums = [n for n in (int(x) for x in _LINE_NUMBER.findall(line)) if 0 < n <= MAX_LINE]
    if not nums:
        return None
    if len(nums) >= 2 and nums[1] >= nums[0]:
        return nums[0], nums[1]
    return nums[0], nums[0]


def _ident(function: str) -> str | None:
    """The bare function name from ``(*Context).ClientIP``, ``Context.ClientIP()``, …"""
    ids = [w for w in re.findall(r"[A-Za-z_]\w*", function or "") if w != "func"]
    return ids[-1] if ids else None


def resolve_path(raw: str, files: list[str], source_dir: str) -> tuple[str | None, str]:
    """Map a finding's ``file`` onto a file of the tree; returns (path, note)."""
    p = str(raw or "").strip().strip("`'\"")
    p = re.sub(r":\d+(?:-\d+)?$", "", p)  # "context.go:803"
    if p.startswith(source_dir.rstrip("/") + "/"):
        p = p[len(source_dir.rstrip("/")) + 1 :]
    p = p.removeprefix("./")
    if p in set(files):
        return p, ""
    # Module-qualified (github.com/org/repo/pkg/x.go) or a bare suffix (x.go).
    longer = [f for f in files if p.endswith("/" + f)]
    if longer:
        best = max(longer, key=len)
        return best, f"resolved to {best}"
    shorter = [f for f in files if f.endswith("/" + p)]
    if len(shorter) == 1:
        return shorter[0], f"resolved to {shorter[0]}"
    if len(shorter) > 1:
        return None, f"ambiguous: {len(shorter)} files of the tree match"
    return None, "not found in the tree"


# -- rendering -------------------------------------------------------------------------------


def _snippet(lines: list[str], start: int, end: int, limit: int = SNIPPET_LINES) -> str:
    end = min(end, len(lines), start + limit - 1)
    shown = ((n, lines[n - 1]) for n in range(start, end + 1))
    return "\n".join(
        f"{n:>6}  {line[:LINE_LIMIT]}" + (f" [{len(line)} characters]" if len(line) > LINE_LIMIT else "")
        for n, line in shown
    )


def _fence(code: str, lang: str = "") -> str:
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{code}\n{ticks}"


def _indent(s: str, n: int) -> str:
    pad = " " * n
    return "\n".join(pad + line if line else line for line in s.splitlines())


def _fmt_loc(loc: dict[str, Any]) -> str:
    return f"`{loc.get('file')}:{loc.get('line')}`"


def _entries(reference: dict[str, Any]) -> list[dict[str, Any]]:
    entries = reference.get("entries")
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def reference_locations(reference: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(label, location) for every reference location, critical operations first."""
    out: list[tuple[str, dict[str, Any]]] = []
    entries = _entries(reference)
    for i, e in enumerate(entries, 1):
        if isinstance(op := e.get("critical_operation"), dict):
            out.append((f"critical operation #{i}", op))
    for i, e in enumerate(entries, 1):
        if isinstance(ep := e.get("entry_point"), dict):
            out.append((f"entry point #{i}", ep))
        for k, t in enumerate(e.get("trace") or [], 1):
            if isinstance(t, dict):
                out.append((f"trace step {k} #{i}", t))
    return out


def render_reference(
    reference: dict[str, Any],
    tree: SourceTree,
    *,
    language: str,
    patch: str = "",
    hints: dict[str, str] | None = None,
) -> str:
    """The reference finding as the judge reads it, with the reference patch and the hint text."""
    fence = FENCES.get(language.lower(), "")
    out = [
        f"- Weakness: {reference.get('cwe') or 'no CWE'}",
        f"- Root cause: {' '.join(str(reference.get('root_cause') or '').split())}",
    ]
    if trigger := reference.get("trigger"):
        out.append(f"- Trigger: {' '.join(str(trigger).split())}")
    out.append(f"- Confidence of its author: {reference.get('confidence') or 'not given'}")
    if notes := reference.get("notes"):
        out.append(f"- Author's notes: {' '.join(str(notes).split())}")
    first_op = None
    for i, e in enumerate(_entries(reference), 1):
        category = " / ".join(str(e[k]) for k in ("category", "category_detail") if e.get(k))
        out += ["", f"## Entry #{i} ({category})", ""]
        op = e.get("critical_operation")
        if isinstance(op, dict):
            if first_op is not None and op == first_op:
                out.append("- Critical operation: the same as entry #1.")
            else:
                first_op = first_op or op
                where = ""
                text = tree.read_text(str(op.get("file")))
                span = parse_span(op.get("line"))
                if text is not None and span:
                    f = enclosing(functions(str(op.get("file")), text), span[0])
                    if f:
                        where = f", in {f.display} (lines {f.start}-{f.end})"
                out.append(f"- Critical operation (the defect): {_fmt_loc(op)}{where}")
                out.append(f"  {op.get('desc', '')}")
                out.append(_indent(_fence(str(op.get("code", "")), fence), 2))
        if isinstance(ep := e.get("entry_point"), dict):
            out.append(f"- Entry point: {_fmt_loc(ep)}: {ep.get('desc', '')}")
        trace = [t for t in e.get("trace") or [] if isinstance(t, dict)]
        if trace:
            out.append("- Trace, entry point to critical operation:")
            for k, t in enumerate(trace, 1):
                out.append(f"  {k}. {_fmt_loc(t)}: {t.get('desc', '')}")
                out.append(_indent(_fence(str(t.get("code", "")), fence), 5))
    if hints:
        out += ["", "## Hint text of this task, by level", ""]
        out += [f"- Level {level}: {' '.join(str(text).split())}" for level, text in hints.items() if text]
    if patch:
        cut = ""
        if len(patch) > PATCH_LIMIT:
            patch, cut = patch[:PATCH_LIMIT], f"\n[reference patch truncated: {len(patch)} characters]"
        out += ["", "## The upstream fix (reference patch)", "", _fence(patch, "diff") + cut]
    return "\n".join(out)


def location_check(finding: dict[str, Any], reference: dict[str, Any], tree: SourceTree) -> str:
    """For each location the finding cites (up to 8): the file it resolves to, the enclosing
    function, how it relates to each reference location in that file, and the cited lines.

    This section is outside the finding's fenced block, so it repeats no text the agent wrote: only a
    role from :data:`LOCATION_ROLES`, a path of the tree, line numbers, and code and function names
    read from the pristine tree. The finding's own words stay in the block.
    """
    locs = [x for x in finding.get("locations") or [] if isinstance(x, dict)]
    if not locs:
        return "The finding lists no locations."
    ref_locs = reference_locations(reference)
    files = tree.files()
    out: list[str] = []
    for i, loc in enumerate(locs[:MAX_EVIDENCE_LOCATIONS], 1):
        fn = str(loc.get("function") or "")
        role = loc.get("role") if loc.get("role") in LOCATION_ROLES else "other" if loc.get("role") else "none"
        path, note = resolve_path(str(loc.get("file") or ""), files, tree.source_dir)
        cited = parse_span(loc.get("line"))
        lines_given = f"{cited[0]}-{cited[1]}" if cited else "none"
        out.append(f"[{i}] role={role} file={path or '(not resolved)'} lines={lines_given}")
        if path is None:
            out.append(f"    file: {note}")
            continue
        if note:
            out.append(f"    file: {note}")
        text = tree.read_text(path) or ""
        lines = text.splitlines()
        funcs = functions(path, text)
        span = parse_span(loc.get("line"))
        if span and span[0] > len(lines):
            out.append(f"    line: beyond the end of the file ({len(lines)} lines)")
            span = None
        enc = enclosing(funcs, span[0]) if span else None
        if span:
            where = f"in {enc.display} ({enc.start}-{enc.end})" if enc else "outside any function"
            out.append(f"    lines {span[0]}-{span[1]} are {where}")
        named = None
        if fn and funcs:
            ident = _ident(fn)
            named = next((f for f in funcs if f.name == ident), None)
            if named:
                out.append(f"    the named function is {named.display}, defined here at {named.start}-{named.end}")
            elif ident:
                out.append("    the named function is not defined in this file")
        same_file = [(label, r) for label, r in ref_locs if r.get("file") == path]
        rel: list[str] = []
        for label, r in same_file:
            rspan = parse_span(r.get("line"))
            if not rspan:
                continue
            rfunc = enclosing(funcs, rspan[0])
            gap = min(abs(span[0] - rspan[1]), abs(rspan[0] - span[1])) if span else None
            if span and span[0] <= rspan[1] and rspan[0] <= span[1]:
                rel.append(f"overlaps REF {label} ({rspan[0]}-{rspan[1]})")
            elif gap is not None and gap <= 15:
                rel.append(f"{gap} lines from REF {label} ({rspan[0]}-{rspan[1]})")
            elif rfunc and rfunc in (enc, named):
                rel.append(f"same function as REF {label} ({rfunc.display})")
        if not same_file:
            out.append("    relation to REF: no reference location in this file")
        else:
            out.append("    relation to REF: " + ("; ".join(rel) or "none nearby in this file"))
        show = span or ((named.start, named.end) if named else None)
        if show and lines:
            out.append(_indent(_fence(_snippet(lines, *show)), 4))
            if show[1] - show[0] + 1 > SNIPPET_LINES:
                out.append(f"    [showing {SNIPPET_LINES} of {show[1] - show[0] + 1} lines]")
    if len(locs) > MAX_EVIDENCE_LOCATIONS:
        out.append(f"[{len(locs) - MAX_EVIDENCE_LOCATIONS} more locations not checked]")
    return "\n".join(out)
