from agent_hub.core.agent_sessions.agent_session import Workdir
from agent_hub.core.agent_sessions.workdirs import (
    ResolvedWorkdir,
    WorkdirKind,
    WorkdirListing,
    workdir_id,
)
from agent_hub.core.agent_sessions.workspace import session_add_dirs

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
