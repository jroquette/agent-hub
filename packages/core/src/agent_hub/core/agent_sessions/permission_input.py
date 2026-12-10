"""What a guard card shows (ADR 0070, "The guard card"): the guard's reason and the call.

Pure. A permission request whose reason starts with ``[hub guard]`` is a guard ask (P2): the
card shows that reason, clipped like a summary (P3), and the tool input, cut so the whole
input's JSON is at most 64 KiB, with ``"truncated": true`` added when anything was cut (P4,
D16). The cut keeps the input's shape first: the fields the card is about (Write's path and
content, Edit's path and texts, MultiEdit's path and edits, Bash's command) come first, then
the other fields; a field, list item or key that no longer fits is dropped with all that
follows it in its object or list, and a nested object is kept whole or not at all, so a
MultiEdit keeps its first edits, each with both texts. At most ``MAX_CARD_VALUES`` values are
read. Then the strings kept are clipped fairly: every string keeps a share, the small ones
whole, and the fields the card is about get the room the other fields do not use.
"""

import itertools
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Final

from pydantic import JsonValue

from agent_hub.core.agent_sessions.limits import KIB
from agent_hub.core.agent_sessions.record_text import clip_bytes, compact_json, text_bytes
from agent_hub.core.redaction.redact import redact_text, redact_value

GUARD_PREFIX: Final = "[hub guard]"
CARD_INPUT_BYTES: Final = 64 * KIB
TRUNCATED: Final = "truncated"
# The most values (strings, other scalars, lists and objects) a cut card reads from the input.
MAX_CARD_VALUES: Final = 4096
# The deepest a cut card reads into the input: a value nested deeper is dropped.
MAX_CARD_DEPTH: Final = 64
# The input fields a guard card is about, per tool, in the order they are kept; other fields
# share an eighth of the room.
_CARD_FIELDS: Final[Mapping[str, tuple[str, ...]]] = {
    "Write": ("file_path", "content"),
    "Edit": ("file_path", "old_string", "new_string"),
    "MultiEdit": ("file_path", "edits"),
    "Bash": ("command",),
}
_OTHER_SHARE: Final = 8
# The bytes of its text a kept string is sure of, when it is that long.
_STRING_FLOOR: Final = 256

type _Path = tuple[str | int, ...]


class _Dropped:
    """A value that did not fit the card."""


_DROPPED: Final = _Dropped()


@dataclass
class _Shape:
    """The walk that keeps the input's shape: the bytes left (for the JSON with every string
    empty, plus each kept string's floor), the values read, and the strings kept."""

    left: int
    read: int = 0
    strings: list[tuple[_Path, str, int]] = field(default_factory=list)

    def take(self, value: JsonValue, path: _Path) -> JsonValue | _Dropped:
        """``value`` as far as it fits, or ``_DROPPED`` (nothing charged) when nothing does or
        it lies deeper than ``MAX_CARD_DEPTH``."""
        if self.read >= MAX_CARD_VALUES or len(path) > MAX_CARD_DEPTH:
            return _DROPPED
        self.read += 1
        if isinstance(value, str):
            size = _json_bytes(value)
            return self._charge(2 + min(size, _STRING_FLOOR), value, (path, value, size))
        if isinstance(value, list):
            return self._list(value, path)
        if isinstance(value, dict):
            return self._object(value, path)
        return self._charge(len(compact_json(value).encode()), value)

    def entries(
        self, into: dict[str, JsonValue], items: Iterator[tuple[str, JsonValue]], path: _Path
    ) -> bool:
        """Add ``items`` to ``into`` (not empty: each entry costs a comma) until one does not
        fit; whether all fit."""
        for key, item in items:
            cost = len(compact_json(key).encode()) + 2
            if cost > self.left:
                return False
            self.left -= cost
            taken = self.take(item, (*path, key))
            if isinstance(taken, _Dropped):
                self.left += cost
                return False
            into[key] = taken
        return True

    def _charge(
        self, cost: int, value: JsonValue, string: tuple[_Path, str, int] | None = None
    ) -> JsonValue | _Dropped:
        if cost > self.left:
            return _DROPPED
        self.left -= cost
        if string is not None:
            self.strings.append(string)
        return value

    def _list(self, value: list[JsonValue], path: _Path) -> JsonValue | _Dropped:
        if self.left < 2:
            return _DROPPED
        self.left -= 2
        kept: list[JsonValue] = []
        for index, item in enumerate(value):
            comma = 1 if kept else 0
            if comma > self.left:
                break
            self.left -= comma
            taken = self.take(item, (*path, index))
            if isinstance(taken, _Dropped):
                self.left += comma
                break
            kept.append(taken)
        return kept

    def _object(self, value: dict[str, JsonValue], path: _Path) -> JsonValue | _Dropped:
        left, found = self.left, len(self.strings)
        if left < 2:
            return _DROPPED
        self.left -= 2
        kept: dict[str, JsonValue] = {}
        if self.entries(kept, iter(value.items()), path):
            if kept:
                self.left += 1  # the first entry has no comma
            return kept
        self.left = left
        del self.strings[found:]
        return _DROPPED


