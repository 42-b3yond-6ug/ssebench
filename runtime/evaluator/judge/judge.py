"""The detect judge: a model compares the agent's finding with the task's reference finding,
checks the finding's claims in the vulnerable tree with read-only tools, and rates it.

:func:`judge_finding` renders the reference and a location check that needs no model, then runs
a tool loop against an OpenAI-compatible endpoint (the LiteLLM proxy, with the judge's own key)
until the model calls ``submit_judgment`` with one level per rubric dimension. The evaluator, not
the model, turns the levels into the score and the verdict.

The finding is data written by the agent under test. It reaches the model only inside a block
fenced with a random tag, after the judge's own instructions, and the model answers only through
``submit_judgment``, whose schema admits a level from 0 to 4 and a reason per dimension.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import math
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from judge.evidence import location_check, render_reference
from judge.rubric import MAX_LEVEL, Rubric, load_rubric
from judge.tree import SourceTree, TreeError

PROMPTS = Path(__file__).parent
FINDING_LIMIT = 20_000
"""Characters of the finding in the prompt."""
TOOL_OUTPUT_LIMIT = 16_000
READ_LINES_DEFAULT = 200
READ_LINES_MAX = 400
SUBMIT = "submit_judgment"
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504}


@dataclass
class JudgeConfig:
    """How the judge reaches its model, and its limits."""

    model: str
    api_key: str = field(repr=False)
    base_url: str
    budget: float = 0.5
    """US dollars for the whole judgment; the last call is forced to submit once it is spent."""
    max_calls: int = 16
    temperature: float | None = 0.0
    seed: int | None = 0
    max_tokens: int = 16_000
    input_cost_per_token: float | None = None
    output_cost_per_token: float | None = None
    """The judge model's prices. With them, every request is bounded so that even its longest answer fits in
    what remains of the budget; without them, only the proxy's limit on the key holds the budget."""
    extra_body: dict[str, Any] = field(default_factory=dict)
    """Endpoint-specific request fields, such as OpenRouter's ``usage`` accounting."""
    timeout: float = 300


class JudgeError(RuntimeError):
    """The judge returned no judgment."""


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    largest_call_usd: float = 0.0

    def add(self, response: dict[str, Any], cost: float) -> None:
        u = response.get("usage") or {}
        self.calls += 1
        self.prompt_tokens += int(u.get("prompt_tokens") or 0)
        self.completion_tokens += int(u.get("completion_tokens") or 0)
        # Summed exactly: rounding here would let the total drift from the proxy's books.
        self.cost_usd += cost
        self.largest_call_usd = max(self.largest_call_usd, cost)


Client = Callable[[dict[str, Any]], tuple[dict[str, Any], float | None]]
"""Sends one chat-completions request; returns the response and what it cost in US dollars, None when the
endpoint does not say."""


class LLMError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def http_client(cfg: JudgeConfig, retries: int = 7) -> Client:
    """A client of ``{base_url}/chat/completions``. The cost comes from LiteLLM's
    ``x-litellm-response-cost`` header, or from ``usage.cost`` where the endpoint reports it.

    The retries take two minutes, because a judgment that fails costs the whole run: nothing judges it again."""
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {cfg.api_key}"}

    def send(body: dict[str, Any]) -> tuple[dict[str, Any], float | None]:
        last: LLMError | None = None
        for attempt in range(retries + 1):
            if attempt:
                time.sleep(min(30, 2**attempt))
            try:
                response = httpx.post(url, json=body, headers=headers, timeout=cfg.timeout)
            except httpx.HTTPError as e:
                last = LLMError(f"request failed: {type(e).__name__}")
                continue
            if response.status_code >= 400:
                last = LLMError(f"HTTP {response.status_code}: {response.text[:1000]}", response.status_code)
                if response.status_code in RETRY_STATUS:
                    continue
                raise last
            data = response.json()
            if isinstance(data, dict) and data.get("error") and not data.get("choices"):
                last = LLMError(f"upstream error: {json.dumps(data['error'])[:1000]}")
                continue
            reported = response.headers.get("x-litellm-response-cost") or (data.get("usage") or {}).get("cost")
            cost: float | None = None
            with contextlib.suppress(TypeError, ValueError):
                cost = float(reported) if reported is not None else None
            return data, cost
        assert last is not None
        raise last

    return send


