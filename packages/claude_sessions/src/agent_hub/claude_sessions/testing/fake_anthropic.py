"""A fake Anthropic Messages API on loopback, for tests that run the real ``claude`` (ADR 0070).

``FakeAnthropic`` serves ``POST /v1/messages`` (streamed SSE or plain JSON, as the CLI asks) and
``/v1/messages/count_tokens``. It plays a ``Script`` of turns: each turn is a tuple of
``ToolCall`` (answered as ``tool_use`` blocks) or a text. Only the session's own requests (streamed,
with the full tool list) take a turn; the CLI's side requests (titles, summaries) get a short text.
Each session request body is kept in ``requests`` for asserts. Once the script is played, every
turn is the text ``done``.

``bundled_claude`` is the CLI shipped in the pinned ``claude-agent-sdk`` wheel; ``real_claude_env``
is the environment that points it at the fake API with a temp ``HOME``.
"""

import json
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import claude_agent_sdk

# Names that would send the CLI elsewhere than the fake API or its temp home.
CLEARED_VARIABLES = (
    "CLAUDE_CONFIG_DIR",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)
# A session request carries Claude Code's whole tool list; side requests carry a few or none.
SESSION_TOOLS_OVER = 3
LAST_TEXT = "done"

type Turn = tuple[ToolCall, ...] | str


@dataclass(frozen=True)
class ToolCall:
    """One ``tool_use`` block the fake model asks for."""

    name: str
    input: Mapping[str, Any]


@dataclass
class Script:
    """The turns the fake model plays, in order, one per session request."""

    turns: Sequence[Turn]
    played: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def done(self) -> bool:
        return self.played >= len(self.turns)

    def next_turn(self) -> Turn:
        with self._lock:
            if self.done:
                return LAST_TEXT
            self.played += 1
            return self.turns[self.played - 1]


class FakeAnthropic:
    """A threaded loopback server for the Messages API; use it as a context manager."""

    def __init__(self, script: Script) -> None:
        self.script = script
        self.requests: list[dict[str, Any]] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _error: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def answer(self, body: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        """The content blocks and stop reason for one ``/v1/messages`` request."""
        if not body.get("stream") or len(body.get("tools") or []) <= SESSION_TOOLS_OVER:
            return [{"type": "text", "text": "ok"}], "end_turn"
        self.requests.append(body)
        turn = self.script.next_turn()
        if isinstance(turn, str):
            return [{"type": "text", "text": turn}], "end_turn"
        index = len(self.requests)
        blocks = [
            {
                "type": "tool_use",
                "id": f"toolu_fake_{index}_{n}",
                "name": c.name,
                "input": dict(c.input),
            }
            for n, c in enumerate(turn)
        ]
        return blocks, "tool_use"


def _handler(api: FakeAnthropic) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            del format, args

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length") or 0))
            body: dict[str, Any] = json.loads(raw or b"{}")
            path = self.path.split("?", 1)[0]
            if path == "/v1/messages/count_tokens":
                self._send("application/json", json.dumps({"input_tokens": 10}))
            elif path == "/v1/messages":
                blocks, stop = api.answer(body)
                message = _message(body, blocks, stop)
                if body.get("stream"):
                    self._send("text/event-stream", _events(message))
                else:
                    self._send("application/json", json.dumps(message))
            else:
                self.send_error(404)

        def _send(self, kind: str, text: str) -> None:
            data = text.encode()
            self.send_response(200)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def _message(body: dict[str, Any], blocks: list[dict[str, Any]], stop: str) -> dict[str, Any]:
    return {
        "id": "msg_fake",
        "type": "message",
        "role": "assistant",
        "model": body.get("model", "fake"),
        "content": blocks,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def _events(message: dict[str, Any]) -> str:
    """The message as the SSE stream of the Messages API."""
    start = message | {"content": [], "stop_reason": None}
    events: list[dict[str, Any]] = [{"type": "message_start", "message": start}]
    for index, block in enumerate(message["content"]):
        if block["type"] == "text":
            empty, delta = block | {"text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            empty = block | {"input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        events += [
            {"type": "content_block_start", "index": index, "content_block": empty},
            {"type": "content_block_delta", "index": index, "delta": delta},
            {"type": "content_block_stop", "index": index},
        ]
    events += [
        {
            "type": "message_delta",
            "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def bundled_claude() -> Path:
    """The ``claude`` in the pinned SDK wheel; raises when the wheel ships none."""
    path = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    if not path.is_file():
        raise FileNotFoundError(f"no bundled claude at {path}")
    return path


def real_claude_env(base_url: str, home: Path) -> dict[str, str]:
    """The variables that point the CLI at the fake API, with ``home`` as its ``HOME``.

    Callers also remove ``CLEARED_VARIABLES`` from the environment the CLI inherits.
    """
    no_proxy = ",".join(filter(None, ["127.0.0.1", "localhost", os.environ.get("NO_PROXY")]))
    return {
        "HOME": str(home),
        "ANTHROPIC_BASE_URL": base_url,
        "ANTHROPIC_API_KEY": "fake-key",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
    }
