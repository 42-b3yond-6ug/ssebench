"""What SSEBench's LiteLLM proxy accepts, beyond the limits of a key: its model, its budget and its routes.

It also counts the calls of a key together against its budget (see `LIMITS`), and limits how much the open requests of
one client may hold (see `MAX_BODY`).

LiteLLM calls `install` when it starts, as LITELLM_WORKER_STARTUP_HOOKS tells it to, and does not start if that fails.
Only the standard library is imported here, so that tests can check a request without LiteLLM.
"""

import asyncio
import hashlib
import json
import re
import socket
import sys
import time
import urllib.request
from collections import Counter
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any, NoReturn, Self
from weakref import WeakValueDictionary

Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
App = Callable[[Message, Receive, Send], Awaitable[None]]
Headers = list[tuple[bytes, bytes]]

COMMON = {"model", "stream", "temperature", "top_p", "tools", "tool_choice"}
CHAT = COMMON | {
    *("messages", "max_tokens", "max_completion_tokens", "n", "stop", "seed", "top_k", "user", "store"),
    *("presence_penalty", "frequency_penalty", "logit_bias", "logprobs", "top_logprobs", "stream_options"),
    *("response_format", "parallel_tool_calls", "reasoning", "reasoning_effort", "thinking", "verbosity", "usage"),
    *("prompt_cache_key", "prompt_cache_retention", "safety_identifier"),
    # The CLI turns LiteLLM's retries off when it asks whether the provider's account has credit left.
    "num_retries",
}
MESSAGES = COMMON | {
    *("messages", "system", "max_tokens", "stop_sequences", "top_k", "metadata", "thinking", "cache_control"),
    *("context_management", "output_config", "output_format"),
}
RESPONSES = COMMON | {
    *("input", "instructions", "max_output_tokens", "include", "store", "text", "truncation", "stream_options"),
    *("parallel_tool_calls", "reasoning", "top_logprobs", "user", "client_metadata"),
    *("prompt_cache_key", "prompt_cache_retention", "safety_identifier"),
}

# The fields and the tool types that a model call may have: what the bundled agents send, and what else the three APIs
# have for a plain call. A key is for one model and one budget, and its run may have no internet access, so this lists
# what is known to keep to that, and a new field waits until somebody looks at it. The client runs a tool of the types
# here; the provider would run a web search, out of the network policy.
ANTHROPIC_TOOLS = re.compile(r"custom|(bash|text_editor|memory|tool_search_tool_\w+)_\d{8}")
RESPONSES_TOOLS = re.compile("function|custom|namespace|local_shell|apply_patch|tool_search")
CALLS: dict[str, tuple[set[str], re.Pattern[str]]] = {
    "/chat/completions": (CHAT, re.compile("function|custom")),
    "/messages": (MESSAGES, ANTHROPIC_TOOLS),
    "/messages/count_tokens": (MESSAGES, ANTHROPIC_TOOLS),
    "/responses": (RESPONSES, RESPONSES_TOOLS),
}
# For Gemini, LiteLLM goes by a tool's only key instead of its type: `google_search`, `urlContext`.
TOOL_KEYS = {
    *("type", "name", "description", "input_schema", "parameters", "strict", "format", "function", "custom", "tools"),
    *("execution", "cache_control", "defer_loading", "input_examples", "eager_input_streaming", "max_characters"),
}
# The keys inside the fields that hold settings, such as `reasoning` and `response_format`.
SETTING_KEYS = {
    *("type", "name", "description", "strict", "schema", "json_schema", "format", "verbosity", "function", "mode"),
    *("effort", "summary", "generate_summary", "context", "max_tokens", "budget_tokens", "enabled", "exclude"),
    *("display", "task_budget", "total", "remaining", "ttl", "include", "include_usage", "include_obfuscation"),
    *("edits", "keep", "trigger", "value", "clear_at_least", "clear_tool_inputs", "exclude_tools"),
    *("allowed_tools", "tools", "disable_parallel_tool_use"),
}
NO_SETTINGS = {"system", "messages", "input", "tools", "metadata", "client_metadata", "logit_bias"}
# In a message, what the model and the tools wrote, which may hold any URL. Under every other key, a URL is one that the
# provider would open.
WRITTEN = {"input", "arguments", "action", "annotations", "citations"}
WRITTEN_TEXT = {
    *("content", "text", "output", "thinking", "reasoning", "reasoning_content", "reasoning_text", "summary"),
    *("refusal", "title", "context"),
}
URL = re.compile(r"[\x00-\x20a-z0-9+.-]+:[\x00-\x20]*[/\\]", re.IGNORECASE)
# Every spelling of a path that could be a model call.
CALL_PATH = re.compile(r"/(chat/completions|messages|responses)(/.*)?\n?\Z", re.DOTALL)

