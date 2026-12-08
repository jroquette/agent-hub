"""The real ``claude`` bundled in the SDK wheel, driven against a fake Anthropic API (ADR 0070).

Each test starts ``fake_anthropic.FakeAnthropic`` on loopback with a scripted list of turns, and
runs the bundled CLI with a temp ``HOME`` (no ``.claude.json``, so no trust entry) and no
``CLAUDE_CONFIG_DIR``. Nothing reaches the network. A missing bundled binary fails the test.
On Linux the CLI's sandbox needs ``bwrap`` and ``socat``: without them the sandbox test fails, and
CI's setup installs them (``.github/actions/setup``, input ``sandbox``).
"""

import json
import shutil
import sys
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


async def test_runs_bash_when_hub_settings_enable_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "linux":
        assert shutil.which("bwrap") and shutil.which("socat"), (
            "the CLI's sandbox needs bubblewrap and socat on Linux"
        )
    for name in CLEARED_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    cwd = tmp_path / "work"
    outside = tmp_path / "outside"
    for folder in (home, cwd / ".claude", outside):
        folder.mkdir(parents=True)
    # The hub's sandbox settings: no command may run outside the sandbox.
    (cwd / ".claude" / "settings.json").write_text(
        json.dumps({"sandbox": {"enabled": True, "allowUnsandboxedCommands": False}})
    )

    async def can_use_tool(
        _name: str, _data: dict[str, Any], _context: ToolPermissionContext
    ) -> PermissionResultAllow:
        return PermissionResultAllow()

    command = f"touch inside; touch {outside}/escaped; echo exit=$?"
    script = Script([(ToolCall("Bash", {"command": command}),), "done"])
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
    # The command ran inside the sandbox: it wrote in its folder and nowhere else.
    assert "exit=1" in str(results[0]["content"])
    assert (cwd / "inside").exists()
    assert not (outside / "escaped").exists()