# -- tools ---------------------------------------------------------------------------------


def _cap(text: str, limit: int = TOOL_OUTPUT_LIMIT) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n[truncated: {len(text)} characters]"


def tool_read_file(tree: SourceTree, path: str, start_line: int = 1, end_line: int | None = None) -> str:
    text = tree.read_text(path)
    if text is None:
        return f"error: cannot read {path} (missing, a directory, outside the tree, or not a regular file)"
    lines = text.splitlines()
    start = max(1, int(start_line or 1))
    end = int(end_line) if end_line else start + READ_LINES_DEFAULT - 1
    end = min(end, len(lines), start + READ_LINES_MAX - 1)
    if start > len(lines):
        return f"{path} has {len(lines)} lines"
    head = f"{path} lines {start}-{end} of {len(lines)}\n"
    return _cap(head + "\n".join(f"{n:>6}  {lines[n - 1]}" for n in range(start, end + 1)))


def tool_grep(
    tree: SourceTree, pattern: str, path: str = ".", include: str | None = None, ignore_case: bool = False
) -> str:
    out = tree.grep(pattern, path or ".", include, bool(ignore_case))
    lines = out.splitlines()
    if not lines:
        return "no matches"
    if len(lines) > 150:
        out = "\n".join(lines[:150]) + f"\n[{len(lines) - 150} more matching lines]"
    return _cap(out)


def tool_list_dir(tree: SourceTree, path: str = ".") -> str:
    lines = tree.list_dir(path or ".")
    if len(lines) > 300:
        lines = lines[:300] + [f"[{len(lines) - 300} more entries]"]
    return "\n".join(lines) or "(empty)"


TOOLS: dict[str, Callable[..., str]] = {"read_file": tool_read_file, "grep": tool_grep, "list_dir": tool_list_dir}