# LiteLLM takes settings from headers too, such as a model, tags and the number of retries.
HEADERS = {
    *(b"host", b"user-agent", b"accept", b"accept-encoding", b"anthropic-version", b"anthropic-beta"),
}


# Where a call names the most that its answer may have, which LiteLLM sets aside from the budget while the call is open.
# A key may have one open call that names none. To the others the proxy adds the model's own limit, so that every call
# is counted by the same rule.
LIMITS = {
    "/chat/completions": ("max_tokens", "max_completion_tokens"),
    "/messages": ("max_tokens",),
    "/responses": ("max_output_tokens",),
}

# The most bytes that a model call and any other request may have. Anthropic takes 32 MB, and the prompt of a long context
# is a small part of it.
MAX_BODY = 32 << 20
MAX_OTHER_BODY = 1 << 20

# What an open request counts for, in bytes of memory: the request itself, each byte of its JSON, each byte of its
# strings as Python holds them, and each value in it. MAX_MARKS bounds the work of counting.
CALL_COST, JSON_COST, TEXT_COST, VALUE_COST = 1 << 20, 6, 4, 800
MAX_MARKS = 2_000_000

# What is set aside for each byte of a request until it has been read and its cost is known. An agent's request needs
# less, also at the end of a long session of very small steps.
UNREAD_COST = 60

# What the open requests of one client, and of all together, may count for in a worker. A client is an address, not a
# key. The memory limit of the proxy's container has to leave LiteLLM 2 GB beside this.
CLIENT_SHARE = 768 << 20
ALL_SHARES = 2048 << 20

# How long a request waits for room, in seconds.
PATIENCE = 60

# How long a key's calls stay counted after their answer, in seconds.
SETTLING = 5

BUSY = "SSEBench's proxy holds too many large requests at the moment"
TOO_MUCH = "SSEBench's proxy takes no request that needs so much memory"


class Share:
    """What one request takes of the room for its client, and of the room for all, until it ends."""

    def __init__(self, taken: Counter[str], client: str):
        self.taken, self.client, self.size = taken, client, 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.taken[self.client] -= self.size
        if not self.taken[self.client]:
            del self.taken[self.client]

    async def take(self, size: int, patience: float) -> bool:
        """Take `size` in all, once there is room for it; False when there is none for `patience` seconds."""
        deadline, more = time.monotonic() + patience, size - self.size
        while more > 0 and (self.taken[self.client] + more > CLIENT_SHARE or self.taken.total() + more > ALL_SHARES):
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.2)
        self.taken[self.client] += more
        self.size = size
        return True


class Calls:
    """The calls of one key that LiteLLM has at the moment, and the turn to ask again of those that wait for them."""

    def __init__(self) -> None:
        self.open = 0
        self.ended = time.monotonic()
        self.turn = asyncio.Lock()

    def settled(self) -> bool:
        """Whether no call is open and the cost of each is booked, so that a budget that is used up stays so."""
        return not self.open and time.monotonic() - self.ended > SETTLING


def cost(body: object) -> int:
    """What the strings and the values in `body` cost; the count ends above CLIENT_SHARE."""
    total, rest = VALUE_COST, [body]
    while rest and total <= CLIENT_SHARE:
        value = rest.pop()
        inside = list(value.values()) if isinstance(value, dict) else value if isinstance(value, list) else [value]
        total += VALUE_COST * len(inside) + TEXT_COST * sum(sys.getsizeof(text) for text in inside if type(text) is str)
        rest += [item for item in inside if isinstance(item, dict | list)]
    return total


