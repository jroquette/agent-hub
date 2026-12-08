"""What a guard card shows (ADR 0070, "The guard card"): the guard's reason and the call.

Pure. A permission request whose reason starts with ``[hub guard]`` is a guard ask (P2): the
card shows that reason, clipped like a summary (P3), and the tool input, its string values
clipped so the whole input's JSON is at most 64 KiB, with ``"truncated": true`` added when any
was cut (P4, D16). The clip is fair: every string keeps a share, so an Edit keeps both texts
and a MultiEdit each edit's. The fields the card is about (the content, the texts, the command)
get the room the other fields do not use.
"""

import json
from collections.abc import Mapping
from typing import Final

from pydantic import JsonValue

from agent_hub.core.agent_sessions.limits import KIB
from agent_hub.core.agent_sessions.record_text import clip_bytes, text_bytes

GUARD_PREFIX: Final = "[hub guard]"
CARD_INPUT_BYTES: Final = 64 * KIB
TRUNCATED: Final = "truncated"
# The input fields a guard card is about, per tool; other fields share an eighth of the room.
_CARD_FIELDS: Final = {
    "Write": frozenset({"file_path", "content"}),
    "Edit": frozenset({"file_path", "old_string", "new_string"}),
    "MultiEdit": frozenset({"file_path", "edits"}),
    "Bash": frozenset({"command"}),
}
_OTHER_SHARE: Final = 8

type _Path = tuple[str | int, ...]


def is_guard_ask(reason: str | None) -> bool:
    """Whether a request's reason comes from the hub's guard (it starts with ``[hub guard]``)."""
    return reason is not None and reason.startswith(GUARD_PREFIX)


def clip_reason(reason: str | None, limit: int) -> str | None:
    """``reason`` cut to at most ``limit`` UTF-8 bytes; None stays None."""
    return None if reason is None else clip_bytes(reason, limit)


def card_input(
    tool: str, tool_input: Mapping[str, JsonValue], limit: int = CARD_INPUT_BYTES
) -> dict[str, JsonValue] | None:
    """The input a guard card shows: ``tool_input`` whole when its JSON fits in ``limit``
    bytes, else each string value clipped and ``"truncated": true`` added; None for an input
    that is not an object."""
    if not isinstance(tool_input, Mapping):
        return None
    card: dict[str, JsonValue] = dict(tool_input)
    if text_bytes(card) <= limit:
        return card
    card[TRUNCATED] = True
    leaves = _strings(card, ())
    sizes = {path: _json_bytes(text) for path, text in leaves.items()}
    room = limit - text_bytes(_replaced(card, dict.fromkeys(leaves, "")))
    fields = _CARD_FIELDS.get(tool)
    main = [path for path in leaves if fields is None or path[0] in fields]
    other = [path for path in leaves if path not in main]
    caps = _fair_caps(other, sizes, max(room // _OTHER_SHARE, 0) if main else room)
    used = sum(min(sizes[path], caps[path]) for path in other)
    caps |= _fair_caps(main, sizes, max(room - used, 0))
    clipped = {path: _clip_json(text, caps[path]) for path, text in leaves.items()}
    return _replaced(card, clipped)


def _fair_caps(paths: list[_Path], sizes: Mapping[_Path, int], room: int) -> dict[_Path, int]:
    """Each path's byte cap so the caps' sum fits ``room``: small strings keep their size, the
    rest share what is left equally (water-filling)."""
    caps: dict[_Path, int] = {}
    left = sorted(paths, key=lambda path: sizes[path])
    while left:
        share = room // len(left)
        path = left[0]
        if sizes[path] > share:
            caps |= dict.fromkeys(left, share)
            break
        caps[path] = sizes[path]
        room -= sizes[path]
        left.pop(0)
    return caps


def _clip_json(text: str, cap: int) -> str:
    """``text`` cut until its JSON-escaped size (without the quotes) is at most ``cap`` bytes."""
    clipped = clip_bytes(text, cap)
    while (excess := _json_bytes(clipped) - cap) > 0:
        clipped = clip_bytes(clipped, max(len(clipped.encode()) - excess, 0))
    return clipped


def _json_bytes(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False).encode()) - 2


def _strings(value: JsonValue, path: _Path) -> dict[_Path, str]:
    if isinstance(value, str):
        return {path: value}
    if isinstance(value, dict):
        items: list[tuple[str | int, JsonValue]] = list(value.items())
    elif isinstance(value, list):
        items = list(enumerate(value))
    else:
        return {}
    found: dict[_Path, str] = {}
    for key, item in items:
        found |= _strings(item, (*path, key))
    return found


def _replaced(card: dict[str, JsonValue], strings: Mapping[_Path, str]) -> dict[str, JsonValue]:
    return {key: _with_strings(item, strings, (key,)) for key, item in card.items()}


def _with_strings(value: JsonValue, strings: Mapping[_Path, str], path: _Path = ()) -> JsonValue:
    if isinstance(value, str):
        return strings.get(path, value)
    if isinstance(value, dict):
        return {key: _with_strings(item, strings, (*path, key)) for key, item in value.items()}
    if isinstance(value, list):
        return [_with_strings(item, strings, (*path, index)) for index, item in enumerate(value)]
    return value
