from collections.abc import Callable

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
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
    MAX_CARD_DEPTH,
    MAX_CARD_VALUES,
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


def test_drops_edits_when_many_short_edits_over_limit() -> None:
    edits: list[JsonValue] = [_edit(f"a{i}", f"b{i}") for i in range(3000)]
    tool_input: dict[str, JsonValue] = {"file_path": "/w/a.py", "edits": edits}
    emptied: dict[str, JsonValue] = {"file_path": "", "edits": [_edit("", "") for _ in edits]}
    assert text_bytes(emptied) > CARD_INPUT_BYTES

    card = card_input("MultiEdit", tool_input, CARD_INPUT_BYTES)

    assert card is not None
    assert text_bytes(card) <= CARD_INPUT_BYTES
    assert card["truncated"] is True
    assert card["file_path"] == "/w/a.py"
    kept = card["edits"]
    assert isinstance(kept, list)
    assert 0 < len(kept) < len(edits)
    assert kept == edits[: len(kept)]


def test_drops_key_when_key_alone_over_limit() -> None:
    huge = "k" * (1024 * 1024)
    tool_input: dict[str, JsonValue] = {"file_path": "/w/a.py", "content": "x", huge: 1}

    card = card_input("Write", tool_input, CARD_INPUT_BYTES)

    assert card == {"file_path": "/w/a.py", "content": "x", "truncated": True}


class _CountingList(list[JsonValue]):
    """A list that counts the items each pass reads through ``iter``."""

    passes: list[int]

    def __iter__(self):  # type: ignore[no-untyped-def]
        self.passes.append(0)
        for item in super().__iter__():
            self.passes[-1] += 1
            yield item


def test_reads_at_most_max_card_values_when_input_has_many_values() -> None:
    many = _CountingList(["a"] * 200_000)
    many.passes = []

    card = card_input("Other", {"items": many}, CARD_INPUT_BYTES)

    assert card is not None
    assert text_bytes(card) <= CARD_INPUT_BYTES
    items = card["items"]
    assert isinstance(items, list)
    assert len(items) < MAX_CARD_VALUES
    # One pass measures the whole input's JSON; the cut reads at most MAX_CARD_VALUES items.
    assert len(many.passes) == 2
    assert many.passes[0] == len(many)
    assert many.passes[1] <= MAX_CARD_VALUES + 1


_SCALARS = st.none() | st.booleans() | st.integers() | st.text(max_size=300)
_VALUES = st.recursive(
    _SCALARS,
    lambda inner: st.lists(inner, max_size=40) | st.dictionaries(st.text(max_size=80), inner),
    max_leaves=400,
)


@settings(max_examples=150, deadline=None)
@given(
    tool=st.sampled_from(["Write", "Edit", "MultiEdit", "Bash", "Other"]),
    tool_input=st.dictionaries(
        st.sampled_from(["file_path", "content", "edits", "command", "truncated"])
        | st.text(max_size=200),
        _VALUES,
    ),
    limit=st.integers(min_value=18, max_value=4096),
)
def test_keeps_card_within_limit_when_any_input_given_property(
    tool: str, tool_input: dict[str, JsonValue], limit: int
) -> None:
    card = card_input(tool, tool_input, limit)

    assert card is not None
    assert text_bytes(card) <= limit
    if card != tool_input:
        assert card["truncated"] is True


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


GITHUB_TOKEN = "ghp_" + "Ab1" * 12


@pytest.mark.anyio
async def test_stores_no_part_of_secret_when_clip_falls_inside_it(make_rig: MakeRig) -> None:
    plain = card_input("Write", {"file_path": "/w/a.py", "content": BIG})
    assert plain is not None
    shown = plain["content"]
    assert isinstance(shown, str)
    cut = len(shown) - 1  # the characters kept before the "…"
    start = cut - 6  # the clip keeps "ghp_Ab", which no redaction rule recognises alone
    content = BIG[: start - 1] + " " + GITHUB_TOKEN + " " + BIG[start:]
    request = GUARD_ASK.model_copy(update={"input": {"file_path": "/w/a.py", "content": content}})
    live = card_input("Write", request.input)
    assert live is not None
    assert str(live["content"]).endswith(" " + GITHUB_TOKEN[:6] + "…")
    assert GITHUB_TOKEN not in str(live["content"])
    rig = await _waiting(make_rig, request)

    stored = _stored_request(rig)

    stored_input = stored["input"]
    assert isinstance(stored_input, dict)
    assert stored_input["truncated"] is True
    assert "ghp_" not in str(stored_input)
    assert text_bytes(stored_input) <= CARD_INPUT_BYTES


@pytest.mark.anyio
async def test_stores_no_part_of_secret_when_reason_clip_falls_inside_it(
    make_rig: MakeRig,
) -> None:
    limit = 4 * 1024
    start = limit - 3 - 6  # the clip keeps "ghp_Ab" before its 3-byte "…"
    filler = "x" * (start - len(GUARD_PREFIX) - 2)
    reason = f"{GUARD_PREFIX} {filler} {GITHUB_TOKEN} tail"
    assert reason.index(GITHUB_TOKEN) == start
    request = GUARD_ASK.model_copy(update={"reason": reason})
    rig = await _waiting(make_rig, request)

    snapshot = await rig.control.snapshot(rig.created[0].id)
    stored = _stored_request(rig)

    view = snapshot.open_permission
    assert view is not None
    assert view.reason == clip_reason(reason, limit)
    assert str(view.reason).endswith(" " + GITHUB_TOKEN[:6] + "…")
    stored_reason = stored["reason"]
    assert isinstance(stored_reason, str)
    assert stored_reason.startswith(GUARD_PREFIX)
    assert "ghp_" not in stored_reason
    assert len(stored_reason.encode()) <= limit


def _depth(value: JsonValue) -> int:
    if isinstance(value, list):
        return 1 + max(map(_depth, value), default=0)
    if isinstance(value, dict):
        return 1 + max(map(_depth, value.values()), default=0)
    return 0


def test_drops_deep_values_when_input_nested_deeper_than_max_card_depth() -> None:
    nested: JsonValue = "x"
    for _ in range(496):  # the smallest depth that raised RecursionError before the limit
        nested = [nested]
    tool_input: dict[str, JsonValue] = {"file_path": "/w/a.py", "content": BIG, "z": nested}

    card = card_input("Write", tool_input, CARD_INPUT_BYTES)

    assert card is not None
    assert text_bytes(card) <= CARD_INPUT_BYTES
    assert card["truncated"] is True
    assert card["file_path"] == "/w/a.py"
    assert 0 < _depth(card["z"]) <= MAX_CARD_DEPTH


def test_pins_card_limits_when_adr_0070_states_them() -> None:
    assert (CARD_INPUT_BYTES, MAX_CARD_VALUES, MAX_CARD_DEPTH) == (65536, 4096, 64)