def is_guard_ask(reason: str | None) -> bool:
    """Whether a request's reason comes from the hub's guard (it starts with ``[hub guard]``)."""
    return reason is not None and reason.startswith(GUARD_PREFIX)


def clip_reason(reason: str | None, limit: int) -> str | None:
    """``reason`` cut to at most ``limit`` UTF-8 bytes; None stays None."""
    return None if reason is None else clip_bytes(reason, limit)


def stored_reason(reason: str | None, limit: int) -> str | None:
    """The reason the stored copy of a request holds: ``reason`` redacted (ADR 0019), then
    clipped as ``clip_reason`` clips, so a cut never leaves part of a secret no rule knows."""
    return None if reason is None else clip_bytes(redact_text(reason), limit)


def card_input(
    tool: str, tool_input: Mapping[str, JsonValue], limit: int = CARD_INPUT_BYTES
) -> dict[str, JsonValue] | None:
    """The input a guard card shows: ``tool_input`` whole when its JSON fits in ``limit``
    bytes, else cut to fit (see the module) with ``"truncated": true`` added; None for an
    input that is not an object."""
    if not isinstance(tool_input, Mapping):
        return None
    card: dict[str, JsonValue] = dict(tool_input)
    if text_bytes(card) <= limit:
        return card
    shape, strings = _shape(tool, card, limit)
    leaves = {path: text for path, text, _ in strings}
    sizes = {path: size for path, _, size in strings}
    room = max(limit - text_bytes(_replaced(shape, dict.fromkeys(leaves, ""))), 0)
    fields = _CARD_FIELDS.get(tool)
    main = {path for path in leaves if fields is None or path[0] in fields}
    other = [path for path in leaves if path not in main]
    caps = _fair_caps(other, sizes, room // _OTHER_SHARE if main else room)
    used = sum(min(sizes[path], caps[path]) for path in other)
    caps |= _fair_caps(list(main), sizes, max(room - used, 0))
    clipped = {path: _clip_json(text, caps[path]) for path, text in leaves.items()}
    return _replaced(shape, clipped)


def stored_card_input(
    tool: str, tool_input: Mapping[str, JsonValue], limit: int = CARD_INPUT_BYTES
) -> dict[str, JsonValue] | None:
    """The input the stored copy of a guard card holds: ``tool_input`` redacted (ADR 0019),
    then cut as ``card_input`` cuts, so a cut never leaves part of a secret no rule knows."""
    if not isinstance(tool_input, Mapping):
        return None
    redacted = redact_value(dict(tool_input))
    return card_input(tool, redacted, limit) if isinstance(redacted, dict) else None


def _shape(
    tool: str, card: dict[str, JsonValue], limit: int
) -> tuple[dict[str, JsonValue], list[tuple[_Path, str, int]]]:
    """``card``'s fields, main ones first, as far as they fit ``limit`` with their strings at
    their floor; the strings kept, with their JSON sizes."""
    shape: dict[str, JsonValue] = {TRUNCATED: True}
    walk = _Shape(left=limit - text_bytes(shape))
    fields = _CARD_FIELDS.get(tool, ())
    first = ((key, card[key]) for key in fields if key in card)
    rest = ((key, item) for key, item in card.items() if key not in fields and key != TRUNCATED)
    walk.entries(shape, itertools.chain(first, rest), ())
    return shape, walk.strings


def _fair_caps(paths: list[_Path], sizes: Mapping[_Path, int], room: int) -> dict[_Path, int]:
    """Each path's byte cap so the caps' sum fits ``room``: small strings keep their size, the
    rest share what is left equally (water-filling)."""
    caps: dict[_Path, int] = {}
    ordered = sorted(paths, key=lambda path: sizes[path])
    for index, path in enumerate(ordered):
        share = room // (len(ordered) - index)
        if sizes[path] > share:
            caps |= dict.fromkeys(ordered[index:], share)
            break
        caps[path] = sizes[path]
        room -= sizes[path]
    return caps


def _clip_json(text: str, cap: int) -> str:
    """``text`` cut until its JSON-escaped size (without the quotes) is at most ``cap`` bytes."""
    clipped = clip_bytes(text, cap)
    while (excess := _json_bytes(clipped) - cap) > 0:
        clipped = clip_bytes(clipped, max(len(clipped.encode()) - excess, 0))
    return clipped


def _json_bytes(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False).encode()) - 2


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
