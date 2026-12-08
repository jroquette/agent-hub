import pytest
from pydantic import JsonValue

from agent_hub.core.agent_sessions.permission_input import (
    CARD_INPUT_BYTES,
    GUARD_PREFIX,
    card_input,
    clip_reason,
    is_guard_ask,
)
from agent_hub.core.agent_sessions.record_text import text_bytes

BIG = "x" * (100 * 1024)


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
