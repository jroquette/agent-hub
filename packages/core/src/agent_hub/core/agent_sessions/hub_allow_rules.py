"""The hub's own ``permissions.allow`` rules, passed to the sessions ``hub web`` drives (ADR 0070).

Read from exactly two files of the hub, ``.claude/settings.json`` then
``.claude/settings.project.json``, through the hub file reader's bounded read (no link followed,
at most ``MAX_SETTINGS_BYTES``): never from a repo, a worktree or ``~/.claude``. A file over the
bounds (500 rules, 1 KiB a rule) or of the wrong shape passes no rule and is named in
``problems``; a missing file, or one with no ``allow``, passes none and is no problem.
"""

from dataclasses import dataclass
from typing import Final, Protocol

from agent_hub.core.hubs.hub_registry import UnreadHubFile
from agent_hub.core.json_form import InvalidJsonError, load_json_bytes
from agent_hub.core.skills.skill_sources import PROJECT_SETTINGS_PATH, SETTINGS_PATH

MAX_SETTINGS_BYTES: Final = 1024 * 1024
MAX_RULES: Final = 500
MAX_RULE_BYTES: Final = 1024

_FILES: Final = (SETTINGS_PATH, PROJECT_SETTINGS_PATH)


class BoundedRead(Protocol):
    """``HubFileReader.read_skill_file``: a hub-relative regular file of at most ``max_bytes``."""

    def __call__(self, hub_path: str, path: str, *, max_bytes: int) -> bytes | UnreadHubFile: ...


@dataclass(frozen=True, slots=True)
class AllowRules:
    """The rules to pass, in file order with no duplicates, and one line per file that failed."""

    rules: tuple[str, ...]
    problems: tuple[str, ...]


class _RefusedError(Exception):
    """A settings file that passes no rule; the message says why."""


def hub_allow_rules(hub_path: str, read: BoundedRead) -> AllowRules:
    """Both files' ``permissions.allow`` rules, and the problems of the files that failed."""
    rules: list[str] = []
    problems: list[str] = []
    for path in _FILES:
        try:
            rules.extend(_file_rules(read(hub_path, path, max_bytes=MAX_SETTINGS_BYTES)))
        except _RefusedError as refused:
            problems.append(f"{path}: {refused}")
    return AllowRules(rules=tuple(dict.fromkeys(rules)), problems=tuple(problems))


def _file_rules(content: bytes | UnreadHubFile) -> list[str]:
    allow = _allow_list(content)
    if len(allow) > MAX_RULES:
        raise _RefusedError(f"more than {MAX_RULES} rules")
    checked: list[str] = []
    for rule in allow:
        if not isinstance(rule, str):
            raise _RefusedError("a rule is not a string")
        if len(rule.encode()) > MAX_RULE_BYTES:
            raise _RefusedError(f"a rule is over {MAX_RULE_BYTES} bytes")
        checked.append(rule)
    return checked


def _allow_list(content: bytes | UnreadHubFile) -> list[object]:
    if isinstance(content, UnreadHubFile):
        if content.is_missing:
            return []
        raise _RefusedError(content.message)
    try:
        document = load_json_bytes(content)
    except InvalidJsonError as error:
        raise _RefusedError("not JSON") from error
    if not isinstance(document, dict):
        raise _RefusedError("not a JSON object")
    permissions = document.get("permissions", {})
    if not isinstance(permissions, dict):
        raise _RefusedError("permissions is not an object")
    allow = permissions.get("allow", [])
    if not isinstance(allow, list):
        raise _RefusedError("permissions.allow is not a list")
    return list(allow)
