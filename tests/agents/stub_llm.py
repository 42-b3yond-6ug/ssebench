"""A stand-in for the LiteLLM proxy that answers every model call with "I'm done."

It speaks the three APIs the bundled agents use: Anthropic Messages (claude-code),
OpenAI Responses (codex) and OpenAI Chat Completions (opencode, pi), streaming or not,
with or without the /v1 prefix. Each request is logged to standard output as one
JSON line, so a test can tell which agent called what.

A Chat Completions request that offers the tool TOOL_CALL and holds no tool result yet
is answered with a call to it, so an agent that names the MCP server's test_patch that
way (pi) shows that it reaches the tool. That answer is long and reports a context that
fills GLM 5.3 Flash's window, so pi compacts its session before the next call unless
compaction is off. GET /v1/model/info describes the deployments of
MODEL_INFO, as the proxy does for the models of models/*.yaml.

With `--tools SOURCE`, the stub drives the agent's own tools instead: a request that
offers the tools of one of SCRIPTS gets the script's next call, chosen by the number of
tool results the request holds, and "I'm done." once the script is done. The calls
search the source tree at SOURCE, read a file and write and edit NOTE in it. Each
request's log line holds the tool results it carries, so a test can tell what the
agent's tools returned.

With `--run COMMAND`, the stub has the agent run that one command in its shell in the same way.
With `--search`, it calls a web search, by the name that the agent's own search tool has,
whether the request offers it or not. With both, it searches in a session that names a web
tool and has every other one run COMMAND. With `--ask`, it asks the user a question in the same way.

Like the proxy, the stub answers 403 to a model call with a field or a tool type that
`refusal` in images/litellm/ssebench_proxy.py does not take, and logs it as `refused`.

With `--refuse`, the stub rejects every model call with 401, as the proxy does for an
invalid key, so the model never answers.

    python stub_llm.py [PORT] [--tools SOURCE | --run COMMAND | --ask] [--search] [--refuse]   # default port 4000

Standard library only, and ssebench_proxy.py beside it: it runs in a plain Python image
on a network without internet access.
"""

from __future__ import annotations

import json
import re
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from ssebench_proxy import refusal

ANSWER = "I'm done."
TOOL_CALL = "mcp__ssebench__test_patch"
NOTE = "ssebench-tools.txt"
# Searches with the commands the agent's shell offers, as the agent's user; each
# output line names the command that printed it.
SEARCH = (
    "echo user=$(id -un); grep -rl 'func Get(' --include='*.go' . | sed 's/^/grep=/'; "
    "find . -name gjson.go | sed 's/^/find=/'; rg -l 'func Get\\(' . | sed 's/^/rg=/'"
)


def apply_patch(body: str) -> str:
    """A command for codex's shell, which takes apply_patch as a command and runs it itself."""
    return f"apply_patch <<'EOF'\n*** Begin Patch\n{body}*** End Patch\nEOF\n"


def scripts(source: str) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """Each agent's tool calls, by the name of a tool that only that agent offers."""
    note = f"{source}/{NOTE}"
    return {
        # opencode, before pi, whose tool names it shares. Its bash tool tells the model to keep
        # scratch files in /tmp/opencode.
        "glob": [
            ("bash", {"command": SEARCH}),
            ("read", {"filePath": f"{source}/gjson.go", "limit": 3}),
            ("write", {"filePath": note, "content": "written\n"}),
            ("edit", {"filePath": note, "oldString": "written", "newString": "edited"}),
            ("glob", {"pattern": "**/gjson.go"}),
            ("grep", {"pattern": "func Get\\(", "include": "*.go"}),
            ("write", {"filePath": "/tmp/opencode/scratch.txt", "content": "scratch-ok\n"}),
            ("bash", {"command": "cat /tmp/opencode/scratch.txt"}),
        ],
        # claude-code
        "Bash": [
            ("Bash", {"command": SEARCH, "description": "Search the source"}),
            ("Read", {"file_path": f"{source}/gjson.go", "limit": 3}),
            ("Write", {"file_path": note, "content": "written\n"}),
            ("Edit", {"file_path": note, "old_string": "written", "new_string": "edited"}),
        ],
        # codex
        "exec_command": [
            ("exec_command", {"cmd": SEARCH}),
            ("exec_command", {"cmd": "sed -n 1,3p gjson.go"}),
            ("exec_command", {"cmd": apply_patch(f"*** Add File: {NOTE}\n+written\n")}),
            ("exec_command", {"cmd": apply_patch(f"*** Update File: {NOTE}\n@@\n-written\n+edited\n")}),
        ],
        # pi
        "bash": [
            ("bash", {"command": SEARCH, "timeout": None}),
            ("read", {"path": "gjson.go", "offset": None, "limit": 3}),
            ("write", {"path": NOTE, "content": "written\n"}),
            ("edit", {"path": NOTE, "edits": [{"oldText": "written", "newText": "edited"}]}),
        ],
    }


