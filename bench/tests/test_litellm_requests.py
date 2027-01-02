"""What `images/litellm/ssebench_proxy.py` lets through to LiteLLM."""

import asyncio
import json
import os
import re
import runpy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from ssebench.models.model import CREDIT_CHECK

IMAGE = Path(__file__).resolve().parents[2] / "images" / "litellm"
PROXY = runpy.run_path(str(IMAGE / "ssebench_proxy.py"))
UNKNOWN = {"type": "unknown_20990101", "name": "unknown"}
FUNCTION = {"type": "function", "name": "f", "parameters": {}}
PAGE = "https://example.invalid/fix.patch"
# A key has one place on the whole host, so tests that run at the same time need a key each.
KEY = f"k{os.getpid()}"


def says(*parts: dict[str, object]) -> dict[str, object]:
    return {"model": "m", "messages": [{"role": "user", "content": list(parts)}]}


def more_tools(*tools: dict[str, object]) -> dict[str, object]:
    return {"model": "m", "input": [{"type": "additional_tools", "role": "developer", "tools": list(tools)}]}


def send(path: str, body: bytes, **scope: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What the gate answers by itself to a request, and what it passes on: the scope, with the body it came with."""
    answered: list[dict[str, Any]] = []
    passed: list[dict[str, Any]] = []
    parts = [body[:5], body[5:]]

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": parts.pop(0), "more_body": bool(parts)}

    async def answer(message: dict[str, Any]) -> None:
        answered.append(message)

    async def litellm(scope: dict[str, Any], receive: Any, send: Any) -> None:
        body = b""
        more = True
        while more:
            message = await receive()
            body, more = body + message["body"], message["more_body"]
        passed.append({**scope, "body": body})

    sent = scope.pop("headers", [(b"authorization", f"Bearer {KEY}".encode())])
    headers = [*sent, (b"content-length", str(len(body)).encode())]
    full = {"type": "http", "method": "POST", "path": path, "query_string": b"", "headers": headers, **scope}
    asyncio.run(PROXY["Gate"](litellm, lambda model: None)(full, receive, answer))
    return answered, passed


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/messages", {"model": "m", "metadata": {"user_id": "u"}, "tools": [{"name": "Bash", "input_schema": {}}]}),
        ("/v1/messages", {"model": "m", "tools": [{"type": "tool_search_tool_regex_20251119", "name": "find"}]}),
        ("/v1/messages/count_tokens", {"model": "m", "messages": []}),
        ("/chat/completions", {"model": "m", "messages": [], "tools": [{"type": "function", "function": {}}]}),
        ("/responses", {"model": "m", "input": [], "tools": [FUNCTION, {"type": "namespace", "tools": [FUNCTION]}]}),
        ("/responses", more_tools({"type": "namespace", "name": "n", "tools": [FUNCTION]})),
        ("/responses", {"model": "m", "input": [{"content": [{"type": "refusal", "refusal": "directory: /tmp"}]}]}),
        ("/responses", {"model": "m", "input": PAGE, "tools": [{"type": "tool_search", "execution": "client"}]}),
        ("/responses", {"model": "m", "input": [{"type": "local_shell_call", "action": {"command": ["curl", PAGE]}}]}),
        ("/v1/messages", says({"type": "text", "text": PAGE}, {"type": "tool_use", "input": {"url": PAGE}})),
        ("/v1/messages", says({"type": "tool_result", "content": [{"type": "text", "text": PAGE}]})),
        ("/v1/messages", says({"type": "image", "source": {"type": "base64", "data": "iVBORw0KGgo/"}})),
        ("/chat/completions", says({"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo/"}})),
        ("/chat/completions", {"response_format": {"type": "json_schema", "json_schema": {"schema": {"$ref": "#/a"}}}}),
        ("/v1/messages", {"context_management": {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]}}),
        ("/responses", {"reasoning": {"effort": "low", "context": "all_turns"}, "text": {"verbosity": "low"}}),
        ("/v1/chat/completions", {"model": "m", **CREDIT_CHECK}),
        ("/key/generate", {"fallbacks": []}),
    ],
)
def test_a_known_request_reaches_litellm(path: str, body: dict[str, object]) -> None:
    answered, passed = send(path, json.dumps(body).encode())

    assert answered == [] and json.loads(passed[0]["body"]) == body


@pytest.mark.parametrize(
    ("path", "body", "reason"),
    [
        ("/v1/messages", {"tools": [UNKNOWN]}, "unknown_20990101"),
        ("/v1/messages", {"tools": [{"name": "Bash"}, {**UNKNOWN, "type": ["custom"]}]}, "a tool of type"),
        ("/v1/messages", {"tools": {"0": UNKNOWN}}, "no list"),
        ("/v1/messages", {"tools": [{"name": "Bash", "unknown": "x"}]}, "a tool with the key 'unknown'"),
        ("/v1/messages", {"tools": [{"type": "web_search_20250305", "name": "web_search"}]}, "web_search"),
        ("/responses", {"tools": [{"type": "web_search", "external_web_access": False}]}, "web_search"),
        ("/v1/messages", {"metadata": {"user_id": "u", "tags": ["t"]}}, "metadata"),
        ("/v1/messages", {"mcp_servers": []}, "mcp_servers"),
        ("/v1/chat/completions", {"model": "m,other"}, "more than one model"),
        ("/v1/chat/completions", {"model": ["m", "other"]}, "more than one model"),
        ("/v1/chat/completions", {"fallbacks": ["other"]}, "fallbacks"),
        ("/responses", {"tools": [{"type": "namespace", "tools": [{"type": "mcp"}]}]}, "'mcp'"),
        ("/v1/chat/completions", {"tools": [{"google_search": {}}]}, "'google_search'"),
        ("/v1/chat/completions", {"tools": [{"type": "function", "urlContext": {}}]}, "'urlContext'"),
        ("/responses", {"tools": [{**FUNCTION, "tools": [{"type": "mcp"}]}]}, "'mcp'"),
        ("/responses", more_tools(FUNCTION, {"type": "web_search"}), "web_search"),
        ("/responses", more_tools({"type": "namespace", "tools": [{"type": "mcp"}]}), "'mcp'"),
        ("/responses", {"input": [{"content": [{"type": "input_file", "file_url": PAGE}]}]}, "'file_url'"),
        ("/responses", {"input": [{"output": [{"type": "input_image", "image_url": PAGE}]}]}, "'image_url'"),
        ("/chat/completions", says({"type": "image_url", "image_url": {"url": PAGE}}), "'url'"),
        ("/chat/completions", says({"type": "image_url", "image_url": {"url": "www.example.invalid"}}), "'url'"),
        ("/chat/completions", says({"type": "file", "file": {"file_id": " \tHT\nTPS:\\\\x"}}), "'file_id'"),
        ("/v1/messages", says({"type": "document", "source": {"type": "url", "url": PAGE}}), "'url'"),
        ("/v1/messages", says({"type": "tool_result", "content": [{"source": {"url": PAGE}}]}), "'url'"),
        ("/v1/messages", {"tools": [{"name": "web_search", "input_schema": {}}]}, "named 'web_search'"),
        ("/chat/completions", {"response_format": {"type": "json_object", "unknown": {}}}, "a setting 'unknown'"),
        ("/chat/completions", says({"type": "file", "file": {"file_data": PAGE}}), "'file_data'"),
        ("/chat/completions", says({"type": "input_audio", "input_audio": {"data": PAGE}}), "'data'"),
        ("/chat/completions", says({"type": "video_url", "video_url": {"url": PAGE}}), "'url'"),
        ("/responses", {"text": {"format": {"type": "json_schema", "unknown": True}}}, "a setting 'unknown'"),
        ("/responses", {"unknown": True}, "the field 'unknown'"),
        ("/chat/completions", {"model": "m", "messages": [], "n": 2}, "several answers"),
        ("/chat/completions", {"model": "m", "messages": [], "num_retries": 1}, "number of retries"),
        ("/chat/completions", {"model": "m", "messages": [], "num_retries": False}, "number of retries"),
        ("/chat/completions", {"model": "m", "messages": [], "num_retries": None}, "number of retries"),
        ("/v1/messages", {"model": "m", "messages": [], "num_retries": 0}, "'num_retries'"),
        ("/chat/completions", {"model": "m", "messages": [], "max_tokens": -1}, "'max_tokens'"),
        ("/chat/completions", {"model": "m", "messages": [], "max_tokens": 1, "n": "9"}, "several answers"),
        ("/responses", {"model": "m", "input": PAGE, "max_output_tokens": True}, "'max_output_tokens'"),
        ("/responses", [], "not a JSON object"),
        ("/v1/messages/batches", {}, "does not serve"),
        ("/v1/messages/", {}, "does not serve"),
        ("/v1/messages\n", {}, "does not serve"),
        ("/v1/responses/a\nb/cancel", {}, "does not serve"),
    ],
)
def test_any_other_call_is_refused(path: str, body: object, reason: str) -> None:
    answered, passed = send(path, json.dumps(body).encode())

    assert passed == [] and answered[0]["status"] == 403
    assert reason in json.loads(answered[1]["body"])["error"]["message"]


@pytest.mark.parametrize("body", [b"", b"model=m", b"{" * 100_000, b'{"a":' * 100_000], ids=len)
def test_a_body_that_is_no_json_is_refused(body: bytes) -> None:
    answered, passed = send("/v1/messages", body, headers=[(b"content-type", b"application/x-www-form-urlencoded")])

    assert passed == [] and answered[0]["status"] == 403


def test_litellm_sees_one_reading_of_the_request_and_no_settings_beside_it() -> None:
    headers = [(b"authorization", f"Bearer {KEY}".encode()), (b"x-litellm-model", b"other")]
    body = b'{"model": "other", "model": "m"}'

    _, (passed,) = send("/v1/messages", body, headers=headers, query_string=b"model=other")

    assert passed["body"] == b'{"model": "m"}' and passed["query_string"] == b""
    assert dict(passed["headers"]) == {
        b"authorization": f"Bearer {KEY}".encode(),
        b"content-type": b"application/json",
        b"content-length": b"14",
    }


class Proxy:
    """The gate in front of a LiteLLM that answers a call when the test says so, and has room for some at a time."""

    def __init__(self, limit: int | None = 128_000, room: int = 1000):
        self.gate = PROXY["Gate"](self.litellm, lambda model: limit)
        self.seen: list[dict[str, Any]] = []
        self.answers: list[asyncio.Event] = []
        self.room = room
        self.sent: list[dict[str, Any]] = []

    async def litellm(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        body = json.loads((await receive())["body"])
        if not self.room:
            await send({"type": "http.response.start", "status": 422, "headers": []})
            await send({"type": "http.response.body", "body": b'{"error": {"type": "budget_exceeded"}}'})
            return
        self.seen.append(body)
        self.answers.append(asyncio.Event())
        self.room -= 1
        await self.answers[-1].wait()
        self.room += 1

    async def note(self, message: dict[str, Any]) -> None:
        self.sent.append(message)

    def call(
        self, path: str = "/v1/responses", key: str = f"Bearer {KEY}", gone: asyncio.Event | None = None, **body: Any
    ) -> asyncio.Task[None]:
        sent = json.dumps({"model": "m", **body}).encode()
        messages = [{"type": "http.request", "body": sent}]

        async def receive() -> dict[str, Any]:
            if messages:
                return messages.pop()
            await (gone or asyncio.Event()).wait()
            return {"type": "http.disconnect"}

        headers = [(b"authorization", key.encode("latin-1")), (b"content-length", str(len(sent)).encode())]
        scope = {"type": "http", "method": "POST", "path": path, "headers": headers}
        return asyncio.ensure_future(self.gate(scope, receive, self.note))

    def upload(self, size: int, client: str = "10.0.0.1") -> asyncio.Task[None]:
        """A request of `size` bytes that do not come; its key is made up."""
        headers = [(b"authorization", b"Bearer %d" % size), (b"content-length", str(size).encode())]
        scope = {"type": "http", "method": "POST", "path": "/v1/messages", "headers": headers, "client": (client, 1)}
        return asyncio.ensure_future(self.gate(scope, self.nothing, self.note))

    async def nothing(self) -> dict[str, Any]:
        self.seen.append({})
        await asyncio.Event().wait()
        return {}


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("path", "field"), [("/v1/responses", "max_output_tokens"), ("/chat/completions", "max_tokens")]
)
def test_only_one_open_call_of_a_key_has_no_output_limit(path: str, field: str) -> None:
    async def run() -> None:
        proxy = Proxy()
        calls = [proxy.call(path) for _ in range(60)]
        await settle()
        assert [seen.get(field) for seen in proxy.seen].count(None) == 1
        assert [seen.get(field) for seen in proxy.seen].count(128_000) == 59

        for answer in proxy.answers:
            answer.set()
        _ = await asyncio.gather(*calls)
        _ = proxy.call(path)
        await settle()
        assert field not in proxy.seen[-1]

    asyncio.run(run())


def test_every_spelling_of_a_key_has_the_same_place_and_another_key_its_own() -> None:
    async def run() -> None:
        proxy = Proxy()
        for spelling in ("Bearer {}", "bearer  {}", "Bearer Bearer {}", "Basic {}", "{}\xa0", "Bearer other-{}"):
            _ = proxy.call(key=spelling.format(KEY))
        _ = proxy.call(max_output_tokens=5)
        await settle()
        assert [seen.get("max_output_tokens") for seen in proxy.seen] == [None, *[128_000] * 4, None, 5]

    asyncio.run(run())


def test_a_call_that_breaks_off_leaves_its_place() -> None:
    async def run() -> None:
        proxy = Proxy()
        call = proxy.call()
        await settle()
        _ = call.cancel()
        await settle()
        _ = proxy.call()
        await settle()
        assert ["max_output_tokens" in seen for seen in proxy.seen] == [False, False]

    asyncio.run(run())


def test_calls_wait_for_each_other_when_the_models_limit_is_unknown() -> None:
    async def run() -> None:
        proxy, gone = Proxy(limit=None), asyncio.Event()
        calls = [proxy.call(name) for name in ("/v1/responses", "/v1/responses")]
        leaving = proxy.call(gone=gone)
        await settle()
        assert len(proxy.seen) == 1

        gone.set()
        await leaving
        proxy.answers[0].set()
        await calls[0]
        await asyncio.sleep(0.5)
        assert proxy.seen == [{"model": "m"}] * 2
        _ = calls[1].cancel()

    asyncio.run(run())


@pytest.fixture
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SETTLING", "PATIENCE"):
        monkeypatch.setitem(PROXY["Gate"].ask.__globals__, name, 0)


def test_a_call_waits_while_open_calls_hold_the_budget() -> None:
    async def run() -> None:
        proxy, gone = Proxy(room=2), asyncio.Event()
        calls = [proxy.call(max_output_tokens=i + 1) for i in range(4)]
        leaving = proxy.call(gone=gone)
        await asyncio.sleep(1.2)
        assert [seen["max_output_tokens"] for seen in proxy.seen] == [1, 2] and proxy.sent == []

        gone.set()
        await leaving
        for answer in proxy.answers:
            answer.set()
        while len(proxy.seen) < 4:
            await asyncio.sleep(0.1)
        assert sorted(seen["max_output_tokens"] for seen in proxy.seen[2:]) == [3, 4] and proxy.sent == []
        _ = [call.cancel() for call in calls]

    asyncio.run(asyncio.wait_for(run(), 20))


@pytest.mark.usefixtures("no_waiting")
def test_a_call_is_refused_when_the_budget_is_used_up() -> None:
    async def run() -> None:
        proxy = Proxy(room=0)
        await proxy.call()
        assert [message.get("status") for message in proxy.sent] == [422, None] and not proxy.gate.calls

    asyncio.run(run())


@pytest.mark.parametrize(("path", "limit"), [("/v1/messages", "MAX_BODY"), ("/key/generate", "MAX_OTHER_BODY")])
def test_a_request_that_is_too_large_is_refused_unread(path: str, limit: str) -> None:
    async def run(headers: list[tuple[bytes, bytes]], *parts: bytes) -> tuple[int, int]:
        proxy = Proxy()
        unread = list(parts)

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": unread.pop(), "more_body": True}

        await proxy.gate({"type": "http", "method": "POST", "path": path, "headers": headers}, receive, proxy.note)
        assert proxy.seen == [] and not proxy.gate.taken
        return proxy.sent[0]["status"], len(unread)

    size = PROXY[limit]
    assert asyncio.run(run([(b"content-length", str(size + 1).encode())], b"x")) == (413, 1)
    assert asyncio.run(run([(b"content-length", b"1")], b"x", b"xx")) == (413, 1)
    chunked = [(b"transfer-encoding", b"chunked"), (b"content-length", b"1")]
    assert asyncio.run(run(chunked, b"x", b"x", b"x" * size)) == (413, 1)


@pytest.mark.parametrize("value", [b"[]", b"{}", b"0", b'{"a":""}', b'{"b":{"c":[0]}}'])
@pytest.mark.parametrize("count", [PROXY["CLIENT_SHARE"] // PROXY["VALUE_COST"] + 1, PROXY["MAX_MARKS"] + 1])
def test_a_request_that_counts_for_more_than_a_clients_share_is_refused(value: bytes, count: int) -> None:
    answered, passed = send("/v1/messages", b'{"messages": [%s]}' % b",".join([value] * count))

    assert passed == [] and b"so much memory" in answered[1]["body"]


@pytest.mark.parametrize("ascii", [True, False])
@pytest.mark.parametrize("text", ["a" * 32_000_000, "\u4e2d" * 5_000_000, "\U0001f600" + "a" * 32_000_000], ids=len)
def test_a_large_text_has_room(text: str, ascii: bool) -> None:
    body = json.dumps(says({"type": "text", "text": text}), ensure_ascii=ascii).encode()

    assert len(send("/v1/messages", body)[1]) == 1


def session(path: str) -> dict[str, object]:
    """The longest session that a model with a context of a million tokens can have, in steps of some 60 tokens."""
    steps: list[dict[str, object]] = []
    for i in range(1_000_000 // 60):
        name, said, cached = f"toolu_01A09q90qw90lq917835{i:05}", "ok " * 5, {"cache_control": {"type": "ephemeral"}}
        command = {"command": f"sed -n {i}p main.c", "description": "Read a line"}
        if path == "/v1/messages":
            use = {"type": "tool_use", "id": name, "name": "Bash", "input": command}
            thought = {"type": "thinking", "thinking": "", "signature": "c2ln" * 20}
            result = {"type": "tool_result", "tool_use_id": name, "content": said, "is_error": False}
            steps += [{"role": "assistant", "content": [thought, use]}, {"role": "user", "content": [result | cached]}]
        elif path == "/v1/responses":
            thought = {"type": "reasoning", "summary": [], "encrypted_content": "c2ln" * 20, "content": None}
            call = {"type": "function_call", "name": "exec_command", "arguments": json.dumps(command), "call_id": name}
            steps.extend([thought, {**call}, {"type": "function_call_output", "call_id": name, "output": said}])
        else:
            function = {"name": "bash", "arguments": json.dumps(command)}
            call = {"id": name, "type": "function", "function": function}
            steps += [{"role": "assistant", "content": None, "reasoning_content": "", "tool_calls": [call]}]
            steps += [{"role": "tool", "tool_call_id": name, "content": [{"type": "text", "text": said} | cached]}]
    return {"model": "m", "input" if path == "/v1/responses" else "messages": steps}


@pytest.mark.parametrize("path", ["/v1/messages", "/v1/responses", "/v1/chat/completions"])
def test_a_long_session_of_small_steps_has_room(path: str) -> None:
    answered, passed = send(path, json.dumps(session(path)).encode())

    assert answered == [] and len(passed) == 1


def test_one_client_takes_a_part_of_the_room_whatever_its_keys_are() -> None:
    async def run() -> None:
        proxy, size = Proxy(), 4 << 20
        uploads = [proxy.upload(size - i) for i in range(20)]
        await settle()
        assert len(proxy.seen) == PROXY["CLIENT_SHARE"] // (PROXY["UNREAD_COST"] * size)

        others = [proxy.upload(size, client=f"10.0.1.{i}") for i in range(20)]
        await settle()
        assert len(proxy.seen) == PROXY["ALL_SHARES"] // (PROXY["UNREAD_COST"] * size)
        _ = [upload.cancel() for upload in [*uploads, *others]]
        await settle()
        assert not proxy.gate.taken

    asyncio.run(run())


def test_requests_that_need_more_than_their_size_tells_do_not_wait_for_each_other() -> None:
    async def run() -> None:
        proxy = Proxy()
        dense = [[0] * 1000] * 400
        calls = [proxy.call(input=dense) for _ in range(6)]
        await settle()
        assert len(proxy.seen) == 2 and [message.get("status") for message in proxy.sent] == [503, None] * 4
        for answer in proxy.answers:
            answer.set()
        _ = await asyncio.gather(*calls)
        assert not proxy.gate.taken

    asyncio.run(run())


@pytest.mark.usefixtures("no_waiting")
def test_a_request_without_room_is_told_to_come_back() -> None:
    async def run() -> None:
        proxy = Proxy()
        uploads = [proxy.upload(PROXY["MAX_BODY"]) for _ in range(2)]
        await asyncio.sleep(0.1)
        assert [upload.done() for upload in uploads] == [False, True] and proxy.sent[0]["status"] == 503
        _ = [upload.cancel() for upload in uploads]

    asyncio.run(run())


def test_the_workers_of_a_proxy_share_the_place_of_a_key() -> None:
    worker = "import runpy, sys; place = runpy.run_path(sys.argv[1])['take_place'](sys.argv[2].encode())"
    worker += "; print(place is not None)"
    hold = [
        sys.executable,
        "-c",
        f"{worker}; sys.stdout.flush(); sys.stdin.read()",
        str(IMAGE / "ssebench_proxy.py"),
        KEY,
    ]
    with subprocess.Popen(hold, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as other:
        assert other.stdout and other.stdout.readline() == "True\n"
        assert PROXY["take_place"](KEY.encode()) is None
        other.kill()
    place = PROXY["take_place"](KEY.encode())
    assert place is not None
    place.close()


@pytest.mark.parametrize("scope", [{"type": "websocket"}, {"method": "GET"}], ids=["websocket", "get"])
def test_only_a_post_request_makes_a_model_call(scope: dict[str, str]) -> None:
    answered, passed = send("/v1/responses", b"{}", **scope)

    assert passed == [] and (answered[0].get("code"), answered[0].get("status")) in [(1008, None), (None, 403)]


def test_the_proxy_has_memory_for_the_requests_it_takes() -> None:
    deploy = IMAGE.parents[1] / "deploy"
    compose = yaml.safe_load((deploy / "compose" / "docker-compose.yaml").read_text())["services"]["litellm"]
    chart = yaml.safe_load((deploy / "helm" / "ssebench" / "values.yaml").read_text())["litellm"]["resources"]["limits"]

    assert compose["mem_limit"] == compose["memswap_limit"] == "4g" and chart["memory"] == "4Gi"
    assert PROXY["ALL_SHARES"] + (2 << 30) <= 4 << 30


def test_the_image_installs_the_gate() -> None:
    dockerfile = (IMAGE / "Dockerfile").read_text()

    hook = re.search(r"^ENV LITELLM_WORKER_STARTUP_HOOKS=(\w+):(\w+)$", dockerfile, re.MULTILINE)
    assert hook and f"COPY images/litellm/{hook[1]}.py /app/" in dockerfile and callable(PROXY[hook[2]])