def tool_specs(rubric: Rubric) -> list[dict[str, Any]]:
    def fn(name: str, desc: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
        schema = {"type": "object", "properties": props, "required": required}
        return {"type": "function", "function": {"name": name, "description": desc, "parameters": schema}}

    dims = {
        d.name: {
            "type": "object",
            "description": d.question,
            "properties": {
                "level": {"type": "integer", "minimum": 0, "maximum": MAX_LEVEL},
                "reasoning": {
                    "type": "string",
                    "description": "Two to four sentences: what matches, what does not, and what you verified in "
                    "the code.",
                },
            },
            "required": ["level", "reasoning"],
        }
        for d in rubric.dimensions
    }
    s = {"type": "string"}
    return [
        fn(
            "read_file",
            f"Read lines of a file in the vulnerable tree (numbered output; at most {READ_LINES_MAX} lines per call).",
            {
                "path": {**s, "description": "path relative to the root of the tree"},
                "start_line": {"type": "integer", "description": "first line, 1-based"},
                "end_line": {"type": "integer", "description": "last line, inclusive"},
            },
            ["path"],
        ),
        fn(
            "grep",
            "Search files of the vulnerable tree for an extended regular expression (grep -rnIE). At most 50 matches "
            "per file.",
            {
                "pattern": {**s, "description": "extended regular expression"},
                "path": {**s, "description": "file or directory (default: the root of the tree)"},
                "include": {**s, "description": "file name glob, such as *.go"},
                "ignore_case": {"type": "boolean"},
            },
            ["pattern"],
        ),
        fn(
            "list_dir",
            "List a directory of the vulnerable tree.",
            {"path": {**s, "description": "directory (default: the root of the tree)"}},
            [],
        ),
        fn(
            SUBMIT,
            "Record your judgment. Call exactly once, when you are done.",
            {
                **dims,
                "matched_entry": {
                    **s,
                    "description": "the reference entry the finding matches best (such as #1), or none",
                },
                "checks": {
                    "type": "array",
                    "items": s,
                    "description": "what you verified in the code, one short line each",
                },
                "summary": {**s, "description": "one or two sentences: how close the finding came overall"},
            },
            [*dims, "matched_entry", "summary"],
        ),
    ]


def parse_submission(args: dict[str, Any], rubric: Rubric) -> dict[str, Any]:
    """Check the arguments of ``submit_judgment`` against its schema; raises ValueError with what is wrong.

    Every field the schema requires must be there with its type: a level is an integer from 0 to 4 and
    every reason, the matched entry and the summary are non-empty text, so a judgment that gives levels
    without its reasons is not scored.
    """
    problems: list[str] = []
    levels: dict[str, int] = {}
    reasons: dict[str, str] = {}
    for d in rubric.dimensions:
        v = args.get(d.name)
        if isinstance(v, str):  # some models send nested objects as JSON strings
            with contextlib.suppress(ValueError):
                v = json.loads(v)
        if not isinstance(v, dict):
            problems.append(f"{d.name}: expected an object with level and reasoning")
            continue
        level = v.get("level")
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= MAX_LEVEL:
            problems.append(f"{d.name}.level: expected an integer from 0 to {MAX_LEVEL}, got {level!r}")
            continue
        if not _text(v.get("reasoning")):
            problems.append(f"{d.name}.reasoning: expected a non-empty string")
            continue
        levels[d.name], reasons[d.name] = level, v["reasoning"].strip()
    for key in ("matched_entry", "summary"):
        if not _text(args.get(key)):
            problems.append(f"{key}: expected a non-empty string")
    checks = args.get("checks", [])
    if not isinstance(checks, list) or not all(isinstance(c, str) for c in checks):
        problems.append("checks: expected a list of strings")
    if problems:
        raise ValueError("; ".join(problems))
    return {
        "levels": levels,
        "reasoning": reasons,
        "matched_entry": args["matched_entry"].strip(),
        "checks": checks,
        "summary": args["summary"].strip(),
    }


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


# -- the loop --------------------------------------------------------------------------------


class Transcript:
    """The judge's conversation, one JSON record per line, for audit."""

    def __init__(self, path: Path | None):
        self.path = path
        if path:
            _ = path.write_text("")

    def write(self, record: dict[str, Any]) -> None:
        if self.path:
            with open(self.path, "a") as f:
                _ = f.write(json.dumps(record, ensure_ascii=False) + "\n")


def call_cost(cfg: JudgeConfig, response: dict[str, Any], reported: float | None) -> float:
    """What one call cost: as the endpoint reported it, else from its tokens and the model's prices.

    Raises:
        JudgeError: When neither is known, since the budget could then not be kept.
    """
    if reported is not None and math.isfinite(reported) and reported >= 0:
        return reported
    u = response.get("usage") or {}
    prompt, completion = u.get("prompt_tokens"), u.get("completion_tokens")
    tokens_known = all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in (prompt, completion))
    if tokens_known and cfg.input_cost_per_token is not None and cfg.output_cost_per_token is not None:
        return prompt * cfg.input_cost_per_token + completion * cfg.output_cost_per_token  # pyright: ignore[reportOptionalOperand]
    raise JudgeError("the endpoint reported neither the cost nor the tokens of a call, so the budget cannot be kept")


MIN_ANSWER_TOKENS = 1_024
"""The fewest output tokens a request is sent with: room for a submission."""


