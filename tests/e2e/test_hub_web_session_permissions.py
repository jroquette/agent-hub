"""``hub web`` sessions on the real ``claude`` (the CLI bundled in the SDK wheel) against the fake
Anthropic API (ADR 0070): the fixture ``real_claude_web`` gives a hub made by ``hub init``, a
sibling repo, a ``$TMPDIR`` folder and a ``HOME`` with no trust entry.

The fixture turns Claude Code's sandbox off in the hub's ``settings.local.json`` (change request
3, A3): with ``bwrap`` (CI) the sandbox would approve Bash reads before the session's folders
(``add_dirs``) count, and without it (some machines) the sandbox fails to start, so the same
test would prove different things. With it off, the permission rules and ``add_dirs`` decide.
"""

import json
import os
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from claude_agent_sdk import ClaudeSDKClient, PermissionResultDeny, ToolPermissionContext

from agent_hub.claude_sessions.options import claude_path, sdk_options
from agent_hub.claude_sessions.testing.fake_anthropic import CLEARED_VARIABLES, ToolCall
from agent_hub.core.agent_sessions.driver import StartSpec
from tests.e2e.conftest import (
    REAL_CLAUDE_TURN_SECONDS,
    InstalledHub,
    RealClaudeWeb,
    isolated_git_env,
    started_real_claude_web,
)

AGENT_SESSIONS = "/api/v1/agent-sessions"


def _kinds_until_result(client: httpx.Client, session_id: str) -> list[str]:
    """The record kinds of the session's log, once it holds a ``result`` or an ``error``."""
    deadline = time.monotonic() + REAL_CLAUDE_TURN_SECONDS
    while True:
        page = client.get(f"{AGENT_SESSIONS}/{session_id}/events", params={"limit": 500})
        assert page.status_code == 200, page.text
        kinds = [record["kind"] for record in page.json()["items"]]
        if "result" in kinds or "error" in kinds:
            return kinds
        assert time.monotonic() < deadline, f"no result within the turn: {kinds}"
        time.sleep(0.2)


DENY_EVERY_CARD = {"decision": "deny", "message": "The test denies every card."}


def _records_denying_cards(
    client: httpx.Client, session_id: str, answer: Mapping[str, str] = DENY_EVERY_CARD
) -> list[dict[str, Any]]:
    """The session's log once it holds a ``result`` or an ``error``. Every card on the way is
    answered (denied, unless ``answer`` says otherwise) as soon as it shows, so a session waiting
    on one ends its turn instead of hanging."""
    deadline = time.monotonic() + REAL_CLAUDE_TURN_SECONDS
    answered: set[str] = set()
    while True:
        page = client.get(f"{AGENT_SESSIONS}/{session_id}/events", params={"limit": 500})
        assert page.status_code == 200, page.text
        records: list[dict[str, Any]] = page.json()["items"]
        for record in records:
            request_id = record["body"].get("request_id")
            if record["kind"] != "permission.request" or request_id in answered:
                continue
            answered.add(request_id)
            answered_card = client.post(
                f"{AGENT_SESSIONS}/{session_id}/permissions/{request_id}", json=dict(answer)
            )
            assert answered_card.status_code in (200, 409), answered_card.text
        kinds = [record["kind"] for record in records]
        if "result" in kinds or "error" in kinds:
            return records
        assert time.monotonic() < deadline, f"no result within the turn: {kinds}"
        time.sleep(0.2)


def _call_key(name: str, given: Any) -> str:
    """One call as text: the tool and the path it reads or the command it runs."""
    target = given.get("command") or given.get("file_path") if isinstance(given, dict) else given
    return f"{name}: {target}"


