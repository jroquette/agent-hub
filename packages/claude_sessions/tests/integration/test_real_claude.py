"""The real ``claude`` bundled in the SDK wheel, driven against a fake Anthropic API (ADR 0070).

Each test starts ``fake_anthropic.FakeAnthropic`` on loopback with a scripted list of turns, and
runs the bundled CLI with a temp ``HOME`` (no ``.claude.json``, so no trust entry) and no
``CLAUDE_CONFIG_DIR``. Nothing reaches the network. A missing bundled binary fails the test.
"""

from pathlib import Path
from typing import Any

import anyio
import pytest
from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    ResultMessage,
    ToolPermissionContext,
)

from agent_hub.claude_sessions.testing.fake_anthropic import (
    CLEARED_VARIABLES,
    FakeAnthropic,
    Script,
    ToolCall,
    bundled_claude,
    real_claude_env,
)

pytestmark = pytest.mark.anyio

TURN_SECONDS = 30


async def test_runs_scripted_tool_call_when_fake_api_serves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in CLEARED_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    cwd = tmp_path / "work"
    home.mkdir()
    cwd.mkdir()
    asked: list[str] = []

    async def can_use_tool(
        name: str, _data: dict[str, Any], _context: ToolPermissionContext
    ) -> PermissionResultAllow:
        asked.append(name)
        return PermissionResultAllow()

    script = Script([(ToolCall("Bash", {"command": "echo hi"}),), "done"])
    with FakeAnthropic(script) as api:
        options = ClaudeAgentOptions(
            cli_path=str(bundled_claude()),
            cwd=str(cwd),
            permission_mode="default",
            can_use_tool=can_use_tool,
            env=real_claude_env(api.base_url, home),
        )
        with anyio.fail_after(TURN_SECONDS):
            async with ClaudeSDKClient(options) as client:
                await client.query("run it")
                messages = [m async for m in client.receive_response()]

    # The CLI runs a read-only command such as `echo` without asking `can_use_tool`.
    assert asked == []
    assert isinstance(messages[-1], ResultMessage)
    assert messages[-1].subtype == "success"
    assert script.done
    results = [
        block
        for message in api.requests[-1]["messages"]
        if isinstance(message["content"], list)
        for block in message["content"]
        if block.get("type") == "tool_result"
    ]
    assert len(results) == 1
    assert "hi" in str(results[0]["content"])
    assert (
        not (home / ".claude.json").exists()
        or "hasTrustDialogAccepted" not in (home / ".claude.json").read_text()
    )