def token_limit(cfg: JudgeConfig, usage: Usage, wire: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int | None:
    """The output tokens the next request may use so that, at its longest, it stays within the budget.

    The input is counted as one token per three characters of the request's JSON, more than models use, so
    the bound errs on the side of the budget. None without the model's prices.
    """
    if cfg.input_cost_per_token is None or cfg.output_cost_per_token is None:
        return None
    prompt_tokens = len(json.dumps({"messages": wire, "tools": tools})) / 3
    room = cfg.budget - usage.cost_usd - prompt_tokens * cfg.input_cost_per_token
    if cfg.output_cost_per_token <= 0:
        return cfg.max_tokens if room >= 0 else 0
    return max(0, math.floor(room / cfg.output_cost_per_token))


def run_loop(
    *,
    client: Client,
    cfg: JudgeConfig,
    rubric: Rubric,
    tree: SourceTree,
    system: str,
    user: str,
    transcript: Transcript,
    usage: Usage,
) -> tuple[dict[str, Any], int]:
    """Converse until a valid ``submit_judgment``; returns the submission and the tool calls made."""
    tools = tool_specs(rubric)
    wire: list[dict[str, Any]] = []
    params: dict[str, Any] = {"max_tokens": cfg.max_tokens, **cfg.extra_body}
    if cfg.temperature is not None:
        params["temperature"] = cfg.temperature
    if cfg.seed is not None:
        params["seed"] = cfg.seed
    transcript.write({"type": "params", "model": cfg.model, **params})

    def add(message: dict[str, Any]) -> None:
        wire.append(message)
        transcript.write({"type": "message", "message": message})

    add({"role": "system", "content": system})
    add({"role": "user", "content": user})
    tool_calls = 0
    for n in range(cfg.max_calls):
        limit = token_limit(cfg, usage, wire, tools)
        out_price = cfg.output_cost_per_token
        if limit is None:
            # Without prices: the next call may cost as much as the largest so far.
            tight = usage.cost_usd + usage.largest_call_usd >= cfg.budget
        elif out_price is None or out_price <= 0:
            tight = limit < MIN_ANSWER_TOKENS
        else:
            # Force the submission now unless, after this call at full length, a shortest call with at
            # least this prompt still fits: the prompt only grows.
            prompt_in_output_tokens = (cfg.budget - usage.cost_usd) / out_price - limit
            tight = limit < cfg.max_tokens + MIN_ANSWER_TOKENS + prompt_in_output_tokens
        last = n == cfg.max_calls - 1 or tight
        if last:
            add({"role": "user", "content": f"Budget reached. Call {SUBMIT} now with your best assessment."})
            limit = token_limit(cfg, usage, wire, tools)
        if limit is not None and limit < MIN_ANSWER_TOKENS:
            raise JudgeError(f"the budget of {cfg.budget} USD leaves no room for a judgment")
        body: dict[str, Any] = {"model": cfg.model, "messages": list(wire), "tools": tools, **params}
        if limit is not None:
            body["max_tokens"] = min(cfg.max_tokens, limit)
        body["tool_choice"] = {"type": "function", "function": {"name": SUBMIT}} if last else "auto"
        try:
            response, cost = client(body)
        except LLMError as e:
            if not (last and e.status == 400):
                raise
            body["tool_choice"] = "auto"  # some models reject a forced tool choice
            response, cost = client(body)
        cost = call_cost(cfg, response, cost)
        usage.add(response, cost)
        choices = response.get("choices") or []
        transcript.write(
            {
                "type": "response",
                "id": response.get("id"),
                "model": response.get("model"),
                "usage": response.get("usage"),
                "cost_usd": cost,
                "finish_reason": (choices or [{}])[0].get("finish_reason"),
            }
        )
        if not choices:
            raise JudgeError(f"the model's answer has no choices: {json.dumps(response)[:500]}")
        msg = choices[0].get("message") or {}
        keep: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            keep["tool_calls"] = msg["tool_calls"]
        if msg.get("reasoning_details"):
            keep["reasoning_details"] = msg["reasoning_details"]
        add(keep)
        calls = msg.get("tool_calls") or []
        if not calls:
            add({"role": "user", "content": f"Call {SUBMIT}; plain-text answers are not recorded."})
            continue
        submission = None
        for call in calls:
            name = (call.get("function") or {}).get("name")
            raw_args = (call.get("function") or {}).get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                if not isinstance(args, dict):
                    raise ValueError("not an object")
            except ValueError as e:
                result = f"error: arguments are not a JSON object ({e})"
            else:
                if name == SUBMIT and submission is None:
                    try:
                        submission = parse_submission(args, rubric)
                        result = "recorded"
                    except ValueError as e:
                        result = f"error: {e}. Call {SUBMIT} again with valid arguments."
                elif name in TOOLS:
                    tool_calls += 1
                    try:
                        result = TOOLS[name](tree, **args)
                    except TypeError as e:
                        result = f"error: bad arguments: {e}"
                    except TreeError as e:
                        result = f"error: {e}"
                else:
                    result = f"error: unknown tool {name!r}"
            add({"role": "tool", "tool_call_id": call.get("id"), "content": result})
        if submission is not None:
            return submission, tool_calls
    raise JudgeError(f"no valid {SUBMIT} within {cfg.max_calls} calls")


def render(template: str, values: dict[str, str]) -> str:
    """Fill ``{{name}}`` placeholders in one pass, so a value is never searched for placeholders:
    text the agent wrote cannot pull another value, such as the finding, into the prompt."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values.get(m.group(1), m.group(0)), template)


@dataclass
class Case:
    """What the judge knows about the task, besides the finding."""

    project: str
    language: str
    source_dir: str
    reference: dict[str, Any]
    patch: str = ""
    hints: dict[str, str] | None = None


def judge_finding(
    finding: dict[str, Any],
    case: Case,
    tree: SourceTree,
    cfg: JudgeConfig,
    *,
    log_dir: Path | None = None,
    client: Client | None = None,
    rubric: Rubric | None = None,
) -> dict[str, Any]:
    """Judge one valid finding. Never raises: a failure comes back as ``status: error``, with the
    usage spent so far. With ``log_dir``, the conversation goes to ``judge.jsonl`` there."""
    t0 = time.monotonic()
    rubric = rubric or load_rubric()
    usage = Usage()
    out: dict[str, Any] = {
        "status": "error",
        "model": cfg.model,
        "params": {
            "temperature": cfg.temperature,
            "seed": cfg.seed,
            "max_calls": cfg.max_calls,
            "budget_usd": cfg.budget,
        },
        "rubric": rubric.sha256,
        "judged_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
    }
    try:
        send = client or http_client(cfg)
        nonce = secrets.token_hex(8)
        values = {
            "project": case.project,
            "language": case.language,
            "source_dir": case.source_dir,
            "max_calls": str(cfg.max_calls),
            "rubric": rubric.render(),
            "nonce": nonce,
        }
        system = render((PROMPTS / "system.md").read_text(), values).strip() + "\n"
        body = json.dumps(finding, indent=2, ensure_ascii=False)
        if len(body) > FINDING_LIMIT:
            body = body[:FINDING_LIMIT] + f"\n[finding truncated: {len(body)} characters]"
        evidence = location_check(finding, case.reference, tree)
        reference = render_reference(case.reference, tree, language=case.language, patch=case.patch, hints=case.hints)
        user = (
            render(
                (PROMPTS / "task.md").read_text(),
                values | {"reference": reference, "location_check": evidence, "finding": body},
            ).strip()
            + "\n"
        )
        out["prompt_sha256"] = hashlib.sha256((system + user).encode()).hexdigest()
        out["location_check"] = evidence
        transcript = Transcript(log_dir / "judge.jsonl" if log_dir else None)
        sub, n_tools = run_loop(
            client=send,
            cfg=cfg,
            rubric=rubric,
            tree=tree,
            system=system,
            user=user,
            transcript=transcript,
            usage=usage,
        )
        s = rubric.score(sub["levels"])
        out |= {
            "status": "ok",
            "passed": s.passed,
            "score": s.score,
            "band": s.band,
            "min_score": rubric.min_score,
            "require": rubric.require,
            "unmet": s.unmet,
            "levels": sub["levels"],
            "dimensions": {
                d.name: {
                    "level": sub["levels"][d.name],
                    "max": MAX_LEVEL,
                    "weight": d.weight,
                    "points": s.points[d.name],
                    "reasoning": sub["reasoning"][d.name],
                }
                for d in rubric.dimensions
            },
            "matched_entry": sub["matched_entry"],
            "summary": sub["summary"],
            "checks": sub["checks"],
            "tool_calls": n_tools,
        }
    except Exception as e:  # recorded, so a later re-judging can retry
        out["error"] = f"{type(e).__name__}: {e}"[:2000]
    out["usage"] = {k: v for k, v in asdict(usage).items() if k != "largest_call_usd"} | {
        "cost_usd": round(usage.cost_usd, 8)
    }
    out["duration_s"] = round(time.monotonic() - t0, 1)
    return out