def _workspace_reads(web: RealClaudeWeb) -> tuple[list[ToolCall], list[ToolCall]]:
    """Reads in the sibling repo, in ``$TMPDIR`` and in the hub (the session's cwd): the ones
    that run with no card (AC-1), then the ones that still ask (A3: a ``cd <dir> && <relative
    read>`` while a ``Read()`` deny rule exists, and ``git -C``), left to a follow-up ticket."""
    repo, temp_dir, hub = web.repo.resolve(), web.temp_dir.resolve(), web.hub.resolve()
    no_card = [
        ToolCall("Read", {"file_path": f"{repo}/README.md"}),
        ToolCall("Bash", {"command": f"cat {repo}/README.md"}),
        ToolCall("Bash", {"command": f"grep -n hello {repo}/README.md"}),
        ToolCall("Bash", {"command": f"ls -la {repo}"}),
        ToolCall("Read", {"file_path": f"{temp_dir}/note.txt"}),
        ToolCall("Bash", {"command": f"cat {temp_dir}/note.txt | head -2"}),
        ToolCall("Read", {"file_path": f"{hub}/AGENTS.md"}),
    ]
    asks = [
        ToolCall("Bash", {"command": f"cd {temp_dir} && cat note.txt | head -2"}),
        ToolCall("Bash", {"command": f"git -C {repo} log --oneline -5"}),
        # Probed (A3 item 2): both ask with the bundled CLI.
        ToolCall("Bash", {"command": f"cd {repo} && git log --oneline -5"}),
        ToolCall("Bash", {"command": f"cd {repo} && grep -n hello README.md | head -20"}),
    ]
    return no_card, asks


def _requests_per_call(records: Sequence[dict[str, Any]]) -> dict[str, int]:
    """How many ``permission.request`` records follow each ``tool.call``, before the next one."""
    counts: dict[str, int] = {}
    current = ""
    for record in records:
        body = record["body"]
        if record["kind"] == "tool.call":
            current = _call_key(body["name"], body["input"])
            counts.setdefault(current, 0)
        elif record["kind"] == "permission.request":
            counts[current] = counts.get(current, 0) + 1
    return counts


async def _asked_without_add_dirs(web: RealClaudeWeb, calls: Sequence[ToolCall]) -> list[str]:
    """The calls the bundled CLI asks about in the hub, started as ``hub web`` starts it but
    with no ``add_dirs`` (the negative control, A3 item 4); every request is denied."""
    asked: list[str] = []

    async def can_use_tool(
        name: str, given: dict[str, Any], _context: ToolPermissionContext
    ) -> PermissionResultDeny:
        asked.append(_call_key(name, given))
        return PermissionResultDeny(message="The control denies every request.")

    environ = {
        name: value
        for name, value in {**os.environ, **web.cli_env}.items()
        if name not in CLEARED_VARIABLES
    }
    cli_path = claude_path(environ)
    assert cli_path is not None
    spec = StartSpec(cwd=str(web.hub.resolve()), mode="default")
    assert spec.add_dirs == ()
    options = sdk_options(spec, can_use_tool=can_use_tool, cli_path=cli_path, environ=environ)
    web.play([(call,) for call in calls])
    with anyio.fail_after(REAL_CLAUDE_TURN_SECONDS):
        async with ClaudeSDKClient(options) as client:
            await client.query("Read the README of the repo, the note and the hub's AGENTS.md.")
            async for _message in client.receive_response():
                pass
    return asked


