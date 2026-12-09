"""``hub web`` sessions on the real ``claude`` (the CLI bundled in the SDK wheel) against the fake
Anthropic API (ADR 0070): the fixture ``real_claude_web`` gives a hub made by ``hub init``, a
sibling repo, a ``$TMPDIR`` folder and a ``HOME`` with no trust entry."""

import json
import time
from typing import Any

import httpx

from agent_hub.claude_sessions.testing.fake_anthropic import ToolCall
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


def _workspace_reads(web: RealClaudeWeb) -> list[ToolCall]:
    """Reads in the sibling repo, in ``$TMPDIR`` and in the hub (the session's cwd)."""
    repo, temp_dir, hub = web.repo.resolve(), web.temp_dir.resolve(), web.hub.resolve()
    return [
        ToolCall("Read", {"file_path": f"{repo}/README.md"}),
        ToolCall("Bash", {"command": f"cd {repo} && grep -n hello README.md | head -20"}),
        ToolCall("Bash", {"command": f"cat {repo}/README.md"}),
        ToolCall("Bash", {"command": f"ls -la {repo}"}),
        ToolCall("Bash", {"command": f"git -C {repo} log --oneline -5"}),
        ToolCall("Read", {"file_path": f"{temp_dir}/note.txt"}),
        ToolCall("Bash", {"command": f"cd {temp_dir} && cat note.txt | head -2"}),
        ToolCall("Read", {"file_path": f"{hub}/AGENTS.md"}),
    ]


def test_reads_run_without_card_when_home_has_no_trust(real_claude_web: RealClaudeWeb) -> None:
    (real_claude_web.temp_dir / "note.txt").write_text("first\nsecond\nthird\n", encoding="utf-8")
    reads = _workspace_reads(real_claude_web)
    logs: dict[str, list[dict[str, Any]]] = {}
    scripts_done: dict[str, bool] = {}

    with real_claude_web.client() as client:
        for mode in ("default", "acceptEdits"):
            real_claude_web.play([(call,) for call in reads])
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

    asked = {
        mode: [
            f"{record['body']['tool']}: {record['body']['summary']}"
            for record in records
            if record["kind"] == "permission.request"
        ]
        for mode, records in logs.items()
    }
    assert asked == {"default": [], "acceptEdits": []}
    assert scripts_done == {"default": True, "acceptEdits": True}
    expected_calls = [(call.name, dict(call.input)) for call in reads]
    for mode, records in logs.items():
        calls = [record["body"] for record in records if record["kind"] == "tool.call"]
        results = {
            record["body"]["tool_use_id"]: record["body"]
            for record in records
            if record["kind"] == "tool.result"
        }
        assert [(call["name"], call["input"]) for call in calls] == expected_calls, mode
        assert [results[call["tool_use_id"]]["is_error"] for call in calls] == [False] * len(
            reads
        ), (mode, results)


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
