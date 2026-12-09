from collections.abc import Callable

import pytest

from agent_hub.core.agent_sessions.agent_session import (
    CreateAgentSession,
    SendMessage,
    Workdir,
)
from agent_hub.core.agent_sessions.control import SessionRestriction
from agent_hub.core.agent_sessions.driver import PastSession, StartSpec
from agent_hub.core.agent_sessions.workdirs import (
    ResolvedWorkdir,
    WorkdirKind,
    WorkdirListing,
    workdir_id,
)
from agent_hub.core.agent_sessions.workspace import session_add_dirs
from agent_hub.core.scenarios.investigation import ToolPolicy
from agent_hub.core.testing.agent_session_rig import HUB_PATH, START, Rig
from agent_hub.core.testing.read_model_builders import WORKDIR_ID, a_workdir
from agent_hub.core.testing.session_driver_fakes import InMemorySessionDriver

type MakeRig = Callable[..., Rig]

HUB = "/work/demo-hub"
REPO = "/work/agent-hub"
DOCS = "/work/docs"
WORKTREE = "/work/agent-hub/.claude/worktrees/agh-7"
TEMP = "/var/run/hub-web-temp"


def _entry(kind: WorkdirKind, path: str) -> ResolvedWorkdir:
    workdir = Workdir(workdir_id=workdir_id(kind, path), kind=kind, label=path)
    return ResolvedWorkdir(workdir=workdir, path=path)


LISTING = WorkdirListing(
    entries=(
        _entry("hub", HUB),
        _entry("repo", REPO),
        _entry("worktree", WORKTREE),
        _entry("repo", DOCS),
    )
)


def test_add_dirs_holds_hub_repos_and_temp_dir_when_session_starts() -> None:
    assert session_add_dirs(LISTING, "/elsewhere", temp_dir=TEMP) == (HUB, REPO, DOCS, TEMP)


def test_add_dirs_leaves_temp_dir_out_when_none_given() -> None:
    assert session_add_dirs(LISTING, "/elsewhere", temp_dir=None) == (HUB, REPO, DOCS)


def test_add_dirs_drops_folder_holding_cwd_when_cwd_inside_it() -> None:
    assert session_add_dirs(LISTING, WORKTREE, temp_dir=TEMP) == (HUB, DOCS, TEMP)
    assert session_add_dirs(LISTING, HUB, temp_dir=TEMP) == (REPO, DOCS, TEMP)
    assert session_add_dirs(LISTING, f"{TEMP}/run", temp_dir=TEMP) == (HUB, REPO, DOCS)


def test_add_dirs_keeps_sibling_with_same_prefix_when_cwd_beside_it() -> None:
    assert session_add_dirs(LISTING, "/work/agent-hub-2", temp_dir=None) == (HUB, REPO, DOCS)


def test_add_dirs_keeps_given_dirs_when_given_first() -> None:
    given = ("/work/other", REPO, "/work/other")

    added = session_add_dirs(LISTING, HUB, temp_dir=TEMP, given=given)

    assert added == ("/work/other", REPO, DOCS, TEMP)


def test_add_dirs_holds_no_duplicate_when_temp_dir_is_listed() -> None:
    assert session_add_dirs(LISTING, "/elsewhere", temp_dir=DOCS) == (HUB, REPO, DOCS)


# The control (ADR 0070, Q2): the demo project's hub is the cwd, beside one repo.
DEMO_REPO = "/hubs/demo-api"
PAST = PastSession(
    session_id="11111111-2222-4333-8444-555555555555",
    title="Fix the flaky test",
    last_activity=START,
    cwd=HUB_PATH,
)
RESTRICTION = SessionRestriction(
    tool_policy=ToolPolicy(
        workdir=HUB_PATH,
        read_roots=(HUB_PATH,),
        actions=f"{HUB_PATH}/actions",
        env_files=(),
        run_id="run-1",
    ),
    system_prompt="Investigate the run.",
)


def _demo_workspace(project: str) -> WorkdirListing:
    assert project == "demo"
    return WorkdirListing(
        entries=(
            ResolvedWorkdir(workdir=a_workdir(), path=HUB_PATH),
            _entry("repo", DEMO_REPO),
        )
    )


def _workspace_rig(make_rig: MakeRig) -> Rig:
    return make_rig(workdirs=_demo_workspace, past_sessions=(PAST,), temp_dir=TEMP)


def _start_specs(driver: InMemorySessionDriver) -> list[StartSpec]:
    starts = [call.args[0] for call in driver.calls if call.method == "start"]
    assert all(isinstance(spec, StartSpec) for spec in starts)
    return starts  # type: ignore[return-value]


def _request() -> CreateAgentSession:
    return CreateAgentSession(
        project="demo", workdir_id=WORKDIR_ID, prompt="Go.", resume_session_id=PAST.session_id
    )


async def _reopen(rig: Rig, agent_session_id: str) -> None:
    await rig.until_status(agent_session_id, "idle")
    await rig.control.close(agent_session_id)
    await rig.control.send(agent_session_id, SendMessage(text="Go on."))
    await rig.until_status(agent_session_id, "idle")


@pytest.mark.anyio
async def test_passes_workspace_add_dirs_when_session_unrestricted(make_rig: MakeRig) -> None:
    rig = _workspace_rig(make_rig)

    await rig.control.create(_request())

    assert [spec.add_dirs for spec in _start_specs(rig.driver)] == [(DEMO_REPO, TEMP)]


@pytest.mark.anyio
async def test_passes_workspace_add_dirs_when_session_reopens(make_rig: MakeRig) -> None:
    rig = _workspace_rig(make_rig)
    created = await rig.control.create(_request())

    await _reopen(rig, created.id)

    assert [spec.add_dirs for spec in _start_specs(rig.driver)] == [(DEMO_REPO, TEMP)] * 2


@pytest.mark.anyio
async def test_keeps_add_dirs_when_session_restricted_or_read_only(make_rig: MakeRig) -> None:
    restricted_rig, read_only_rig = _workspace_rig(make_rig), _workspace_rig(make_rig)

    restricted = await restricted_rig.control.create(_request(), restriction=RESTRICTION)
    read_only = await read_only_rig.control.create(
        _request(), tool_access="read_only", add_dirs=("/hubs/other",)
    )
    await _reopen(restricted_rig, restricted.id)
    await _reopen(read_only_rig, read_only.id)

    assert [spec.add_dirs for spec in _start_specs(restricted_rig.driver)] == [(), ()]
    assert [spec.add_dirs for spec in _start_specs(read_only_rig.driver)] == [
        ("/hubs/other",),
        (),
    ]