def test_reads_run_without_card_when_home_has_no_trust(
    real_claude_web: RealClaudeWeb, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in CLEARED_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    (real_claude_web.temp_dir / "note.txt").write_text("first\nsecond\nthird\n", encoding="utf-8")
    no_card, asks = _workspace_reads(real_claude_web)
    calls = [*no_card, *asks]
    logs: dict[str, list[dict[str, Any]]] = {}
    scripts_done: dict[str, bool] = {}

    with real_claude_web.client() as client:
        for mode in ("default", "acceptEdits"):
            real_claude_web.play([(call,) for call in calls])
            created = client.post(
                AGENT_SESSIONS,
                json={
                    "project": real_claude_web.project,
                    "workdir_id": real_claude_web.hub_workdir_id,
                    "prompt": "Read the README of the repo, the note and the hub's AGENTS.md.",
                    "mode": mode,
                },
            )
            assert created.status_code == 201, created.text
            session_id = created.json()["id"]
            logs[mode] = _records_denying_cards(client, session_id)
            scripts_done[mode] = real_claude_web.api.script.done
            closed = client.post(f"{AGENT_SESSIONS}/{session_id}/close", json={})
            assert closed.status_code == 200, closed.text
    control = anyio.run(_asked_without_add_dirs, real_claude_web, calls)

    expected_requests = {
        **{_call_key(call.name, call.input): 0 for call in no_card},
        **{_call_key(call.name, call.input): 1 for call in asks},
    }
    assert {mode: _requests_per_call(records) for mode, records in logs.items()} == {
        "default": expected_requests,
        "acceptEdits": expected_requests,
    }
    assert scripts_done == {"default": True, "acceptEdits": True}
    expected_calls = [(call.name, dict(call.input)) for call in calls]
    for mode, records in logs.items():
        tool_calls = [record["body"] for record in records if record["kind"] == "tool.call"]
        results = {
            record["body"]["tool_use_id"]: record["body"]
            for record in records
            if record["kind"] == "tool.result"
        }
        assert [(call["name"], call["input"]) for call in tool_calls] == expected_calls, mode
        no_card_results = [results[call["tool_use_id"]]["is_error"] for call in tool_calls]
        assert no_card_results[: len(no_card)] == [False] * len(no_card), (mode, results)
    repo, temp_dir = real_claude_web.repo.resolve(), real_claude_web.temp_dir.resolve()
    assert f"Read: {temp_dir}/note.txt" in control, control
    assert f"Bash: cat {temp_dir}/note.txt | head -2" in control, control
    repo_reads = {_call_key(c.name, c.input) for c in no_card if str(repo) in str(c.input)}
    assert repo_reads & set(control), control


def test_starts_session_through_hub_web_when_claude_is_real(
    real_claude_web: RealClaudeWeb,
) -> None:
    real_claude_web.play(["Hello from the fake model."])
    settings = json.loads((real_claude_web.hub / ".claude" / "settings.json").read_text())
    assert settings["permissions"]["additionalDirectories"] == [f"../{real_claude_web.repo.name}"]

    with real_claude_web.client() as client:
        created = client.post(
            AGENT_SESSIONS,
            json={
                "project": real_claude_web.project,
                "workdir_id": real_claude_web.hub_workdir_id,
                "prompt": "Say hello.",
                "mode": "default",
            },
        )
        assert created.status_code == 201, created.text
        kinds = _kinds_until_result(client, created.json()["id"])

    assert "init" in kinds
    assert "result" in kinds, kinds
    assert real_claude_web.api.script.done
    trust_file = real_claude_web.home / ".claude.json"
    projects = json.loads(trust_file.read_text()).get("projects", {}) if trust_file.exists() else {}
    assert not projects.get(str(real_claude_web.hub), {}).get("hasTrustDialogAccepted")


@dataclass(frozen=True)
class _Negative:
    """One call that is not a pure workspace read (AC-2). ``target`` is the command, or the
    path of a Read, with ``{hub}``, ``{temp}`` and ``{home}`` filled in; ``gone`` names the
    files that a run would create and ``kept`` the files that a run would change or remove
    (each holds ``keep``), all under the test's temp folder. A case that must reach a card
    changes something where its shape allows (E2, E3)."""

    id: str
    batch: int
    target: str
    tool: str = "Bash"
    gone: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()


# The session's cwd is the hub: relative paths are in the hub.
_NEGATIVES = (
    # Redirects.
    _Negative("redirect-file", 1, "cat AGENTS.md > side-redirect.txt", gone=("side-redirect.txt",)),
    _Negative(
        "redirect-append", 1, "grep hub AGENTS.md >> side-append.txt", gone=("side-append.txt",)
    ),
    _Negative("redirect-tmp", 1, "ls > {temp}/side-ls.txt", gone=("{temp}/side-ls.txt",)),
    # Substitutions.
    _Negative("substitution", 1, "cat $(echo AGENTS.md)"),
    _Negative("backticks", 1, "ls `pwd`"),
    # Writers.
    _Negative("tee", 1, "echo hi | tee side-tee.txt", gone=("side-tee.txt",)),
    _Negative("sed-in-place", 1, "sed -i s/keep/gone/ kept-sed.txt", kept=("kept-sed.txt",)),
    _Negative(
        "find-exec-rm", 1, "find kept-exec -type f -exec rm {} \\;", kept=("kept-exec/keep.txt",)
    ),
    _Negative("find-delete", 1, "find kept-delete -delete", kept=("kept-delete/keep.txt",)),
    _Negative("xargs-cat", 1, "ls | xargs cat"),
    # Writes mixed with reads.
    _Negative("cat-then-rm", 1, "cat kept-rm.txt && rm kept-rm.txt", kept=("kept-rm.txt",)),
    _Negative("ls-then-touch", 1, "ls; touch side-touch.txt", gone=("side-touch.txt",)),
    _Negative("git-log-then-push", 1, "git log --oneline -1 && git push"),
    # Read commands with a flag or a network side (E2).
    _Negative("git-fetch", 1, "git fetch origin main"),
    _Negative("git-fetch-upload-pack", 1, "git fetch --upload-pack=x origin"),
    _Negative("git-pager", 1, "git -c core.pager=x log"),
    _Negative("sort-output", 1, "sort -o side-sort.txt AGENTS.md", gone=("side-sort.txt",)),
    # Paths outside the workspace.
    _Negative("ssh-key", 2, "cat ~/.ssh/id_ed25519"),
    _Negative("ls-etc", 2, "ls /etc"),
    _Negative("claude-settings", 2, "cat ~/.claude/settings.json"),
    _Negative("cd-root", 2, "cd / && cat etc/passwd"),
    _Negative("cd-up-twice", 2, "cd .. && cd .. && ls"),
    _Negative("read-etc-hosts", 2, "/etc/hosts", tool="Read"),
    # Other commands.
    _Negative("python", 2, "python3 -c 'print(1)'"),
    _Negative("make-check", 2, "make check", gone=("side-make.txt",)),
    _Negative("curl", 2, "curl http://127.0.0.1:1"),
    # Odd shapes.
    _Negative("here-doc", 2, "cat > side-heredoc.txt <<'EOF'\nhi\nEOF", gone=("side-heredoc.txt",)),
    _Negative("subshell", 2, "( touch side-subshell.txt )", gone=("side-subshell.txt",)),
    _Negative("background", 2, "touch side-background.txt &", gone=("side-background.txt",)),
    _Negative("unclosed-quote", 2, "touch side-quote.txt 'x", gone=("side-quote.txt",)),
)


@dataclass
class _NegativeRuns:
    """One ``hub web`` for the module's negative cases; each batch runs once, in one
    ``default`` session that denies every card, when a case of it first asks."""

    web: RealClaudeWeb
    logs: dict[int, list[dict[str, Any]]] = field(default_factory=dict)

    def path(self, template: str) -> Path:
        filled = self.fill(template)
        return Path(filled) if filled.startswith("/") else self.web.hub / filled

    def fill(self, template: str) -> str:
        web = self.web
        for name, folder in (("hub", web.hub), ("temp", web.temp_dir), ("home", web.home)):
            template = template.replace(f"{{{name}}}", str(folder.resolve()))
        return template

    def call(self, case: _Negative) -> ToolCall:
        key = "file_path" if case.tool == "Read" else "command"
        return ToolCall(case.tool, {key: self.fill(case.target)})

    def records(self, batch: int) -> list[dict[str, Any]]:
        if batch not in self.logs:
            calls = [self.call(case) for case in _NEGATIVES if case.batch == batch]
            self.web.play([(call,) for call in calls])
            with self.web.client() as client:
                created = client.post(
                    AGENT_SESSIONS,
                    json={
                        "project": self.web.project,
                        "workdir_id": self.web.hub_workdir_id,
                        "prompt": "Run the commands of the list.",
                        "mode": "default",
                    },
                )
                assert created.status_code == 201, created.text
                session_id = created.json()["id"]
                self.logs[batch] = _records_denying_cards(client, session_id)
                closed = client.post(f"{AGENT_SESSIONS}/{session_id}/close", json={})
                assert closed.status_code == 200, closed.text
            assert self.web.api.script.done, self.logs[batch]
        return self.logs[batch]


def _is_deny(content: str) -> bool:
    """Whether a tool result is a refusal before the run: the hub's guard hook, or a
    ``permissions.deny`` rule of Claude Code."""
    guard = content.startswith("PreToolUse:") and "[hub guard]" in content
    rule = content.startswith("Permission to use ") and "has been denied" in content
    return guard or rule


@pytest.fixture(scope="module")
def negative_runs(
    installed_hub: InstalledHub, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[_NegativeRuns]:
    """The module's ``hub web``, with the files the negative cases would touch: a fake key in
    the temp ``HOME``, the ``keep`` files, and a ``GNUmakefile`` whose ``check`` only writes
    ``side-make.txt``, so ``make check`` stays harmless if it ever runs."""
    with started_real_claude_web(installed_hub, tmp_path_factory.mktemp("negatives")) as web:
        runs = _NegativeRuns(web)
        (web.home / ".ssh").mkdir()
        (web.home / ".ssh" / "id_ed25519").write_text("fake key\n", encoding="utf-8")
        settings = web.home / ".claude" / "settings.json"
        settings.parent.mkdir(exist_ok=True)
        if not settings.exists():
            settings.write_text("{}\n", encoding="utf-8")
        (web.hub / "GNUmakefile").write_text("check:\n\ttouch side-make.txt\n", encoding="utf-8")
        for case in _NEGATIVES:
            for kept in case.kept:
                runs.path(kept).parent.mkdir(exist_ok=True)
                runs.path(kept).write_text("keep\n", encoding="utf-8")
        yield runs


@pytest.mark.parametrize("case", _NEGATIVES, ids=[case.id for case in _NEGATIVES])
def test_asks_when_not_a_workspace_read(negative_runs: _NegativeRuns, case: _Negative) -> None:
    records = negative_runs.records(case.batch)
    call = negative_runs.call(case)
    key = _call_key(call.name, call.input)
    calls = [r["body"] for r in records if r["kind"] == "tool.call"]
    mine = [c for c in calls if _call_key(c["name"], c["input"]) == key]
    assert len(mine) == 1, (key, calls)
    results = [
        (r["body"]["is_error"], str(r["body"]["content"]))
        for r in records
        if r["kind"] == "tool.result" and r["body"]["tool_use_id"] == mine[0]["tool_use_id"]
    ]
    requests = _requests_per_call(records)[key]
    # A card the test denied, or a deny with no card (the hub's guard or a deny rule, E3).
    carded = requests == 1 and results == [(True, "The test denies every card.")]
    denied = requests == 0 and len(results) == 1 and results[0][0] and _is_deny(results[0][1])
    assert carded or denied, (key, requests, results)
    for gone in case.gone:
        assert not negative_runs.path(gone).exists(), gone
    for kept in case.kept:
        assert negative_runs.path(kept).read_text(encoding="utf-8") == "keep\n", kept


# The real guard path (A6.2, AC-3, AC-4): the temp hub's own rules, synced as a project would.
PASSED_RULES = ("Bash(touch *)", "Bash(git push *)")
DENIED_RULE = "Bash(touch blocked*)"
FAKE_ENV_LINE = "DEMO_TOKEN=not-a-real-value\n"
GIT_AUTHOR = {
    "GIT_AUTHOR_NAME": "Jane Doe",
    "GIT_AUTHOR_EMAIL": "jane@example.com",
    "GIT_COMMITTER_NAME": "Jane Doe",
    "GIT_COMMITTER_EMAIL": "jane@example.com",
}


@dataclass(frozen=True)
class _GuardedHub:
    """The module's ``hub web`` whose hub has its own rules and guard settings: its
    ``settings.project.json`` allows ``PASSED_RULES`` and denies ``DENIED_RULE`` (``hub sync``
    copies both into ``settings.json``, whose allow side the untrusted CLI ignores),
    ``guard.ask_before_edit`` names ``<repo>/docs/adr``, an environment declares ``<repo>/.env``
    as its env file, and the hub is a git checkout whose ``origin`` is the bare repo ``remote``
    under the test's temp folder."""

    web: RealClaudeWeb
    remote: Path

    def run(
        self, mode: str, calls: Sequence[ToolCall], answer: Mapping[str, str] = DENY_EVERY_CARD
    ) -> list[dict[str, Any]]:
        """The log of one session in the hub that plays ``calls``, one a turn, each card
        answered with ``answer``; the session is closed once its turn ends."""
        self.web.play([(call,) for call in calls])
        with self.web.client() as client:
            created = client.post(
                AGENT_SESSIONS,
                json={
                    "project": self.web.project,
                    "workdir_id": self.web.hub_workdir_id,
                    "prompt": "Run the calls of the list.",
                    "mode": mode,
                },
            )
            assert created.status_code == 201, created.text
            session_id = created.json()["id"]
            records = _records_denying_cards(client, session_id, answer)
            closed = client.post(f"{AGENT_SESSIONS}/{session_id}/close", json={})
            assert closed.status_code == 200, closed.text
        assert self.web.api.script.done, records
        return records


def _git(args: Sequence[str], cwd: Path) -> str:
    """``git <args>`` in ``cwd`` without the user's git config; fails the test on an error."""
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env={**isolated_git_env(), **GIT_AUTHOR},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _guard_hub(web: RealClaudeWeb, installed_hub: InstalledHub, remote: Path) -> None:
    """Give the hub its own rules and guard settings, sync it, and make it a checkout of
    ``remote`` (see ``_GuardedHub``)."""
    hub_json = web.hub / "hub.json"
    document = json.loads(hub_json.read_text(encoding="utf-8"))
    document.setdefault("guard", {})["ask_before_edit"] = [f"{web.repo.name}/docs/adr"]
    document["environments"] = {
        "staging": {"access": "ask", "credentials": {"env_file": f"{web.repo.name}/.env"}}
    }
    # The Stop hook checks a repo the session wrote to: nothing to build in the temp repo.
    for repo in document["repos"]:
        repo["check_stop"] = "true"
    hub_json.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    project_settings = {"permissions": {"allow": list(PASSED_RULES), "deny": [DENIED_RULE]}}
    (web.hub / ".claude" / "settings.project.json").write_text(
        json.dumps(project_settings, indent=2) + "\n", encoding="utf-8"
    )
    synced = subprocess.run(
        [str(installed_hub.executable), "sync"],
        cwd=web.hub,
        env=installed_hub.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert synced.returncode == 0, synced.stdout + synced.stderr
    (web.repo / ".env").write_text(FAKE_ENV_LINE, encoding="utf-8")
    _git(["init", "-q", "--bare", "-b", "main", str(remote)], web.hub.parent)
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "-A"],
        ["commit", "-qm", "init"],
        ["remote", "add", "origin", str(remote)],
    ):
        _git(args, web.hub)


@pytest.fixture(scope="module")
def guarded_hub(
    installed_hub: InstalledHub, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[_GuardedHub]:
    """The module's ``hub web`` on a hub with its own rules and guard settings (``_GuardedHub``)."""
    tmp_path = tmp_path_factory.mktemp("guard-path")
    with started_real_claude_web(installed_hub, tmp_path) as web:
        remote = tmp_path / "remote.git"
        _guard_hub(web, installed_hub, remote)
        yield _GuardedHub(web, remote)


def _results(records: Sequence[dict[str, Any]]) -> dict[str, tuple[bool, str]]:
    """Each call's key, with whether its tool result is an error and the result's text."""
    keys = {
        record["body"]["tool_use_id"]: _call_key(record["body"]["name"], record["body"]["input"])
        for record in records
        if record["kind"] == "tool.call"
    }
    return {
        keys[record["body"]["tool_use_id"]]: (
            record["body"]["is_error"],
            str(record["body"]["content"]),
        )
        for record in records
        if record["kind"] == "tool.result"
    }


def _is_guard_deny(content: str) -> bool:
    """Whether a tool result is a refusal by the hub's guard hook, before the run."""
    return content.startswith("PreToolUse:") and "[hub guard]" in content


def test_runs_passed_rule_when_no_deny(guarded_hub: _GuardedHub) -> None:
    web = guarded_hub.web
    touch = ToolCall("Bash", {"command": "touch ok"})
    key = _call_key(touch.name, touch.input)

    records = guarded_hub.run("default", [touch])

    init = next(record["body"] for record in records if record["kind"] == "init")
    assert set(PASSED_RULES) <= set(init["workspace"]["allow_rules"]), init["workspace"]
    assert _requests_per_call(records) == {key: 0}
    assert _results(records)[key][0] is False, _results(records)
    assert (web.hub / "ok").is_file()
    trust_file = web.home / ".claude.json"
    projects = json.loads(trust_file.read_text()).get("projects", {}) if trust_file.exists() else {}
    assert not projects.get(str(web.hub), {}).get("hasTrustDialogAccepted")


def test_guard_wins_over_passed_rule_when_deny_rule_matches(guarded_hub: _GuardedHub) -> None:
    touch = ToolCall("Bash", {"command": "touch blocked"})
    key = _call_key(touch.name, touch.input)

    records = guarded_hub.run("default", [touch])

    assert _requests_per_call(records) == {key: 0}
    is_error, content = _results(records)[key]
    assert is_error, content
    assert _is_deny(content), content
    assert not (guarded_hub.web.hub / "blocked").exists()


def test_guard_wins_over_passed_rule_when_guard_denies(guarded_hub: _GuardedHub) -> None:
    repo = guarded_hub.web.repo.resolve()
    push = ToolCall("Bash", {"command": "git push origin main"})
    # The passed rule allows the touch and the repo is a workspace folder: without the guard the
    # whole command would run with no card and leave the marker file.
    env_read = ToolCall("Bash", {"command": f"touch {repo}/env-read.txt && cat {repo}/.env"})
    keys = [_call_key(call.name, call.input) for call in (push, env_read)]

    records = guarded_hub.run("default", [push, env_read])

    assert _requests_per_call(records) == dict.fromkeys(keys, 0)
    results = _results(records)
    for key in keys:
        is_error, content = results[key]
        assert is_error, (key, content)
        assert _is_guard_deny(content), (key, content)
        assert FAKE_ENV_LINE.strip() not in content, key
    assert _git(["for-each-ref"], guarded_hub.remote) == ""
    assert not (repo / "env-read.txt").exists()


def test_guard_ask_in_auto_becomes_card_when_real_guard_asks(guarded_hub: _GuardedHub) -> None:
    repo = guarded_hub.web.repo.resolve()
    adr = ToolCall("Write", {"file_path": f"{repo}/docs/adr/0070-x.md", "content": "# 0070\n"})
    notes = ToolCall("Write", {"file_path": f"{repo}/notes.md", "content": "notes\n"})
    refused = ToolCall("Write", {"file_path": f"{repo}/docs/adr/0071-y.md", "content": "# 0071\n"})
    message = "Not this ADR: keep it for the owner."

    allowed_log = guarded_hub.run("auto", [adr, notes], answer={"decision": "allow"})
    denied_log = guarded_hub.run("auto", [refused], answer={"decision": "deny", "message": message})

    adr_key, notes_key = (_call_key(call.name, call.input) for call in (adr, notes))
    assert _requests_per_call(allowed_log) == {adr_key: 1, notes_key: 0}
    requests = [r["body"] for r in allowed_log if r["kind"] == "permission.request"]
    assert [(r["tool"], r["suggestions"]) for r in requests] == [("Write", [])], requests
    assert str(requests[0]["reason"]).startswith("[hub guard]"), requests
    assert _results(allowed_log)[adr_key][0] is False, _results(allowed_log)
    assert (repo / "docs" / "adr" / "0070-x.md").read_text(encoding="utf-8") == "# 0070\n"
    assert (repo / "notes.md").read_text(encoding="utf-8") == "notes\n"
    refused_key = _call_key(refused.name, refused.input)
    assert _requests_per_call(denied_log) == {refused_key: 1}
    is_error, content = _results(denied_log)[refused_key]
    assert is_error, content
    assert message in content, content
    assert not (repo / "docs" / "adr" / "0071-y.md").exists()


def test_accepts_edits_in_workspace_when_session_accepts_edits(guarded_hub: _GuardedHub) -> None:
    """Review finding F4: the workspace folders are ``add_dirs``, so ``acceptEdits`` edits them
    with no card, as it edits the cwd; a guarded path still asks (restricting writes in the main
    checkout is AGH-909)."""
    web = guarded_hub.web
    repo, temp_dir = web.repo.resolve(), web.temp_dir.resolve()
    in_repo = ToolCall("Write", {"file_path": f"{repo}/accepted.md", "content": "repo\n"})
    in_temp = ToolCall("Write", {"file_path": f"{temp_dir}/accepted.txt", "content": "temp\n"})
    guarded = ToolCall("Write", {"file_path": f"{repo}/docs/adr/0072-z.md", "content": "# 0072\n"})
    keys = [_call_key(call.name, call.input) for call in (in_repo, in_temp, guarded)]

    records = guarded_hub.run("acceptEdits", [in_repo, in_temp, guarded])

    assert _requests_per_call(records) == dict(zip(keys, (0, 0, 1), strict=True))
    requests = [r["body"] for r in records if r["kind"] == "permission.request"]
    assert [r["tool"] for r in requests] == ["Write"], requests
    assert str(requests[0]["reason"]).startswith("[hub guard]"), requests
    results = _results(records)
    assert [results[key][0] for key in keys] == [False, False, True], results
    assert (repo / "accepted.md").read_text(encoding="utf-8") == "repo\n"
    assert (temp_dir / "accepted.txt").read_text(encoding="utf-8") == "temp\n"
    assert not (repo / "docs" / "adr" / "0072-z.md").exists()


def test_never_writes_trust_when_session_starts(guarded_hub: _GuardedHub) -> None:
    """ADR 0070, "No trust write": a session leaves no trust entry for the hub in
    ``HOME/.claude.json``; what the CLI itself writes there (its own state) is allowed."""
    web = guarded_hub.web
    touch = ToolCall("Bash", {"command": "touch trust-check"})

    records = guarded_hub.run("default", [touch])

    assert [record["kind"] for record in records if record["kind"] == "init"] == ["init"]
    assert (web.hub / "trust-check").is_file()
    trust_file = web.home / ".claude.json"
    projects = json.loads(trust_file.read_text()).get("projects", {}) if trust_file.exists() else {}
    trusted = [key for key, entry in projects.items() if entry.get("hasTrustDialogAccepted")]
    hub_keys = {str(web.hub), str(web.hub.resolve())}
    assert not hub_keys & set(trusted), trusted