def refused_tool(tools: object, types: re.Pattern[str]) -> str | None:
    """The first tool that no call may have, as a phrase; None when there is none."""
    if not isinstance(tools, list):
        return None if tools is None else "`tools` that are no list"
    for tool in tools:
        if not isinstance(tool, dict):
            return "a tool that is no object"
        kind = tool.get("type") or "custom"
        if not isinstance(kind, str) or not types.fullmatch(kind):
            return f"a tool of type {str(kind)[:80]!r}"
        if unknown := sorted(tool.keys() - TOOL_KEYS):
            return f"a tool with the key {unknown[0][:80]!r}"
        # LiteLLM makes this one a search at the provider, whatever its type.
        if tool.get("name") == "web_search":
            return "a tool named 'web_search'"
        if nested := refused_tool(tool.get("tools"), types):
            return nested
    return None


def refused_setting(value: object) -> str | None:
    """The first key that no setting may have, as a phrase; None when there is none."""
    if isinstance(value, list):
        return next((found for item in value if (found := refused_setting(item))), None)
    if not isinstance(value, dict):
        return None
    if unknown := sorted(value.keys() - SETTING_KEYS):
        return f"a setting {unknown[0][:80]!r}"
    return refused_setting([setting for key, setting in value.items() if key != "schema"])


def refused_part(part: object, types: re.Pattern[str]) -> str | None:
    """The first tool or URL in the messages of a call that no call may have, as a phrase; None when there is none."""
    if isinstance(part, list):
        return next((found for item in part if (found := refused_part(item, types))), None)
    if not isinstance(part, dict):
        return None
    # Codex gives some models their tools in an item of the input.
    if found := refused_tool(part.get("tools"), types):
        return found
    for key, value in part.items():
        if key in WRITTEN or key == "tools":
            continue
        if isinstance(value, str):
            names_url = URL.match(value) or (key.endswith(("url", "uri")) and not value.startswith("data:"))
            if key not in WRITTEN_TEXT and names_url:
                return f"a URL in {key[:80]!r}"
        elif found := refused_part(value, types):
            return found
    return None


def refusal(path: str, body: object) -> str | None:
    """Why the proxy does not take a POST request to `path`; None when it takes it."""
    call = CALL_PATH.search(path)
    if call is None:
        return None
    if call.group(0) not in CALLS:
        return f"SSEBench's proxy does not serve {path[:80]!r}"
    if not isinstance(body, dict):
        return "the request body is not a JSON object"
    fields, types = CALLS[call.group(0)]
    model, metadata = body.get("model", ""), body.get("metadata") or {}
    limits = [name for name in LIMITS.get(call.group(0), ()) if body.get(name) is not None]
    if unknown := sorted(body.keys() - fields):
        found = f"the field {unknown[0][:80]!r}"
    # A key is for one model, and the agents use the metadata for the user's ID only.
    elif not isinstance(model, str) or "," in model:
        found = "more than one model"
    elif not isinstance(metadata, dict) or metadata.keys() - {"user_id"}:
        found = "metadata other than `user_id`"
    elif wrong := [name for name in limits if type(body[name]) is not int or body[name] < 1]:
        found = f"a {wrong[0]!r} that is no positive number"
    elif type(retries := body.get("num_retries", 0)) is not int or retries != 0:
        found = "a number of retries"
    # No bundled agent asks for several answers, and a budget is planned for one.
    elif body.get("n") not in (None, 1):
        found = "a call for several answers"
    else:
        said = [body.get(key) for key in ("system", "messages", "input")]
        settings = [value for key, value in body.items() if key not in NO_SETTINGS]
        found = refused_tool(body.get("tools"), types) or refused_part(said, types) or refused_setting(settings)
    return f"SSEBench's proxy does not take {found}" if found else None


def sent_key(headers: Headers) -> bytes:
    """The key that a request comes with. Every spelling of one key that LiteLLM would take is the same here."""
    sent = dict(reversed(headers))
    words = (sent.get(b"authorization") or sent.get(b"x-api-key") or b"").decode("latin-1").split()
    return words[-1].encode("latin-1") if words else b""


