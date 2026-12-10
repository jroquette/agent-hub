import json
from collections.abc import Mapping

import pytest

from agent_hub.core.agent_sessions.hub_allow_rules import (
    MAX_RULE_BYTES,
    MAX_RULES,
    MAX_SETTINGS_BYTES,
    AllowRules,
    hub_allow_rules,
)
from agent_hub.core.hubs.hub_registry import UnreadHubFile

HUB = "/work/demo-hub"
SETTINGS = ".claude/settings.json"
PROJECT = ".claude/settings.project.json"
MISSING = UnreadHubFile(message="No such file", is_missing=True, kind="missing")


class FakeRead:
    """A bounded reader over a fixed set of hub-relative files; records every call."""

    def __init__(self, files: Mapping[str, bytes | UnreadHubFile]) -> None:
        self.files = dict(files)
        self.calls: list[tuple[str, str, int]] = []

    def __call__(self, hub_path: str, path: str, *, max_bytes: int) -> bytes | UnreadHubFile:
        self.calls.append((hub_path, path, max_bytes))
        return self.files.get(path, MISSING)


def _settings(*rules: object) -> bytes:
    return json.dumps({"permissions": {"allow": list(rules), "deny": ["Bash(ssh *)"]}}).encode()


def test_reads_only_from_hub_settings_files_when_rules_loaded() -> None:
    read = FakeRead(
        {
            SETTINGS: _settings("Bash(git status)", "Read(*)"),
            PROJECT: _settings("Read(*)", "Bash(make lint)"),
        }
    )

    allowed = hub_allow_rules(HUB, read)

    assert allowed == AllowRules(
        rules=("Bash(git status)", "Read(*)", "Bash(make lint)"), problems=()
    )
    assert read.calls == [
        (HUB, SETTINGS, MAX_SETTINGS_BYTES),
        (HUB, PROJECT, MAX_SETTINGS_BYTES),
    ]
    assert MAX_SETTINGS_BYTES == 1024 * 1024


INVALID: dict[str, tuple[bytes | UnreadHubFile, str]] = {
    "over_1_mib": (
        UnreadHubFile(message="Over 1048576 bytes", is_missing=False, kind="too_large"),
        f"{SETTINGS}: Over 1048576 bytes",
    ),
    "not_json": (b"{not json", f"{SETTINGS}: not JSON"),
    "not_an_object": (b"[]", f"{SETTINGS}: not a JSON object"),
    "permissions_not_an_object": (
        json.dumps({"permissions": []}).encode(),
        f"{SETTINGS}: permissions is not an object",
    ),
    "allow_not_a_list": (
        json.dumps({"permissions": {"allow": "Read(*)"}}).encode(),
        f"{SETTINGS}: permissions.allow is not a list",
    ),
    "non_string_rule": (_settings("Read(*)", 7), f"{SETTINGS}: a rule is not a string"),
    "501_rules": (
        _settings(*(f"Bash(echo {n})" for n in range(MAX_RULES + 1))),
        f"{SETTINGS}: more than 500 rules",
    ),
    "2_kib_rule": (_settings("Read(*)", "x" * 2048), f"{SETTINGS}: a rule is over 1024 bytes"),
    "link_out_of_claude": (
        UnreadHubFile(message="Not a regular file", is_missing=False, kind="not_regular"),
        f"{SETTINGS}: Not a regular file",
    ),
}


@pytest.mark.parametrize(("content", "problem"), INVALID.values(), ids=INVALID.keys())
def test_names_problem_when_settings_file_invalid(
    content: bytes | UnreadHubFile, problem: str
) -> None:
    read = FakeRead({SETTINGS: content, PROJECT: _settings("Bash(make lint)")})

    allowed = hub_allow_rules(HUB, read)

    assert allowed == AllowRules(rules=("Bash(make lint)",), problems=(problem,))


def test_bounds_match_adr_when_rules_loaded() -> None:
    assert (MAX_SETTINGS_BYTES, MAX_RULES, MAX_RULE_BYTES) == (1024 * 1024, 500, 1024)
    at_bounds = _settings(*(f"Bash(echo {n})" for n in range(MAX_RULES - 1)), "y" * MAX_RULE_BYTES)

    allowed = hub_allow_rules(HUB, FakeRead({SETTINGS: at_bounds}))

    assert len(allowed.rules) == MAX_RULES
    assert allowed.problems == ()


def test_missing_file_is_not_a_problem_when_rules_loaded() -> None:
    no_allow = json.dumps({"hooks": {}}).encode()

    assert hub_allow_rules(HUB, FakeRead({PROJECT: _settings("Read(*)")})) == AllowRules(
        rules=("Read(*)",), problems=()
    )
    assert hub_allow_rules(HUB, FakeRead({SETTINGS: no_allow})) == AllowRules(rules=(), problems=())