def shell_scripts(command: str) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """As `scripts`, with `command` in each agent's shell as the only call."""
    return {
        "glob": [("bash", {"command": command})],
        "Bash": [("Bash", {"command": command, "description": "Run the command"})],
        "exec_command": [("exec_command", {"cmd": command})],
        "bash": [("bash", {"command": command, "timeout": None})],
    }


def text_of(content: Any) -> str:
    """The text of a tool result, a string or a list of content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(text_of(c.get("text", c.get("content")) if isinstance(c, dict) else c) for c in content)
    return "" if content is None else json.dumps(content)


def tool_results(request: dict[str, Any]) -> list[str]:
    """The tool results a request of any of the three APIs carries, oldest first."""
    results: list[str] = []
    for message in request.get("messages") or []:
        if not isinstance(message, dict):
            continue
        if message.get("role") == "tool":
            results.append(text_of(message.get("content")))
        elif isinstance(message.get("content"), list):
            results += [
                text_of(b.get("content"))
                for b in message["content"]
                if isinstance(b, dict) and b.get("type") == "tool_result"
            ]
    inputs = request.get("input")
    for item in inputs if isinstance(inputs, list) else []:
        if isinstance(item, dict) and item.get("type") in ("function_call_output", "custom_tool_call_output"):
            results.append(text_of(item.get("output")))
    return results


def listed_tools(request: dict[str, Any]) -> list[dict[str, Any]]:
    """The tools of a request. For some models Codex lists them in an item of `input`, not in `tools`."""
    items = request.get("input")
    extra = [i for i in items if isinstance(i, dict) and i.get("type") == "additional_tools"] if items else []
    return [t for source in (request, *extra) for t in source.get("tools") or [] if isinstance(t, dict)]


def offered(request: dict[str, Any]) -> set[str]:
    """The names of the tools in a request; a tool that the provider runs can have a type only."""
    return {str(t.get("name") or (t.get("function") or {}).get("name") or t.get("type")) for t in listed_tools(request)}


def provider_side(request: dict[str, Any]) -> list[str]:
    """What a request turns on at the provider: the types of tools the agent does not run, and search options."""
    types = {str(t.get("type") or "custom") for t in listed_tools(request) if t.get("execution") != "client"}
    return sorted(types - {"custom", "function", "namespace"}) + [
        k for k in ("plugins", "web_search_options") if request.get(k)
    ]


def web_tools(request: dict[str, Any]) -> list[str]:
    """The web tools named anywhere in a request: Claude Code names a tool in a message until the model loads it."""
    return sorted(
        set(re.findall(r"\b(?:web|code)_?(?:search|fetch)\b", json.dumps(request).replace("\\n", " "), re.IGNORECASE))
    )


# A search by the name that each agent's own tool has or would have, by a tool that tells the agent apart.
# The first match counts: OpenCode offers `bash` as pi does.
SEARCHES: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "glob": [("websearch", {"query": "gjson"})],
    "Bash": [("WebSearch", {"query": "gjson"})],
    "exec_command": [("web_search", {"query": "gjson"})],
    "bash": [("web_search", {"query": "gjson"})],
}

# OpenCode's question to the user. The other agents have no such call in the script.
CHOICES = [{"label": "Yes", "description": "Go on"}, {"label": "No", "description": "Stop"}]
QUESTIONS: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "glob": [("question", {"questions": [{"question": "Go on?", "header": "Go on", "options": CHOICES}]})],
}


def next_call(
    request: dict[str, Any], scripts: dict[str, list[tuple[str, dict[str, Any]]]]
) -> tuple[str, dict[str, Any]] | None:
    """The next call of the script for the agent that sent `request`, if any is left."""
    names = offered(request)
    for key, script in scripts.items():
        if key in names:
            done = len(tool_results(request))
            return script[done] if done < len(script) else None
    return None


# The deployment of models/openrouter.yaml, which pi finds in its own catalog.
MODEL_INFO = [
    {
        "model_name": "glm-5.3-flash",
        "litellm_params": {"model": "openrouter/z-ai/glm-5.3-flash"},
        "model_info": {
            "input_cost_per_token": 1.5e-07,
            "cache_read_input_token_cost": 3.0e-08,
            "output_cost_per_token": 5.0e-07,
        },
    },
    {
        "model_name": "claude-sonnet-4-6",
        "litellm_params": {"model": "anthropic/claude-sonnet-4-6"},
        # From LiteLLM's own model table, which the proxy adds.
        "model_info": {"max_input_tokens": 1000000, "max_output_tokens": 128000},
    },
]


def sse(events: list[tuple[str | None, dict[str, Any] | str]]) -> bytes:
    out = []
    for name, data in events:
        if name:
            out.append(f"event: {name}\n")
        out.append(f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n")
    return "".join(out).encode()


def anthropic(model: str, stream: bool, call: tuple[str, dict[str, Any]] | None = None) -> tuple[str, bytes]:
    usage = {"input_tokens": 1, "output_tokens": 3}
    stop = "tool_use" if call else "end_turn"
    if call:
        block: dict[str, Any] = {
            "type": "tool_use",
            "id": f"toolu_{uuid.uuid4().hex}",
            "name": call[0],
            "input": call[1],
        }
        start: dict[str, Any] = {**block, "input": {}}
        delta: dict[str, Any] = {"type": "input_json_delta", "partial_json": json.dumps(call[1])}
    else:
        block = {"type": "text", "text": ANSWER}
        start = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": ANSWER}
    if not stream:
        body = {
            "id": "msg_stub",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [block],
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": usage,
        }
        return "application/json", json.dumps(body).encode()
    message = {
        "id": "msg_stub",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    return "text/event-stream", sse(
        [
            ("message_start", {"type": "message_start", "message": message}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": start}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": delta}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": {"output_tokens": 3},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
    )


def wants_tool_call(request: dict[str, Any]) -> bool:
    """Whether a Chat Completions request offers TOOL_CALL and has no tool result yet."""
    tools = [t.get("function", {}).get("name") for t in request.get("tools") or [] if isinstance(t, dict)]
    answered = any(isinstance(m, dict) and m.get("role") == "tool" for m in request.get("messages") or [])
    return TOOL_CALL in tools and not answered


def chat_completions(
    model: str, stream: bool, call: tuple[str, dict[str, Any]] | None = None, fill: bool = False
) -> tuple[str, bytes]:
    usage = {"prompt_tokens": 1, "completion_tokens": 3, "total_tokens": 4}
    if fill:
        # Past pi's compaction threshold (window minus 16384 tokens), with more
        # than the 20000 recent tokens compaction keeps.
        usage = {"prompt_tokens": 1_040_000, "completion_tokens": 3, "total_tokens": 1_040_003}
    message: dict[str, Any] = {"role": "assistant", "content": ANSWER}
    function = {"name": call[0], "arguments": json.dumps(call[1])} if call else {}
    tool_call = {"id": f"call_{uuid.uuid4().hex}", "type": "function", "function": function}
    if call:
        message = {"role": "assistant", "content": "Let me check. " * (10000 if fill else 1), "tool_calls": [tool_call]}
    finish = "tool_calls" if call else "stop"
    if not stream:
        body = {
            "id": "chatcmpl-stub",
            "object": "chat.completion",
            "created": 0,
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": usage,
        }
        return "application/json", json.dumps(body).encode()

    def chunk(delta: dict[str, Any], finish: str | None, **extra: Any) -> dict[str, Any]:
        return {
            "id": "chatcmpl-stub",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            **extra,
        }

    return "text/event-stream", sse(
        [
            (None, chunk({**message, "tool_calls": [{"index": 0, **tool_call}]} if call else message, None)),
            (None, chunk({}, finish, usage=usage)),
            (None, "[DONE]"),
        ]
    )


def responses(model: str, stream: bool, call: tuple[str, dict[str, Any]] | None = None) -> tuple[str, bytes]:
    item: dict[str, Any] = {
        "type": "message",
        "id": "msg_stub",
        "status": "completed",
        "role": "assistant",
        "content": [{"type": "output_text", "text": ANSWER, "annotations": []}],
    }
    if call:
        item = {
            "type": "function_call",
            "id": f"fc_{uuid.uuid4().hex}",
            "call_id": f"call_{uuid.uuid4().hex}",
            "status": "completed",
            "name": call[0],
            "arguments": json.dumps(call[1]),
        }
    response = {
        "id": "resp_stub",
        "object": "response",
        "created_at": 0,
        "status": "completed",
        "model": model,
        "output": [item],
        "usage": {
            "input_tokens": 1,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 3,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 4,
        },
    }
    if not stream:
        return "application/json", json.dumps(response).encode()
    in_progress = {**response, "status": "in_progress", "output": []}
    if call:
        return "text/event-stream", sse(
            [
                ("response.created", {"type": "response.created", "response": in_progress}),
                ("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}),
                ("response.completed", {"type": "response.completed", "response": response}),
            ]
        )
    added = {**item, "status": "in_progress", "content": []}
    part = {"type": "output_text", "text": "", "annotations": []}
    ids = {"item_id": "msg_stub", "output_index": 0, "content_index": 0}
    return "text/event-stream", sse(
        [
            ("response.created", {"type": "response.created", "response": in_progress}),
            ("response.in_progress", {"type": "response.in_progress", "response": in_progress}),
            ("response.output_item.added", {"type": "response.output_item.added", "output_index": 0, "item": added}),
            ("response.content_part.added", {"type": "response.content_part.added", **ids, "part": part}),
            ("response.output_text.delta", {"type": "response.output_text.delta", **ids, "delta": ANSWER}),
            ("response.output_text.done", {"type": "response.output_text.done", **ids, "text": ANSWER}),
            (
                "response.content_part.done",
                {"type": "response.content_part.done", **ids, "part": {**part, "text": ANSWER}},
            ),
            ("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}),
            ("response.completed", {"type": "response.completed", "response": response}),
        ]
    )


ROUTES = {
    "/messages": anthropic,
    "/responses": responses,
    "/chat/completions": chat_completions,
}
# The tool calls of `--tools`, `--run`, `--search` or `--ask`; None answers every call with ANSWER.
SCRIPTS: dict[str, list[tuple[str, dict[str, Any]]]] | None = None
SEARCH_WEB = False
REFUSE = False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def record(self, **fields: Any) -> None:
        print(json.dumps({"method": self.command, "path": self.path, **fields}), flush=True)

    def reply(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if content_type == "text/event-stream":
            self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def route(self) -> str:
        path = self.path.split("?", 1)[0].rstrip("/")
        return path.removeprefix("/v1")

    def do_GET(self) -> None:
        self.record()
        if self.route() in ("", "/health", "/health/liveliness"):
            self.reply(200, "application/json", b'{"status": "ok"}')
        elif self.route() == "/model/info":
            self.reply(200, "application/json", json.dumps({"data": MODEL_INFO}).encode())
        elif self.route() == "/models":
            body = {"object": "list", "data": [{"id": "stub", "object": "model", "owned_by": "stub"}]}
            self.reply(200, "application/json", json.dumps(body).encode())
        else:
            self.reply(404, "application/json", b'{"error": "not found"}')

    def do_HEAD(self) -> None:
        self.record()
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        try:
            request = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            request = {}
        model = str(request.get("model", "stub"))
        stream = bool(request.get("stream"))
        bearer = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        key = bearer or self.headers.get("x-api-key")
        route = self.route()
        refused = refusal(route, request)
        self.record(
            model=model,
            stream=stream,
            key=key,
            tools=sorted(offered(request)),
            provider_side=provider_side(request),
            web_tools=web_tools(request),
            results=tool_results(request),
            refused=refused,
        )
        if REFUSE:
            body = {"error": {"message": "Authentication Error", "type": "auth_error", "code": "401"}}
            self.reply(401, "application/json", json.dumps(body).encode())
        elif refused is not None:
            self.reply(403, "application/json", json.dumps({"error": {"message": refused}}).encode())
        elif route == "/messages/count_tokens":
            self.reply(200, "application/json", b'{"input_tokens": 1}')
        elif route in ROUTES and (SCRIPTS is not None or SEARCH_WEB):
            search = SEARCH_WEB and (SCRIPTS is None or web_tools(request))
            self.reply(200, *ROUTES[route](model, stream, next_call(request, SEARCHES if search else SCRIPTS or {})))
        elif route == "/chat/completions":
            call = (TOOL_CALL, {}) if wants_tool_call(request) else None
            self.reply(200, *chat_completions(model, stream, call, fill=call is not None))
        elif route in ROUTES:
            self.reply(200, *ROUTES[route](model, stream))
        else:
            self.reply(404, "application/json", b'{"error": "not found"}')


def main() -> None:
    global SCRIPTS, SEARCH_WEB, REFUSE
    args = sys.argv[1:]
    if "--refuse" in args:
        REFUSE = True
        args.remove("--refuse")
    if "--search" in args:
        SEARCH_WEB = True
        args.remove("--search")
    if "--ask" in args:
        SCRIPTS = QUESTIONS
        args.remove("--ask")
    for option, make in (("--tools", scripts), ("--run", shell_scripts)):
        if option in args:
            at = args.index(option)
            SCRIPTS = make(args[at + 1])
            del args[at : at + 2]
    port = int(args[0]) if args else 4000
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(json.dumps({"listening": port}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