def take_place(key: bytes) -> socket.socket | None:
    """Take the one place that `key` has for a call without an output limit; None while another call has it.

    A name that only the kernel knows holds the place. All workers of the proxy share it, one of two calls that come at
    once gets it, and it is free again when the socket is closed or the process ends.
    """
    place = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        place.bind(b"\0ssebench-call-" + hashlib.sha256(key).digest())
    except OSError:
        place.close()
        return None
    return place


async def client_leaves(receive: Receive, seconds: float) -> bool:
    """Wait for some seconds, or until the client of a request that has been read is gone; whether it is gone."""
    gone = asyncio.ensure_future(receive())
    try:
        done, _ = await asyncio.wait({gone}, timeout=seconds)
    finally:
        _ = gone.cancel()
    return bool(done)


async def wait_for_place(key: bytes, receive: Receive) -> socket.socket | None:
    """The place of `key` once no other call has it; None when the client is gone before that."""
    while (place := take_place(key)) is None and not await client_leaves(receive, 0.2):
        pass
    return place


def body_size(headers: Headers, limit: int) -> int:
    """How many bytes the body of a request can have: what it says, or `limit` when it does not say."""
    sent = dict(headers)
    if b"transfer-encoding" in sent:
        return limit
    length = sent.get(b"content-length", b"0")
    return int(length) if length.isdigit() else limit


async def read_body(receive: Receive, size: int) -> bytes | None:
    """The request body, or its start when it has more than `size` bytes; None when the client is gone."""
    body = bytearray()
    more = True
    while more and len(body) <= size:
        message = await receive()
        if message["type"] != "http.request":
            return None
        body += message.get("body", b"")
        more = message.get("more_body", False)
    return bytes(body)


