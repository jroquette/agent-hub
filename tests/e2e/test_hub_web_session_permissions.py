"""``hub web`` sessions on the real ``claude`` (the CLI bundled in the SDK wheel) against the fake
Anthropic API (ADR 0070): the fixture ``real_claude_web`` gives a hub made by ``hub init``, a
sibling repo, a ``$TMPDIR`` folder and a ``HOME`` with no trust entry.

The fixture turns Claude Code's sandbox off in the hub's ``settings.local.json`` (change request
3, A3): with ``bwrap`` (CI) the sandbox would approve Bash reads before the session's folders
(``add_dirs``) count, and without it (some machines) the sandbox fails to start, so the same
test would prove different things. With it off, the permission rules and ``add_dirs`` decide.
"""

import json
import os
import time
from collections.abc import Sequence
from typing import Any

import anyio
import httpx
import pytest
from claude_agent_sdk import ClaudeSDKClient, PermissionResultDeny, ToolPermissionContext

from agent_hub.claude_sessions.options import claude_path, sdk_options
from agent_hub.claude_sessions.testing.fake_anthropic import CLEARED_VARIABLES, ToolCall
from agent_hub.core.agent_sessions.driver import StartSpec
from tests.e2e.conftest import REAL_CLAUDE_TURN_SECONDS, RealClaudeWeb

AGENT_SESSIONS = "/api/v1/agent-sessions"


def _kinds_until_result(client: httpx.Client, session_id: str) -> list[str]:
    """The record kinds of the session's log, once it holds a ``result`` or an ``error``."""
    deadline = time.monotonic() + REAL_CLAUDE_TURN_SECONDS
    while True:
        page = client.get(f"{AGENT_SESSIONS}/{session_id}/events", params={"limit": 500})
        assert page.status_code == 200, page.text
        kinds = [record["kind"] for record in page.json()["items"]]
        if "result" in kinds or "error" in kinds:
            return kinds
        assert time.monotonic() < deadline, f"no result within the turn: {kinds}"
        time.sleep(0.2)


