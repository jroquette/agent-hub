"""A guard ask in ``auto`` becomes an owner card in a hub web session (AC-4, AC-5; ADR 0070).

The routes over the real ``AgentSessionControl`` and the in-memory driver: a scripted Write
under ``guard.ask_before_edit`` asks with a ``[hub guard]`` reason, as the guard hook does in a
session with ``AGENT_HUB_WEB_SESSION=1``. The card shows the reason and the call, offers no
suggestion (Allow once and Deny only), and the stored record holds the redacted input.
"""

from typing import Any

from agent_hub.core.agent_sessions.driver import (
    Allow,
    PermissionRequest,
    PermissionSuggestion,
    TextBlock,
    ToolCall,
    ToolResult,
)
from agent_hub.core.testing.read_model_builders import WORKDIR_ID

BASE = "/api/v1/agent-sessions"
PROMPT = "Write the ADR."
GUARDED = "agent-hub/docs/adr/0070-x.md"
# The guard's own wording for an ask_before_edit path (guard.py.tmpl).
REASON = (
    f"[hub guard] {GUARDED} matches guard.ask_before_edit `agent-hub/docs/adr/**` (hub.json): "
    "plan and approval first; confirm this change is intended"
)
# Synthetic, shaped like the secret it stands for; never a real value.
TOKEN = "ghp_" + "Ab1" * 12
CONTENT = f"# 0070. Guard cards\n\nExample token: {TOKEN}\n"
WRITE = {"file_path": GUARDED, "content": CONTENT}
OTHER = {"file_path": "agent-hub/docs/notes.md", "content": "Free to write.\n"}
ALWAYS = PermissionSuggestion(
    index=0,
    destination="localSettings",
    rule={
        "type": "addRules",
        "rules": [{"toolName": "Write"}],
        "behavior": "allow",
        "destination": "localSettings",
    },
)
GUARD_ASK = PermissionRequest(
    request_id="req-1", tool="Write", input=WRITE, suggestions=(ALWAYS,), reason=REASON
)
TURN = (
    ToolCall(tool_use_id="tool-1", name="Write", input=WRITE),
    GUARD_ASK,
    ToolResult(tool_use_id="tool-1", content="written"),
    ToolCall(tool_use_id="tool-2", name="Write", input=OTHER),
    ToolResult(tool_use_id="tool-2", content="written"),
    TextBlock(block=0, text="Both written."),
)


def _waiting_in_auto(open_agent_session_app: Any) -> tuple[Any, str]:
    app = open_agent_session_app(replies={PROMPT: TURN})
    body = {"project": "demo", "workdir_id": WORKDIR_ID, "mode": "auto", "prompt": PROMPT}
    created = app.client.post(BASE, json=body)
    assert created.status_code == 201, created.text
    session_id = str(created.json()["id"])
    app.until_status(session_id, "waiting_permission")
    return app, session_id


def test_guard_ask_in_auto_becomes_card_when_hub_web_session(open_agent_session_app: Any) -> None:
    app, session_id = _waiting_in_auto(open_agent_session_app)
    card = app.get(session_id)["open_permission"]

    always = app.client.post(
        f"{BASE}/{session_id}/permissions/req-1", json={"decision": "always", "suggestion": 0}
    )
    allowed = app.client.post(f"{BASE}/{session_id}/permissions/req-1", json={"decision": "allow"})
    idle = app.until_status(session_id, "idle")

    assert app.get(session_id)["mode"] == "auto"
    assert (card["request_id"], card["tool"], card["reason"]) == ("req-1", "Write", REASON)
    assert card["input"] == WRITE
    assert card["suggestions"] == []
    assert always.status_code == 422, always.text
    assert allowed.status_code == 200, allowed.text
    assert app.driver.answers == {"req-1": Allow()}
    assert idle["open_permission"] is None
    kinds = app.kinds(session_id)
    assert kinds.count("permission.request") == 1
    assert kinds.count("tool.call") == 2
    assert kinds.index("permission.decision") < len(kinds) - 1 - kinds[::-1].index("tool.call")


def test_guard_card_carries_input_when_guard_asks(open_agent_session_app: Any) -> None:
    app, session_id = _waiting_in_auto(open_agent_session_app)
    live = app.get(session_id)["open_permission"]

    stored = [r for r in app.rig.records(session_id) if r.kind == "permission.request"]

    assert live["input"]["content"] == CONTENT
    assert len(stored) == 1
    body = stored[0].body
    assert body["reason"] == REASON
    assert body["input"]["file_path"] == GUARDED
    assert body["input"]["content"] == CONTENT.replace(TOKEN, "[redacted: github token]")
    assert body["suggestions"] == []