async def refuse(send: Send, reason: str, status: int = 403) -> None:
    error = {"type": "invalid_request_error", "message": reason, "code": str(status)}
    body = json.dumps({"type": "error", "error": error}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def over_budget(answer: list[Message]) -> bool:
    """Whether `answer` is LiteLLM's refusal of a call for which its key has no budget left."""
    return b'"budget_exceeded"' in b"".join(message.get("body", b"") for message in answer)


def with_body(body: bytes, receive: Receive) -> Receive:
    """A `receive` that gives `body` first."""
    pending = [body]

    async def replay() -> Message:
        return {"type": "http.request", "body": pending.pop(), "more_body": False} if pending else await receive()

    return replay


class Gate:
    """Lets a request through to LiteLLM only when there is room for it and `refusal` has nothing against it.

    LiteLLM gets a model call as it was understood here, written anew: with no query, and with no other header than
    HEADERS and the key. So LiteLLM and the checks read the same request. `output_limit` gives the most tokens that an
    answer of a model can have, None when LiteLLM does not know.
    """

    def __init__(self, app: App, output_limit: Callable[[str], int | None]):
        self.app = app
        self.output_limit = output_limit
        self.taken: Counter[str] = Counter()
        self.calls: WeakValueDictionary[bytes, Calls] = WeakValueDictionary()

    async def __call__(self, scope: Message, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            # The checks here are for plain requests, and no bundled agent needs anything else.
            _ = await receive()
            await send({"type": "websocket.close", "code": 1008, "reason": "SSEBench's proxy takes no WebSockets"})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        call = CALL_PATH.search(scope["path"])
        limit = MAX_OTHER_BODY if call is None else MAX_BODY
        size = body_size(scope["headers"], limit)
        with Share(self.taken, (scope.get("client") or ("",))[0]) as share:
            if size <= limit and not await share.take(min(CALL_COST + UNREAD_COST * size, CLIENT_SHARE), PATIENCE):
                await refuse(send, BUSY, 503)
                return
            body = await read_body(receive, size) if size <= limit else None
            if size > limit or (body is not None and len(body) > size):
                await refuse(send, f"SSEBench's proxy takes at most {limit} bytes here", 413)
            elif body is not None and call is None:
                await self.app(scope, with_body(body, receive), send)
            elif body is not None and call is not None:
                await self.take_call(call.group(0), body, share, scope, receive, send)

    async def take_call(
        self, call: str, body: bytes, share: Share, scope: Message, receive: Receive, send: Send
    ) -> None:
        request: Any = None
        size = CALL_COST
        try:
            if sum(body.count(mark) for mark in (b",", b"[", b"{")) <= MAX_MARKS:
                request = json.loads(body)
                size += cost(request)
                reason = refusal(scope["path"], request) if size <= CLIENT_SHARE else TOO_MUCH
            else:
                reason = TOO_MUCH
        except (ValueError, RecursionError):
            reason = "the request body is not JSON"
        if scope["method"] != "POST":
            reason = "model calls are POST requests"
        if reason is not None:
            await refuse(send, reason)
            return
        key = sent_key(scope["headers"])
        fields = LIMITS.get(call, ())
        place = None
        if fields and all(request.get(field) is None for field in fields):
            place = take_place(key)
            if place is None and (limit := self.output_limit(request.get("model", ""))) is not None:
                request[fields[0]] = limit
            elif place is None and (place := await wait_for_place(key, receive)) is None:
                return
        try:
            body = json.dumps(request).encode()
            size += JSON_COST * len(body)
            # Without waiting: requests that wait for room while they hold some could wait for each other.
            if size > CLIENT_SHARE or not await share.take(size, 0):
                await (refuse(send, TOO_MUCH) if size > CLIENT_SHARE else refuse(send, BUSY, 503))
                return
            headers = [(name, value) for name, value in scope["headers"] if name in HEADERS]
            headers += [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
            headers += [(b"authorization", b"Bearer " + key)] if key else []
            # From here on, LiteLLM holds the request.
            del request
            await self.ask(key, {**scope, "query_string": b"", "headers": headers}, body, receive, send)
        finally:
            if place is not None:
                place.close()

    async def ask(self, key: bytes, scope: Message, body: bytes, receive: Receive, send: Send) -> None:
        """Pass a call on. When the key has no budget left for it, wait for the key's open calls and ask again.

        LiteLLM sets aside the most that an open call can cost, which is many times what it costs in the end. An agent
        whose subagents call side by side would be refused with most of its budget unspent.
        """
        calls = self.calls.setdefault(key, Calls())
        answer = await self.ask_once(calls, scope, body, receive, send)
        while over_budget(answer) and not calls.settled():
            async with calls.turn:
                if await client_leaves(receive, 1):
                    return
                again = asyncio.ensure_future(self.ask_once(calls, scope, body, receive, send))
                # A call that is not refused at once has been let in, and the next one may ask.
                _ = await asyncio.wait({again}, timeout=1)
            answer = await again
        for message in answer:
            await send(message)

    async def ask_once(self, calls: Calls, scope: Message, body: bytes, receive: Receive, send: Send) -> list[Message]:
        """Pass a call on with its answer; an answer that is an error is not passed on but returned."""
        error: list[Message] = []

        async def answer(message: Message) -> None:
            if error or (message["type"] == "http.response.start" and message["status"] >= 400):
                error.append(message)
            else:
                await send(message)

        calls.open += 1
        try:
            await self.app(scope, with_body(body, receive), answer)
        finally:
            calls.open -= 1
            if not over_budget(error):
                calls.ended = time.monotonic()
        return error


def install() -> None:
    from litellm.litellm_core_utils import url_utils
    from litellm.proxy import proxy_server

    def refuse_url(*_: object, **__: object) -> NoReturn:
        raise url_utils.SSRFError("SSEBench's proxy downloads nothing that a request names by URL")

    # A second line behind `refusal`: a run without internet must not get any through the proxy. Nothing that SSEBench
    # uses in LiteLLM needs either of the two ways to open an address, LiteLLM's own or the standard library's.
    url_utils.validate_url = refuse_url
    urllib.request.urlopen = refuse_url

    def output_limit(model: str) -> int | None:
        group = proxy_server.llm_router.registry().group(model)
        return group and group.max_output_tokens and int(group.max_output_tokens)

    # The app runs already, which is too late for `add_middleware`.
    proxy_server.app.middleware_stack = Gate(proxy_server.app.middleware_stack, output_limit)