def _records_denying_cards(client: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    """The session's log once it holds a ``result`` or an ``error``. Every card on the way is
    denied as soon as it shows, so a session waiting on one ends its turn instead of hanging."""
    deadline = time.monotonic() + REAL_CLAUDE_TURN_SECONDS
    answered: set[str] = set()
    while True:
        page = client.get(f"{AGENT_SESSIONS}/{session_id}/events", params={"limit": 500})
        assert page.status_code == 200, page.text
        records: list[dict[str, Any]] = page.json()["items"]
        for record in records:
            request_id = record["body"].get("request_id")
            if record["kind"] != "permission.request" or request_id in answered:
                continue
            answered.add(request_id)
            denied = client.post(
                f"{AGENT_SESSIONS}/{session_id}/permissions/{request_id}",
                json={"decision": "deny", "message": "The test denies every card."},
            )
            assert denied.status_code in (200, 409), denied.text
        kinds = [record["kind"] for record in records]
        if "result" in kinds or "error" in kinds:
            return records
        assert time.monotonic() < deadline, f"no result within the turn: {kinds}"
        time.sleep(0.2)


def _call_key(name: str, given: Any) -> str:
    """One call as text: the tool and the path it reads or the command it runs."""
    target = given.get("command") or given.get("file_path") if isinstance(given, dict) else given
    return f"{name}: {target}"


def _workspace_reads(web: RealClaudeWeb) -> tuple[list[ToolCall], list[ToolCall]]:
    """Reads in the sibling repo, in ``$TMPDIR`` and in the hub (the session's cwd): the ones
    that run with no card (AC-1), then the ones that still ask (A3: a ``cd <dir> && <relative
    read>`` while a ``Read()`` deny rule exists, and ``git -C``), left to a follow-up ticket."""
    repo, temp_dir, hub = web.repo.resolve(), web.temp_dir.resolve(), web.hub.resolve()
    no_card = [
        ToolCall("Read", {"file_path": f"{repo}/README.md"}),
        ToolCall("Bash", {"command": f"cat {repo}/README.md"}),
        ToolCall("Bash", {"command": f"grep -n hello {repo}/README.md"}),
        ToolCall("Bash", {"command": f"ls -la {repo}"}),
        ToolCall("Read", {"file_path": f"{temp_dir}/note.txt"}),
        ToolCall("Bash", {"command": f"cat {temp_dir}/note.txt | head -2"}),
        ToolCall("Read", {"file_path": f"{hub}/AGENTS.md"}),
    ]
    asks = [
        ToolCall("Bash", {"command": f"cd {temp_dir} && cat note.txt | head -2"}),
        ToolCall("Bash", {"command": f"git -C {repo} log --oneline -5"}),
        # Probed (A3 item 2): both ask with the bundled CLI.
        ToolCall("Bash", {"command": f"cd {repo} && git log --oneline -5"}),
        ToolCall("Bash", {"command": f"cd {repo} && grep -n hello README.md | head -20"}),
    ]
    return no_card, asks


def _requests_per_call(records: Sequence[dict[str, Any]]) -> dict[str, int]:
    """How many ``permission.request`` records follow each ``tool.call``, before the next one."""
    counts: dict[str, int] = {}
    current = ""
    for record in records:
        body = record["body"]
        if record["kind"] == "tool.call":
            current = _call_key(body["name"], body["input"])
            counts.setdefault(current, 0)
        elif record["kind"] == "permission.request":
            counts[current] = counts.get(current, 0) + 1
    return counts


async def _asked_without_add_dirs(web: RealClaudeWeb, calls: Sequence[ToolCall]) -> list[str]:
    """The calls the bundled CLI asks about in the hub, started as ``hub web`` starts it but
    with no ``add_dirs`` (the negative control, A3 item 4); every request is denied."""
    asked: list[str] = []

    async def can_use_tool(
        name: str, given: dict[str, Any], _context: ToolPermissionContext
    ) -> PermissionResultDeny:
        asked.append(_call_key(name, given))
        return PermissionResultDeny(message="The control denies every request.")

    environ = {
        name: value
        for name, value in {**os.environ, **web.cli_env}.items()
        if name not in CLEARED_VARIABLES
    }
    cli_path = claude_path(environ)
    assert cli_path is not None
    spec = StartSpec(cwd=str(web.hub.resolve()), mode="default")
    assert spec.add_dirs == ()
    options = sdk_options(spec, can_use_tool=can_use_tool, cli_path=cli_path, environ=environ)
    web.play([(call,) for call in calls])
    with anyio.fail_after(REAL_CLAUDE_TURN_SECONDS):
        async with ClaudeSDKClient(options) as client:
            await client.query("Read the README of the repo, the note and the hub's AGENTS.md.")
            async for _message in client.receive_response():
                pass
    return asked


def test_reads_run_without_card_when_home_has_no_trust(
    real_claude_web: RealClaudeWeb, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in CLEARED_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    (real_claude_web.temp_dir / "note.txt").write_text("first\nsecond\nthird\n", encoding="utf-8")
    no_card, asks = _workspace_reads(real_claude_web)
    calls = [*no_card, *asks]
    logs: dict[str, list[dict[str, Any]]] = {}
    scripts_done: dict[str, bool] = {}

    with real_claude_web.client() as client:
        for mode in ("default", "acceptEdits"):
            real_claude_web.play([(call,) for call in calls])
            created = client.post(
                AGENT_SESSIONS,
                json={
                    "project": real_claude_web.project,
                    "workdir_id": real_claude_web.hub_workdir_id,
                    "prompt": "Read the README of the repo, the note and the hub's AGENTS.md.",
                    "mode": mode,
                },
            )
            assert created.status_code == 201, created.text
            session_id = created.json()["id"]
            logs[mode] = _records_denying_cards(client, session_id)
            scripts_done[mode] = real_claude_web.api.script.done
            closed = client.post(f"{AGENT_SESSIONS}/{session_id}/close", json={})
            assert closed.status_code == 200, closed.text
    control = anyio.run(_asked_without_add_dirs, real_claude_web, calls)

    expected_requests = {
        **{_call_key(call.name, call.input): 0 for call in no_card},
        **{_call_key(call.name, call.input): 1 for call in asks},
    }
    assert {mode: _requests_per_call(records) for mode, records in logs.items()} == {
        "default": expected_requests,
        "acceptEdits": expected_requests,
    }
    assert scripts_done == {"default": True, "acceptEdits": True}
    expected_calls = [(call.name, dict(call.input)) for call in calls]
    for mode, records in logs.items():
        tool_calls = [record["body"] for record in records if record["kind"] == "tool.call"]
        results = {
            record["body"]["tool_use_id"]: record["body"]
            for record in records
            if record["kind"] == "tool.result"
        }
        assert [(call["name"], call["input"]) for call in tool_calls] == expected_calls, mode
        no_card_results = [results[call["tool_use_id"]]["is_error"] for call in tool_calls]
        assert no_card_results[: len(no_card)] == [False] * len(no_card), (mode, results)
    repo, temp_dir = real_claude_web.repo.resolve(), real_claude_web.temp_dir.resolve()
    assert f"Read: {temp_dir}/note.txt" in control, control
    assert f"Bash: cat {temp_dir}/note.txt | head -2" in control, control
    repo_reads = {_call_key(c.name, c.input) for c in no_card if str(repo) in str(c.input)}
    assert repo_reads & set(control), control


def test_starts_session_through_hub_web_when_claude_is_real(
    real_claude_web: RealClaudeWeb,
) -> None:
    real_claude_web.play(["Hello from the fake model."])
    settings = json.loads((real_claude_web.hub / ".claude" / "settings.json").read_text())
    assert settings["permissions"]["additionalDirectories"] == [f"../{real_claude_web.repo.name}"]

    with real_claude_web.client() as client:
        created = client.post(
            AGENT_SESSIONS,
            json={
                "project": real_claude_web.project,
                "workdir_id": real_claude_web.hub_workdir_id,
                "prompt": "Say hello.",
                "mode": "default",
            },
        )
        assert created.status_code == 201, created.text
        kinds = _kinds_until_result(client, created.json()["id"])

    assert "init" in kinds
    assert "result" in kinds, kinds
    assert real_claude_web.api.script.done
    trust_file = real_claude_web.home / ".claude.json"
    projects = json.loads(trust_file.read_text()).get("projects", {}) if trust_file.exists() else {}
    assert not projects.get(str(real_claude_web.hub), {}).get("hasTrustDialogAccepted")
