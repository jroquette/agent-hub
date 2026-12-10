import json
from collections.abc import Callable, Mapping

import pytest

from agent_hub.core.agent_sessions.agent_session import CreateAgentSession, SendMessage
from agent_hub.core.agent_sessions.driver import PastSession, StartSpec
from agent_hub.core.agent_sessions.hub_allow_rules import (
    MAX_RULE_BYTES,
    MAX_RULES,
    MAX_SETTINGS_BYTES,
    AllowRules,
    hub_allow_rules,
)
from agent_hub.core.hubs.hub_registry import UnreadHubFile
from agent_hub.core.testing.agent_session_rig import HUB_PATH, START, Rig
from agent_hub.core.testing.read_model_builders import WORKDIR_ID

type MakeRig = Callable[..., Rig]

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


# The control (P9, P10, Q2): the demo project's hub is the cwd; the rules reach the start spec
# and the ``init`` record of an unrestricted session with every tool, a fresh one or reopened.
TEMP = "/var/run/hub-web-temp"
PAST = PastSession(
    session_id="11111111-2222-4333-8444-555555555555",
    title="Fix the flaky test",
    last_activity=START,
    cwd=HUB_PATH,
)


def _start_specs(rig: Rig) -> list[StartSpec]:
    starts = [call.args[0] for call in rig.driver.calls if call.method == "start"]
    assert all(isinstance(spec, StartSpec) for spec in starts)
    return starts  # type: ignore[return-value]


async def _init_bodies(rig: Rig, agent_session_id: str, count: int) -> list[dict[str, object]]:
    def inits() -> list[dict[str, object]]:
        return [record.body for record in rig.records(agent_session_id) if record.kind == "init"]

    await rig.until(lambda: len(inits()) == count)
    return inits()


@pytest.mark.anyio
async def test_init_record_lists_passed_rules_and_dirs_when_session_starts(
    make_rig: MakeRig,
) -> None:
    read = FakeRead({SETTINGS: _settings("Bash(git status)"), PROJECT: _settings("Read(*)")})
    rig = make_rig(past_sessions=(PAST,), temp_dir=TEMP, hub_settings=read)
    read_only_rig = make_rig(temp_dir=TEMP, hub_settings=read)
    request = CreateAgentSession(
        project="demo", workdir_id=WORKDIR_ID, prompt="Go.", resume_session_id=PAST.session_id
    )

    created = await rig.control.create(request)
    await rig.until_status(created.id, "idle")
    await rig.control.close(created.id)
    await rig.control.send(created.id, SendMessage(text="Go on."))
    read_only = await read_only_rig.control.create(
        request.model_copy(update={"resume_session_id": None}), tool_access="read_only"
    )

    workspace = {"add_dirs": [TEMP], "allow_rules": ["Bash(git status)", "Read(*)"], "problems": []}
    assert [body["workspace"] for body in await _init_bodies(rig, created.id, 2)] == [workspace] * 2
    assert [spec.allowed_rules for spec in _start_specs(rig)] == [
        ("Bash(git status)", "Read(*)")
    ] * 2
    assert [body["workspace"] for body in await _init_bodies(read_only_rig, read_only.id, 1)] == [
        {"add_dirs": [], "allow_rules": [], "problems": []}
    ]
    assert [spec.allowed_rules for spec in _start_specs(read_only_rig)] == [()]
    assert {(hub, path) for hub, path, _ in read.calls} == {
        (HUB_PATH, SETTINGS),
        (HUB_PATH, PROJECT),
    }


@pytest.mark.anyio
async def test_init_record_names_problem_when_settings_unreadable(make_rig: MakeRig) -> None:
    unreadable = UnreadHubFile(message="Not a regular file", is_missing=False, kind="not_regular")
    read = FakeRead({SETTINGS: unreadable, PROJECT: _settings("Read(*)")})
    rig = make_rig(hub_settings=read)

    created = await rig.create("Go.")

    assert [body["workspace"] for body in await _init_bodies(rig, created.id, 1)] == [
        {
            "add_dirs": [],
            "allow_rules": ["Read(*)"],
            "problems": [f"{SETTINGS}: Not a regular file"],
        }
    ]
    assert [spec.allowed_rules for spec in _start_specs(rig)] == [("Read(*)",)]
