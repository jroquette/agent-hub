from collections.abc import Callable

import pytest
from pydantic import JsonValue

from agent_hub.core.agent_sessions.agent_session import PermissionDecision
from agent_hub.core.agent_sessions.driver import (
    PermissionRequest,
    PermissionSuggestion,
    TextBlock,
)
from agent_hub.core.agent_sessions.errors import InvalidDecisionError
from agent_hub.core.agent_sessions.permission_input import (
    CARD_INPUT_BYTES,
    GUARD_PREFIX,
    card_input,
    clip_reason,
    is_guard_ask,
)
from agent_hub.core.agent_sessions.record_text import text_bytes
from agent_hub.core.testing.agent_session_rig import Rig

type MakeRig = Callable[..., Rig]

BIG = "x" * (100 * 1024)
GUARD_REASON = f"{GUARD_PREFIX} writing to a guarded path: confirm"
LOCAL_ALLOW = PermissionSuggestion(
    index=0,
    destination="localSettings",
    rule={
        "type": "addRules",
        "rules": [{"toolName": "Write", "ruleContent": "/w/**"}],
        "behavior": "allow",
        "destination": "localSettings",
    },
)
GUARD_ASK = PermissionRequest(
    request_id="req-1",
    tool="Write",
    input={"file_path": "/w/a.py", "content": BIG},
    suggestions=(LOCAL_ALLOW,),
    reason=GUARD_REASON,
)


def _edit(old: str, new: str) -> dict[str, JsonValue]:
    return {"old_string": old, "new_string": new}


@pytest.mark.parametrize(
    ("tool", "tool_input", "kept"),
    [
        pytest.param("Write", {"file_path": "/w/a.py", "content": BIG}, ["content"], id="write"),
        pytest.param(
            "Edit",
            {"file_path": "/w/a.py"} | _edit(BIG, BIG),
            ["old_string", "new_string"],
            id="edit",
        ),
        pytest.param(
            "MultiEdit",
            {"file_path": "/w/a.py", "edits": [_edit(BIG, "y" * 10), _edit("z" * 10, BIG)]},
            ["edits"],
            id="multiedit",
        ),
        pytest.param(
            "Bash", {"command": f"echo {BIG} > f", "description": BIG}, ["command"], id="bash"
        ),
    ],
)
def test_clips_guard_card_input_when_tool_input_given(
    tool: str, tool_input: dict[str, JsonValue], kept: list[str]
) -> None:
    card = card_input(tool, tool_input, CARD_INPUT_BYTES)

    assert card is not None
    assert text_bytes(card) <= CARD_INPUT_BYTES
    assert card["truncated"] is True
    assert card.get("file_path") == tool_input.get("file_path")
    for key in kept:
        assert card[key]
    if tool == "MultiEdit":
        edits = card["edits"]
        assert isinstance(edits, list)
        assert len(edits) == 2
        for edit in edits:
            assert isinstance(edit, dict)
            assert edit["old_string"]
            assert edit["new_string"]
        assert edits[0]["new_string"] == "y" * 10
        assert edits[1]["old_string"] == "z" * 10
    if tool == "Bash":
        command = card["command"]
        assert isinstance(command, str)
        assert command.startswith("echo xxx")
        assert len(command.encode()) > CARD_INPUT_BYTES // 2


def test_keeps_card_input_when_input_within_limit() -> None:
    tool_input: dict[str, JsonValue] = {"file_path": "/w/a.py", "content": "print(1)\n"}

    assert card_input("Write", tool_input, CARD_INPUT_BYTES) == tool_input


def test_gives_no_card_input_when_input_not_object() -> None:
    assert card_input("Write", ["not", "an", "object"], CARD_INPUT_BYTES) is None  # type: ignore[arg-type]


def test_clips_reason_when_reason_over_limit() -> None:
    reason = GUARD_PREFIX + " " + "é" * 5000

    clipped = clip_reason(reason, 4096)

    assert clipped is not None
    assert len(clipped.encode()) <= 4096
    assert clipped.startswith(GUARD_PREFIX)
    assert clip_reason("short", 4096) == "short"
    assert clip_reason(None, 4096) is None


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        pytest.param("[hub guard] writing to a guarded path: confirm", True, id="guard"),
        pytest.param("[settings hook] some other reason", False, id="other-hook"),
        pytest.param(None, False, id="none"),
    ],
)
def test_is_guard_ask_when_reason_has_guard_prefix(reason: str | None, *, expected: bool) -> None:
    assert is_guard_ask(reason) is expected


# A guard ask in a live session (ADR 0070, "The guard card")


async def _waiting(make_rig: MakeRig, request: PermissionRequest) -> Rig:
    rig = make_rig(replies={"Ask first.": (request, TextBlock(block=0, text="done"))})
    created = await rig.create("Ask first.")
    await rig.until_status(created.id, "waiting_permission")
    return rig


def _stored_request(rig: Rig) -> dict[str, JsonValue]:
    records = rig.records(rig.created[0].id)
    return next(r.body for r in records if r.kind == "permission.request")


@pytest.mark.anyio
async def test_drops_suggestions_when_guard_asks(make_rig: MakeRig) -> None:
    rig = await _waiting(make_rig, GUARD_ASK)

    snapshot = await rig.control.snapshot(rig.created[0].id)
    stored = _stored_request(rig)

    view = snapshot.open_permission
    assert view is not None
    assert view.suggestions == ()
    assert view.reason == GUARD_REASON
    assert view.input == card_input("Write", GUARD_ASK.input)
    assert stored["suggestions"] == []
    assert stored["reason"] == GUARD_REASON
    assert isinstance(stored["input"], dict)
    assert stored["input"]["truncated"] is True


@pytest.mark.anyio
async def test_refuses_always_when_guard_asks(make_rig: MakeRig) -> None:
    rig = await _waiting(make_rig, GUARD_ASK)

    with pytest.raises(InvalidDecisionError):
        await rig.control.answer(
            rig.created[0].id, "req-1", PermissionDecision(decision="always", suggestion=0)
        )

    assert rig.driver.answers == {}


@pytest.mark.anyio
async def test_keeps_suggestions_when_reason_is_not_guard(make_rig: MakeRig) -> None:
    reason = "[settings hook] " + "é" * 5000
    request = GUARD_ASK.model_copy(update={"reason": reason})
    rig = await _waiting(make_rig, request)

    snapshot = await rig.control.snapshot(rig.created[0].id)
    stored = _stored_request(rig)

    view = snapshot.open_permission
    assert view is not None
    assert view.suggestions == (LOCAL_ALLOW,)
    assert view.input is None
    assert view.reason == clip_reason(reason, 4 * 1024)
    assert stored["reason"] == view.reason
    assert "input" not in stored
