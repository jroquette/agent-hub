"""``AgentSessionCommands``, what the agent-session routes call, and ``AgentSessionControl``,
the use case that implements it (UC).

``AgentSessionControl`` owns the live sessions in ``hub web``'s event loop. For each one a pump
task reads the driver's events, folds them into the status machine (``session_state``) and
turns each into a log record: the raw copy goes to the session's subscribers in memory, the
redacted copy (``record_text.redacted``), admitted by the log budget (``log_caps``), to the store
(P8). Store calls run off the loop (``asyncio.to_thread``) under one lock per session, so
``seq`` order is emit order (P10). Text deltas never reach the store: they go to the delta ring
and the subscribers (S4, E8).

- Commands (``create``, ``send``, ``interrupt``, ``answer``, ``change_settings``, ``close``)
  log their audit record before they reach the driver, one at a time per session; a command
  on an ended session raises ``SessionTerminalError`` (``LogFullError`` after ``log_full``),
  except a message to a local one Claude can still resume: the session is reopened in place,
  same id and log, on its Claude conversation (``--resume``), then the message goes on.
- A session ends once (``closed``, ``idle_timeout``, ``log_full``, ``server_stopped``,
  ``failed``): requests still open are denied ``by: closed`` (``by: server`` when hub web
  stops), a ``close`` record names the reason, the store row becomes final, then the driver
  is closed. The process's own exit ends it too (``failed`` with an ``error`` record when its
  code is not 0).
- A request outlives its turn (a subagent's) and ends with exactly one ``permission.decision``:
  the owner's answer, its deadline, an interrupt, the session's end, or the CLI cancelling it
  (``PermissionClosed``, logged ``by: closed``).
- No wall clock in here (P9): ``sweep(now)`` applies permission deadlines, idle timeouts and
  retention; the clock is injected.
- The session's title becomes the one Claude Code gave it (its ``ai-title``, or the user's
  ``/rename``), read through ``session_title``; until then it stays the first prompt. It is read
  at the end of each turn, when the session ends, and by ``sweep`` every ``TITLE_POLL`` while a
  live session has none yet (Claude Code names a session during its first turn, which can be
  long or cut short). The first sweep also names the stored sessions that ended before they
  were named.
- The list's glimpse of a session (last prompt, last reply, files changed, ``digest``) is
  folded from each stored record as it is appended, kept in memory (the live view shows it at
  once) and stored with the session's next status write (a turn's result, a permission
  request, a message, the end), never one write per record. Reopening a session folds its log
  again; the first sweep folds the logs of the stored sessions that have none yet (they predate
  the glimpse), reading only the kinds it needs.
- ``shutdown`` ends every live session ``server_stopped``, interrupting a running turn before
  the driver disconnects (P12), all in parallel and bounded.
- Every session starts (and reopens) without the credentials its project's hub declares
  (``hidden_environment``, AM-13). A session created with a ``SessionRestriction`` (the
  scenario investigation's tool policy and system prompt, P-7, P-17) keeps it when a message
  reopens it: from memory, else rebuilt by ``restriction_of`` (E-13), which refuses the reopen
  when it cannot rebuild it.

Errors are the ``errors`` module's; the API maps each to a problem. Messages and records never
carry conversation text outside the log itself.
"""

import asyncio
import contextlib
import uuid
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Final, Protocol

from pydantic import JsonValue

from agent_hub.core.agent_sessions import record_text, subscription
from agent_hub.core.agent_sessions.agent_session import (
    MAX_REVIEW_TARGETS,
    TERMINAL_STATUSES,
    AgentSession,
    AgentSessionList,
    AgentSessionStatus,
    CreateAgentSession,
    EndReason,
    FinalReply,
    MessageAccepted,
    OpenPermission,
    PermissionDecision,
    ResumableList,
    ReviewTarget,
    SendMessage,
    SessionSettings,
    WorkdirList,
)
from agent_hub.core.agent_sessions.diff import OFF_LOOP_BYTES, edit_diff, write_diff
from agent_hub.core.agent_sessions.digest import DIGEST_KINDS, SessionDigest, prompt_snippet
from agent_hub.core.agent_sessions.driver import (
    DriverCapabilities,
    DriverError,
    DriverEvent,
    DriverFile,
    DriverImage,
    Exited,
    InitEvent,
    PastSession,
    PermissionClosed,
    PermissionRequest,
    SessionDriver,
    StartSpec,
    TaskEvent,
    TextBlock,
    TextDelta,
    Thinking,
    Todos,
    ToolAccess,
    ToolCall,
    ToolResult,
    TurnResult,
)
from agent_hub.core.agent_sessions.errors import (
    AgentSessionNotFoundError,
    LimitedSession,
    LiveLimitError,
    LogFullError,
    MessageTooLargeError,
    PermissionAnsweredError,
    RestrictionUnreadableError,
    SessionLiveError,
    SessionModeLockedError,
    SessionRestrictionError,
    SessionsUnavailableError,
    SessionTerminalError,
    UnknownPermissionError,
    UnknownResumeError,
)
from agent_hub.core.agent_sessions.hub_allow_rules import AllowRules, BoundedRead, hub_allow_rules
from agent_hub.core.agent_sessions.limits import SessionLimits
from agent_hub.core.agent_sessions.links import AgentSessionLink, ObservedSessionLookup
from agent_hub.core.agent_sessions.live_session import LiveSession, OpenRequest
from agent_hub.core.agent_sessions.log_caps import Full, LogBudget, Truncated
from agent_hub.core.agent_sessions.message_file import decode_message_file
from agent_hub.core.agent_sessions.permission_input import (
    card_input,
    clip_reason,
    is_guard_ask,
    stored_card_input,
    stored_reason,
)
from agent_hub.core.agent_sessions.permission_policy import (
    closed_answer,
    deadline,
    expired,
    offered_suggestions,
    timeout_answer,
    validate,
)
from agent_hub.core.agent_sessions.records import (
    Attachment,
    Before,
    CloseBody,
    LogRecord,
    LogRecordPage,
    LogTruncatedBody,
    PermissionDecisionBody,
    PermissionRequestBody,
    RecordBy,
    RecordKind,
    SettingsBody,
    StatusFrame,
    StreamItem,
    StreamPosition,
    UserMessageBody,
)
from agent_hub.core.agent_sessions.reopen import (
    REOPEN_FAILED,
    REOPEN_KINDS,
    ReopenCandidate,
    before_of,
    last_reopen_marker,
    open_requests,
    reopen_candidate,
    reopen_kind,
    went_down_message,
)
from agent_hub.core.agent_sessions.repo_changes import (
    MAX_REPOS,
    RepoChanges,
    RepoChangesError,
    RepoChangesReader,
    RepoCommitDiff,
    RepoFileText,
    RepoPullRequest,
    SessionRepoChanges,
    relative_to_root,
    repo_roots,
)
from agent_hub.core.agent_sessions.screenshot import decode_screenshot
from agent_hub.core.agent_sessions.session_state import (
    Answer,
    ChangeSettings,
    Close,
    End,
    Interrupt,
    Send,
    SessionCommand,
    SessionState,
    apply,
    refuse,
    start_state,
)
from agent_hub.core.agent_sessions.store import AgentSessionFields, AgentSessionStore
from agent_hub.core.agent_sessions.workdirs import ResolvedWorkdir, WorkdirListing
from agent_hub.core.agent_sessions.workspace import session_add_dirs
from agent_hub.core.readmodels.read_ports import EntityNotFoundError
from agent_hub.core.scenarios.credentials import NO_CREDENTIALS, CredentialNames
from agent_hub.core.scenarios.investigation import ToolPolicy
from agent_hub.core.sessions.session import TokenUsage

# The workdirs of a project, listed now (``api/workdir_listing.py`` over the hub registry); it
# raises for an unknown project. Called off the loop.
type WorkdirSource = Callable[[str], WorkdirListing]

# The bounds of ending a session: the interrupt before the disconnect, the close itself, and
# how long a close waits for the driver's last events (``exited``) to be logged.
INTERRUPT_SECONDS: Final = 0.5
CLOSE_SECONDS: Final = 1.0
DRAIN_SECONDS: Final = 1.0
# The message of the ``by: server`` denial of a request still open when hub web stops cleanly.
SERVER_STOPPED_MESSAGE: Final = "hub web went down"
# The causes in the ``error`` record of a session that should reopen but cannot (D17).
UNREADABLE_LOG_MESSAGE: Final = REOPEN_FAILED + "its log could not be read"
UNCLOSED_REQUESTS_MESSAGE: Final = REOPEN_FAILED + "its open requests could not be closed"
_NOT_LOCAL_ENDED: Final = "the session is not a local ended one"
_CONVERSATION_MISSING: Final = "Claude no longer has its conversation"
_START_FAILED: Final = "its start failed"
# Reading the sessions to reopen: the rows a crash left unfinished, at most how many rows of
# each kind, and how many of a stopped log's last records tell whether it stays ended.
_UNFINISHED: Final = frozenset(AgentSessionStatus) - TERMINAL_STATUSES
_REOPEN_ROWS: Final = 1000
_REOPEN_TAIL: Final = 20
# Records the server writes while a session ends, and the driver's last ones: they use the
# log's headroom (E12).
_RESERVED_KINDS: Final = frozenset({"result", "exited"})
# How long a branch's pull request, as GitHub named it, is reused before asking again.
PR_CHECK_SECONDS: Final = 60


# The tool calls ``repo_changes`` reads for the worktrees a session names, a page at a time.
CALL_KINDS: Final[frozenset[RecordKind]] = frozenset({"tool.call"})
# The records ``final_reply`` reads: the messages, to find the last one, the replies and any
# interrupt after it.
REPLY_KINDS: Final[frozenset[RecordKind]] = frozenset({"user.message", "text", "interrupt"})
REPLY_PAGE: Final = 500
MAX_CALLS_READ: Final = 5000
CALLS_PAGE: Final = 500


def _strings(value: object) -> str:
    """Every string inside a call's input, one per line (a command, a prompt, a path)."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(_strings(item) for item in value.values())
    if isinstance(value, list):
        return "\n".join(_strings(item) for item in value)
    return ""


# How many records a reopened session's log is read in at a time, to count its budget.
_BUDGET_PAGE: Final = 1000
_STOPPING: Final = "hub web is stopping"
# How often a live session Claude Code has not named yet is checked for its title.
TITLE_POLL: Final = timedelta(seconds=5)


def _uuid7() -> str:
    return str(uuid.uuid7())


def _uuid4() -> str:
    return str(uuid.uuid4())


def _sum_usage(total: TokenUsage | None, more: TokenUsage | None) -> TokenUsage | None:
    if more is None:
        return total
    if total is None:
        return more
    return TokenUsage(
        input=total.input + more.input,
        output=total.output + more.output,
        cache_read=total.cache_read + more.cache_read,
        cache_write=total.cache_write + more.cache_write,
    )


_NO_RULES: Final = AllowRules(rules=(), problems=())


def _event_body(event: DriverEvent) -> dict[str, JsonValue]:
    body: dict[str, JsonValue] = event.model_dump(mode="json", exclude={"kind"})
    # A tool result without the engine's diff keeps the record's body as it always was.
    if isinstance(event, ToolResult) and event.diff is None:
        del body["diff"]
    return body


def _user_message_body(
    text: str, images: tuple[DriverImage, ...], files: tuple[DriverFile, ...] = ()
) -> UserMessageBody:
    """A user message's record: its text and a marker per file and image, never their bytes."""
    attachments = tuple(
        Attachment(kind="file", media_type=file.media_type, bytes=len(file.data), name=file.name)
        for file in files
    ) + tuple(
        Attachment(kind="screenshot", media_type=image.media_type, bytes=len(image.data))
        for image in images
    )
    return UserMessageBody(text=text, attachments=attachments or None)


def _tool_call_body(call: ToolCall) -> dict[str, JsonValue]:
    """The record of a tool call; an ``Edit`` or ``Write`` also carries its unified diff."""
    body = _event_body(call)
    path = call.input.get("file_path")
    if not isinstance(path, str):
        return body
    old, new, content = (call.input.get(key) for key in ("old_string", "new_string", "content"))
    if call.name == "Edit" and isinstance(old, str) and isinstance(new, str):
        body["diff"] = edit_diff(path, old, new)
    elif call.name == "Write" and isinstance(content, str):
        body["diff"] = write_diff(path, content)
    return body


def _diff_input_bytes(call: ToolCall) -> int:
    """The UTF-8 bytes a file tool's diff compares (0 for other tools)."""
    if call.name not in {"Edit", "Write"}:
        return 0
    texts = (call.input.get(key) for key in ("old_string", "new_string", "content"))
    return sum(len(text.encode()) for text in texts if isinstance(text, str))


async def _tool_call_record(call: ToolCall) -> dict[str, JsonValue]:
    """``_tool_call_body``, off the event loop when its diff compares a large input."""
    if _diff_input_bytes(call) > OFF_LOOP_BYTES:
        return await asyncio.to_thread(_tool_call_body, call)
    return _tool_call_body(call)


async def _bounded(step: Awaitable[None], seconds: float) -> None:
    """Run a driver step while a session ends; a failure or a hang never keeps it open."""
    try:
        async with asyncio.timeout(seconds):
            await step
    except Exception:  # noqa: BLE001 -- ending must go on whatever the driver does
        return


@dataclass(frozen=True, kw_only=True, slots=True)
class SessionRestriction:
    """What holds a session the server starts for itself (the scenario investigation): its
    tool policy and the system prompt appended to Claude Code's own."""

    tool_policy: ToolPolicy
    system_prompt: str


class AgentSessionCommands(Protocol):
    """Every agent-session use case the routes reach (S3, P5)."""

    async def workdirs(self, project: str) -> WorkdirList:
        """The folders a session of ``project`` may start in (D6)."""
        ...

    async def capabilities(self) -> DriverCapabilities:
        """Whether sessions can start here, and the cloud commands (S8)."""
        ...

    async def resumable(self, project: str, workdir_id: str) -> ResumableList:
        """Past Claude sessions of one workdir (D7)."""
        ...

    async def list_sessions(
        self,
        *,
        project: str | None,
        status: AgentSessionStatus | None,
        wrote: str | None = None,
    ) -> AgentSessionList:
        """Local agent sessions, newest first."""
        ...

    async def create(
        self, request: CreateAgentSession, *, restriction: SessionRestriction | None = None
    ) -> AgentSession:
        """Start a session (and send its first prompt): ``running`` with a prompt, else
        ``idle`` (E13); ``restriction`` holds one the server starts for itself."""
        ...

    async def snapshot(self, agent_session_id: str) -> AgentSession:
        """One session, with its open permission request while live (E10)."""
        ...

    async def repo_changes(self, agent_session_id: str) -> SessionRepoChanges:
        """What the session's repositories change against their base branch."""
        ...

    async def repo_commit_diff(
        self, agent_session_id: str, *, path: str, sha: str, old_path: str | None = None
    ) -> RepoCommitDiff:
        """What one commit changed in one file of the session's repositories."""
        ...

    async def repo_file_text(self, agent_session_id: str, *, path: str, sha: str) -> RepoFileText:
        """One file of the session's repositories as one commit has it."""
        ...

    async def delete(self, agent_session_id: str) -> None:
        """Remove an ended session and its log (L4); a live one raises."""
        ...

    async def events(self, agent_session_id: str, *, after: int, limit: int) -> LogRecordPage:
        """A page of the persisted log after ``after``."""
        ...

    async def subscribe(
        self, agent_session_id: str, after: StreamPosition | None
    ) -> AsyncIterator[StreamItem]:
        """The stream from ``after`` (E8): stored records, ring deltas, then live frames.

        Awaiting it checks the session (and the subscriber cap) before any byte is sent.
        """
        ...

    async def send(self, agent_session_id: str, message: SendMessage) -> MessageAccepted:
        """Log and pass on a user message."""
        ...

    async def interrupt(self, agent_session_id: str) -> AgentSession:
        """Interrupt the running turn; its result follows on the stream."""
        ...

    async def stop_task(self, agent_session_id: str, task_id: str) -> AgentSession:
        """Stop a running background task; its end follows on the stream."""
        ...

    async def answer(
        self, agent_session_id: str, request_id: str, decision: PermissionDecision
    ) -> AgentSession:
        """Answer an open permission request (once)."""
        ...

    async def change_settings(
        self, agent_session_id: str, settings: SessionSettings
    ) -> AgentSession:
        """Change the mode, model or effort."""
        ...

    async def close(self, agent_session_id: str) -> AgentSession:
        """End the session (idempotent)."""
        ...


class AgentSessionControl:
    """The agent-session use case (UC); see the module docstring.

    ``workdirs`` lists a project's workdirs (raises for an unknown project); ``clock`` is the
    app's; ``environment_extra`` is added to each child's environment (``AGENT_HUB_WEB_URL``,
    never the access token, L5); ``new_id`` mints agent-session ids (UUIDv7) and
    ``new_claude_session_id`` the Claude session id given to a new session (P13);
    ``observed_sessions`` fills ``observed_session_id`` on the listed and read sessions (D2);
    ``session_title(cwd, claude_session_id)`` is the title Claude Code gave a session, or None;
    ``hidden_environment(project)`` names the credentials the project's hub declares, which no
    session's environment keeps (AM-13; read off the loop, none when not given; its error
    refuses the start); ``restriction_of(session)`` rebuilds the restriction of a session
    reopened after this server forgot it (E-13; its error refuses the reopen); ``temp_dir`` is
    ``hub web``'s own temp folder, one of the workspace folders an unrestricted session with
    every tool reads (ADR 0070); ``hub_settings`` reads the hub's settings files within bounds
    (``HubFileReader.read_skill_file``), whose allow rules such a session gets (none when not
    given).
    """

    def __init__(  # noqa: PLR0913 -- the use case's ports and settings, all injected
        self,
        driver: SessionDriver,
        store: AgentSessionStore,
        *,
        workdirs: WorkdirSource,
        clock: Callable[[], datetime],
        limits: SessionLimits | None = None,
        environment_extra: Mapping[str, str] | None = None,
        new_id: Callable[[], str] = _uuid7,
        new_claude_session_id: Callable[[], str] = _uuid4,
        observed_sessions: ObservedSessionLookup | None = None,
        session_title: Callable[[str, str], str | None] | None = None,
        repo_changes: RepoChangesReader | None = None,
        hidden_environment: Callable[[str], CredentialNames] | None = None,
        restriction_of: Callable[[AgentSession], SessionRestriction | None] | None = None,
        temp_dir: str | None = None,
        hub_settings: BoundedRead | None = None,
    ) -> None:
        self._driver = driver
        self._store = store
        self._workdirs = workdirs
        self._clock = clock
        self._limits = limits or SessionLimits()
        self._environment_extra = dict(environment_extra or {})
        self._new_id = new_id
        self._new_claude_session_id = new_claude_session_id
        self._observed_sessions = observed_sessions
        self._session_title = session_title
        self._repo_changes = repo_changes
        self._hidden_environment = hidden_environment
        self._restriction_of = restriction_of
        self._temp_dir = temp_dir
        self._hub_settings = hub_settings
        # The restriction of each session started with one, kept for its reopening.
        self._restrictions: dict[str, SessionRestriction] = {}
        # Sessions read after a restart: linked to a run but not rebuilt, or known to be free.
        self._restricted_unbuilt: set[str] = set()
        self._unrestricted: set[str] = set()
        # Each branch's pull request as GitHub last named it, and when: (root, branch) -> ...
        self._pull_requests: dict[tuple[str, str], tuple[datetime, RepoPullRequest | None]] = {}
        self._live: dict[str, LiveSession] = {}
        # Per CLI process: what its reported running cost adds to (see ``_session_cost``).
        self._cost_bases: weakref.WeakKeyDictionary[LiveSession, Decimal] = (
            weakref.WeakKeyDictionary()
        )
        self._pumps: set[asyncio.Task[None]] = set()
        self._admission = asyncio.Lock()
        self._stopping = False
        self._ended_named = False
        self._digested = False

    # Reads

    async def workdirs(self, project: str) -> WorkdirList:
        """The folders a session of ``project`` may start in (D6)."""
        return (await self._listing(project)).view()

    async def capabilities(self) -> DriverCapabilities:
        """Whether sessions can start here, and the cloud commands (S8)."""
        return await self._driver.capabilities()

    async def resumable(self, project: str, workdir_id: str) -> ResumableList:
        """Past Claude sessions of one workdir (D7)."""
        resolved = (await self._listing(project)).resolve(workdir_id)
        return ResumableList(items=await self._driver.list_resumable(resolved.path))

    async def list_sessions(
        self,
        *,
        project: str | None,
        status: AgentSessionStatus | None,
        wrote: str | None = None,
    ) -> AgentSessionList:
        """Local agent sessions, newest first; a live one with its open request."""
        stored = await asyncio.to_thread(
            lambda: self._store.list(project=project, status=status, kind="local", wrote=wrote)
        )
        views = [self._view(session) for session in stored]
        return AgentSessionList(items=tuple(await self._with_twins(views)))

    async def snapshot(self, agent_session_id: str) -> AgentSession:
        """One session, with its open permission request while live (E10); ``restricted`` when
        this server holds it to a restriction (its mode cannot change, E-15)."""
        view = (await self._with_twins([await self._session(agent_session_id)]))[0]
        if view.id not in self._restrictions and view.kind == "local":
            await self._learn_restriction(view)
        return self._marked(view)

    async def repo_changes(self, agent_session_id: str) -> SessionRepoChanges:
        """Each listed repo or worktree the session started in, changed a file in or named, as
        git reads it against its base branch (``repo_changes``), with its pull request; and each
        repository it recorded before (``review_targets``) whose folder is gone, read from the
        commits it recorded. Empty without a reader, or when the session's project is gone. A
        repository git cannot read is named in ``warnings``. What was read is recorded on the
        session, so the review outlives the folders."""
        session = await self._session(agent_session_id)
        reader = self._repo_changes
        if reader is None:
            return SessionRepoChanges()
        try:
            listing = await self._listing(session.project)
        except Exception:  # noqa: BLE001 -- an unknown project reads as no repository
            return SessionRepoChanges()
        roots = await self._review_roots(session, listing)
        warnings: list[str] = []
        repos: list[tuple[RepoChanges, str | None]] = []
        for root in roots:
            try:
                read = await asyncio.to_thread(reader.read, root.path, label=root.workdir.label)
                repos.append((read, root.workdir.repo))
            except RepoChangesError:
                warnings.append(f"{root.workdir.label} could not be read by git")
        repos += await self._read_recorded(
            reader, session=session, listing=listing, roots=roots, warnings=warnings
        )
        found = [
            (await self._with_pull_request(reader, session, read), repo) for read, repo in repos
        ]
        await self._record_targets(session, found)
        return SessionRepoChanges(repos=tuple(read for read, _ in found), warnings=tuple(warnings))

    async def _review_roots(
        self, session: AgentSession, listing: WorkdirListing
    ) -> list[ResolvedWorkdir]:
        """The folders read as they are now: ``repo_roots``, then each recorded one still listed."""
        mentions = await asyncio.to_thread(self._call_inputs, session.id)
        roots = list(
            repo_roots(
                listing,
                workdir_id=session.workdir_id,
                paths=(file.path for file in session.changed_files),
                mentions=mentions,
            )
        )
        recorded = {target.root for target in session.review_targets}
        for entry in listing.entries:
            if entry.path in recorded and entry.workdir.kind != "hub" and entry not in roots:
                roots.append(entry)
        return roots[:MAX_REPOS]

    async def _read_recorded(
        self,
        reader: RepoChangesReader,
        *,
        session: AgentSession,
        listing: WorkdirListing,
        roots: Sequence[ResolvedWorkdir],
        warnings: list[str],
    ) -> list[tuple[RepoChanges, str | None]]:
        """Each recorded folder that is gone, from its commits in its repo's own checkout;
        unless the session works on that repo elsewhere now (it moved to a new worktree: that one
        is the change)."""
        read_roots = {root.path for root in roots}
        live_repos = {root.workdir.repo for root in roots}
        checkouts = {
            entry.workdir.repo: entry.path
            for entry in listing.entries
            if entry.workdir.kind == "repo" and entry.workdir.repo
        }
        found: list[tuple[RepoChanges, str | None]] = []
        for target in session.review_targets:
            gone = target.root not in read_roots and target.repo not in live_repos
            if not (gone and target.repo and target.base_sha and target.head_sha):
                continue
            repo_root = checkouts.get(target.repo)
            try:
                if repo_root is None:
                    raise RepoChangesError(target.label)
                read = await asyncio.to_thread(
                    partial(
                        reader.read_recorded,
                        repo_root,
                        label=target.label,
                        root=target.root,
                        branch=target.branch,
                        base=target.base,
                        base_sha=target.base_sha,
                        head_sha=target.head_sha,
                    )
                )
                found.append((read, target.repo))
            except RepoChangesError:
                warnings.append(f"{target.label}: its folder is gone and its commits are not here")
        return found

    async def _with_pull_request(
        self, reader: RepoChangesReader, session: AgentSession, read: RepoChanges
    ) -> RepoChanges:
        """``read`` with its branch's pull request: asked of GitHub at most once a minute per
        branch, else the one the session recorded."""
        if not read.branch:
            return read
        key = (read.root, read.branch)
        now = self._clock()
        cached = self._pull_requests.get(key)
        if cached is not None and (now - cached[0]).total_seconds() < PR_CHECK_SECONDS:
            pull = cached[1]
        else:
            branch = read.branch
            pull = await asyncio.to_thread(lambda: reader.pull_request(read.root, branch=branch))
            self._pull_requests[key] = (now, pull)
        if pull is None:
            recorded = next(
                (t for t in session.review_targets if t.root == read.root and t.pr_url), None
            )
            if recorded is not None and recorded.pr_number is not None and recorded.pr_url:
                pull = RepoPullRequest(
                    number=recorded.pr_number, url=recorded.pr_url, state="UNKNOWN"
                )
        return read if pull is None else read.model_copy(update={"pull_request": pull})

    async def _record_targets(
        self, session: AgentSession, found: Sequence[tuple[RepoChanges, str | None]]
    ) -> None:
        """Keep what was read on the session (the targets of folders not read this time stay)."""
        targets = {target.root: target for target in session.review_targets}
        for read, repo in found:
            if read.base_sha is None:
                continue
            pull = read.pull_request
            targets[read.root] = ReviewTarget(
                repo=repo,
                label=read.label,
                root=read.root,
                branch=read.branch,
                base=read.base,
                base_sha=read.base_sha,
                head_sha=read.head_sha,
                pr_number=pull.number if pull else None,
                pr_url=pull.url if pull else None,
            )
        recorded = tuple(targets.values())[-MAX_REVIEW_TARGETS:]
        if recorded != session.review_targets:
            await asyncio.to_thread(lambda: self._store.update(session.id, review_targets=recorded))

    def _call_inputs(self, agent_session_id: str) -> list[str]:
        """The text of every tool call's input in the session's log, oldest first (at most
        ``MAX_CALLS_READ`` calls): where its shell commands ran and where it sent subagents."""
        texts: list[str] = []
        after = 0
        while len(texts) < MAX_CALLS_READ:
            page = self._store.records(
                agent_session_id, after=after, limit=CALLS_PAGE, kinds=CALL_KINDS
            )
            texts.extend(_strings(record.body.get("input")) for record in page)
            if len(page) < CALLS_PAGE:
                break
            after = page[-1].seq
        return texts[:MAX_CALLS_READ]

    async def repo_commit_diff(
        self, agent_session_id: str, *, path: str, sha: str, old_path: str | None = None
    ) -> RepoCommitDiff:
        """What commit ``sha`` changed in the file at ``path`` (and ``old_path``, its name before
        a rename), read by git in the session's repository that holds it (``repo_changes``'s
        repositories, plus the listed one holding ``path``). ``EntityNotFoundError`` when no
        such repository holds the file, or git knows no such commit."""
        missing = EntityNotFoundError(entity="commit", entity_id=sha)
        reader, root = await self._repo_of(agent_session_id, path, missing)
        paths = [relative_to_root(root, one) for one in (path, old_path) if one]
        try:
            diff = await asyncio.to_thread(
                reader.commit_diff, root, sha=sha, paths=[one for one in paths if one]
            )
        except RepoChangesError as error:
            raise missing from error
        return diff.model_copy(update={"path": path})

    async def repo_file_text(self, agent_session_id: str, *, path: str, sha: str) -> RepoFileText:
        """The file at ``path`` as commit ``sha`` has it, read by git in the session's repository
        that holds it (as ``repo_commit_diff``). ``EntityNotFoundError`` when no such repository
        holds the file, or git knows no such commit."""
        missing = EntityNotFoundError(entity="commit", entity_id=sha)
        reader, root = await self._repo_of(agent_session_id, path, missing)
        relative = relative_to_root(root, path)
        if relative is None:
            raise missing
        try:
            found = await asyncio.to_thread(reader.file_text, root, sha=sha, path=relative)
        except RepoChangesError as error:
            raise missing from error
        return found.model_copy(update={"path": path})

    async def _repo_of(
        self, agent_session_id: str, path: str, missing: EntityNotFoundError
    ) -> tuple[RepoChangesReader, str]:
        """The git reader and the root of the session's listed repository that holds ``path``;
        ``missing`` when there is no reader, or no such repository."""
        session = await self._session(agent_session_id)
        reader = self._repo_changes
        if reader is None:
            raise missing
        try:
            listing = await self._listing(session.project)
        except Exception as error:  # noqa: BLE001 -- an unknown project holds no file
            raise missing from error
        roots = repo_roots(listing, workdir_id=session.workdir_id, paths=(path,))
        root = next((one for one in roots if relative_to_root(one.path, path) is not None), None)
        if root is None:
            raise missing
        return reader, root.path

    async def _session(self, agent_session_id: str) -> AgentSession:
        """The live view of a session, else its stored record (no twin lookup)."""
        live = self._live.get(agent_session_id)
        if live is not None:
            return self._marked(live.view())
        return await asyncio.to_thread(self._store.get, agent_session_id)

    async def events(self, agent_session_id: str, *, after: int, limit: int) -> LogRecordPage:
        """A page of the persisted (redacted) log after ``after``."""
        session = await self._session(agent_session_id)
        records = await asyncio.to_thread(
            lambda: self._store.records(agent_session_id, after=after, limit=limit)
        )
        more = len(records) == limit and records[-1].seq < session.last_seq
        return LogRecordPage(items=records, next_after=records[-1].seq if more else None)

    async def final_reply(self, agent_session_id: str) -> FinalReply:
        """The assistant's text after the session's last message, as stored (redacted), its
        blocks joined by a blank line, and whether that turn was interrupted."""
        await self._session(agent_session_id)
        return await asyncio.to_thread(self._final_reply, agent_session_id)

    def _final_reply(self, agent_session_id: str) -> FinalReply:
        texts: list[str] = []
        interrupted = False
        after = 0
        while page := self._store.records(
            agent_session_id, after=after, limit=REPLY_PAGE, kinds=REPLY_KINDS
        ):
            for record in page:
                if record.kind == "user.message":
                    texts, interrupted = [], False
                elif record.kind == "interrupt":
                    interrupted = True
                elif isinstance(text := record.body.get("text"), str):
                    texts.append(text)
            after = page[-1].seq
        return FinalReply(text="\n\n".join(texts) if texts else None, interrupted=interrupted)

    async def delete(self, agent_session_id: str) -> None:
        """Remove an ended session and its log (L4); a live one raises ``SessionLiveError``."""
        if agent_session_id in self._live:
            raise SessionLiveError(agent_session_id)
        await asyncio.to_thread(self._store.delete, agent_session_id)
        self._restrictions.pop(agent_session_id, None)

    def _marked(self, view: AgentSession) -> AgentSession:
        """``view``, ``restricted`` when this server holds the session to a restriction (its
        permission mode cannot change, E-15): every answer about it says so."""
        if view.id in self._restrictions or view.id in self._restricted_unbuilt:
            return view.model_copy(update={"restricted": True})
        return view

    async def _learn_restriction(self, session: AgentSession) -> None:
        """Whether a session this server forgot (a restart) is held to a restriction, asked of
        ``restriction_of`` so its page offers no mode switch before a reopen (E-15). A link
        that names it but cannot be rebuilt marks it, and is not asked again; an answer of
        none is remembered (a session is linked only when it starts); a read that could not
        tell (``RestrictionUnreadableError``) marks and remembers nothing, so it is asked
        again on the next read."""
        known = session.id in self._unrestricted or session.id in self._restricted_unbuilt
        if self._restriction_of is None or known:
            return
        try:
            kept = await self._restriction(session)
        except RestrictionUnreadableError:
            return
        except SessionRestrictionError:
            self._restricted_unbuilt.add(session.id)
            return
        if kept is None:
            self._unrestricted.add(session.id)

    async def _restriction(self, session: AgentSession) -> SessionRestriction | None:
        """The restriction ``session`` started with: kept in memory, else rebuilt."""
        kept = self._restrictions.get(session.id)
        if kept is None and self._restriction_of is not None:
            kept = await asyncio.to_thread(self._restriction_of, session)
            if kept is not None:
                self._restrictions[session.id] = kept
            else:
                # Rebuilt as free (a reopen): an earlier unbuilt mark no longer holds.
                self._restricted_unbuilt.discard(session.id)
        return kept

    async def _hidden(self, project: str) -> CredentialNames:
        """The credentials ``project``'s hub declares (none without the port)."""
        names = self._hidden_environment
        if names is None:
            return NO_CREDENTIALS
        return await asyncio.to_thread(names, project)

    def live_link(self, project: str, claude_session_id: str) -> AgentSessionLink | None:
        """The live session driving ``claude_session_id`` in ``project`` and whether it waits
        on a permission (``AgentSessionLinks``' first look); safe to call from a thread."""
        for live in list(self._live.values()):
            session = live.session
            if session.project == project and session.claude_session_id == claude_session_id:
                waiting = live.state.status == AgentSessionStatus.WAITING_PERMISSION
                return AgentSessionLink(agent_session_id=session.id, waiting=waiting)
        return None

    # Commands

    async def create(
        self,
        request: CreateAgentSession,
        *,
        restriction: SessionRestriction | None = None,
        tool_access: ToolAccess = "all",
        add_dirs: tuple[str, ...] = (),
    ) -> AgentSession:
        """Start a session in a listed workdir (and send its first prompt, with the screenshot,
        the images and the files attached to it): ``running`` with a prompt, else ``idle``
        (E13). A refused image or file raises before anything starts or is stored.
        ``restriction`` holds the session to a tool policy and a system prompt, now and when it
        is reopened.

        ``tool_access`` and ``add_dirs`` are the server's own choices too (a discovery starts a
        ``read_only`` session that reads the picked repos); the routes never pass them."""
        prompt = request.prompt
        if prompt is not None:
            self._check_size(prompt)
        images = ((decode_screenshot(request.screenshot),) if request.screenshot else ()) + tuple(
            decode_screenshot(screenshot, pointer=f"/screenshots/{index}/data")
            for index, screenshot in enumerate(request.screenshots or ())
        )
        files = tuple(
            decode_message_file(message_file, pointer=f"/files/{index}/data")
            for index, message_file in enumerate(request.files or ())
        )
        async with self._admission:
            await self._check_can_start()
            listing = await self._listing(request.project)
            resolved = listing.resolve(request.workdir_id)
            past = await self._resumed(request, resolved.path)
            hidden = await self._hidden(request.project)
            folders, allowed = await self._workspace(
                listing,
                resolved.path,
                restriction=restriction,
                tool_access=tool_access,
                given=add_dirs,
            )
            minted = (
                None if request.resume_session_id is not None else self._new_claude_session_id()
            )
            claude_session_id = minted if not request.fork else None
            if request.resume_session_id is not None and not request.fork:
                claude_session_id = request.resume_session_id
            state = start_state(with_prompt=prompt is not None)
            now = self._clock()
            session = AgentSession(
                id=self._new_id(),
                project=request.project,
                workdir_id=request.workdir_id,
                workdir_label=resolved.workdir.label,
                claude_session_id=claude_session_id,
                status=state.status,
                mode=request.mode,
                model=request.model,
                effort=request.effort,
                ultracode=request.ultracode is True,
                title=record_text.title(prompt) if prompt else (past.title if past else None),
                last_prompt=prompt_snippet(prompt) if prompt else None,
                created_at=now,
                updated_at=now,
                tool_access=tool_access,
            )
            await asyncio.to_thread(self._store.create, session)
            if restriction is not None:
                self._restrictions[session.id] = restriction
            spec = StartSpec(
                cwd=resolved.path,
                mode=request.mode,
                model=request.model,
                effort=request.effort,
                ultracode=request.ultracode is True,
                resume=request.resume_session_id,
                fork=request.fork,
                session_id=minted,
                environment_extra=self._environment_extra,
                plugin_dirs=resolved.plugin_dirs,
                hidden_environment=hidden,
                tool_policy=None if restriction is None else restriction.tool_policy,
                system_prompt=None if restriction is None else restriction.system_prompt,
                tool_access=tool_access,
                add_dirs=folders,
                allowed_rules=allowed.rules,
            )
            live = await self._start(session, spec, state, problems=allowed.problems)
            try:
                await self._begin(live, prompt, images, files=files)
            except Exception:
                await self._fail_start(live)
                raise
        return self._marked(live.view())

    async def _begin(
        self,
        live: LiveSession,
        prompt: str | None,
        images: tuple[DriverImage, ...],
        *,
        files: tuple[DriverFile, ...] = (),
        by: RecordBy = "web",
    ) -> None:
        """Log the first prompt ``by`` its author (a marker per image and file, never their
        bytes), start the pump, then send the prompt with its images and files."""
        if prompt is not None:
            body = _user_message_body(prompt, images, files)
            await self._emit(live, "user.message", body.as_body(), by=by)
        pump = asyncio.create_task(self._pump(live), name=f"agent-session-{live.id}")
        live.pump = pump
        self._pumps.add(pump)
        pump.add_done_callback(self._pumps.discard)
        if prompt is not None:
            await self._driver.send(live.handle, prompt, images=images, files=files)

    async def _fail_start(self, live: LiveSession) -> None:
        """End a session whose first record or prompt failed ``failed``; the caller re-raises
        the first failure, so one while ending is only suppressed."""
        with contextlib.suppress(Exception):
            await asyncio.shield(self._ending(live, EndReason.FAILED, by="server"))

    async def subscribe(
        self, agent_session_id: str, after: StreamPosition | None
    ) -> AsyncIterator[StreamItem]:
        """The stream from ``after`` (``subscription.frames``; None: live frames only). The
        session is checked here, before any byte is sent; past the subscriber cap the oldest
        stream of the session ends with a reset."""
        live = self._live.get(agent_session_id)
        session = (
            live.view()
            if live is not None
            else await asyncio.to_thread(self._store.get, agent_session_id)
        )

        async def read(after_seq: int, limit: int) -> tuple[LogRecord, ...]:
            return await asyncio.to_thread(
                lambda: self._store.records(agent_session_id, after=after_seq, limit=limit)
            )

        return subscription.frames(session, after, live=live, read=read)

    async def send(self, agent_session_id: str, message: SendMessage) -> MessageAccepted:
        """Log a user message, then pass it on: it plays after the running turn. A message to a
        local session that ended (not ``log_full``) resumes it in place first (``_reopen``)."""
        self._check_size(message.text)
        images = tuple(
            decode_screenshot(screenshot, pointer=f"/screenshots/{index}/data")
            for index, screenshot in enumerate(message.screenshots or ())
        )
        files = tuple(
            decode_message_file(message_file, pointer=f"/files/{index}/data")
            for index, message_file in enumerate(message.files or ())
        )
        live = await self._commandable(agent_session_id, reopen=True)
        async with live.commands:
            self._refuse(live, Send())
            body = _user_message_body(message.text, images, files)
            seq = await self._emit(live, "user.message", body.as_body(), by="web")
            if seq is None:
                raise await self._log_full(live)
            live.state = apply(live.state, Send())
            await self._sync(live)
            await self._driver.send(live.handle, message.text, images=images, files=files)
        return MessageAccepted(seq=seq)

    async def stop_task(self, agent_session_id: str, task_id: str) -> AgentSession:
        """Stop a running task (a background agent or command): the CLI ends it and its
        ``task`` record with ``stopped`` follows. A task not running (it just ended, or never
        ran here) is left alone, so a stop that crosses its end is not an error."""
        live = await self._commandable(agent_session_id)
        async with live.commands:
            if task_id in live.tasks:
                await self._driver.stop_task(live.handle, task_id)
            return self._marked(live.view())

    async def interrupt(self, agent_session_id: str) -> AgentSession:
        """Interrupt the running turn: open requests are denied ``by: closed``, then the
        ``interrupt`` record; the turn's result follows on the stream (AC-165.17)."""
        live = await self._commandable(agent_session_id)
        async with live.commands:
            self._refuse(live, Interrupt())
            if await self._emit(live, "interrupt", {}, by="web") is None:
                raise await self._log_full(live)
            for request_id in list(live.requests):
                await self._close_request(live, request_id)
            live.state = apply(live.state, Interrupt())
            await self._sync(live)
            await self._driver.interrupt(live.handle)
        return self._marked(live.view())

    async def answer(
        self, agent_session_id: str, request_id: str, decision: PermissionDecision
    ) -> AgentSession:
        """Answer an open permission request once (E7): the decision is logged ``by: web``,
        then the driver gets it; a plan approval's ``mode`` follows as ``settings`` (E6)."""
        live = await self._commandable(agent_session_id)
        async with live.commands:
            if request_id in live.answered:
                raise PermissionAnsweredError(request_id)
            self._refuse(live, Answer(request_id=request_id))
            answer = validate(live.requests[request_id].request, decision)
            open_request = live.requests.pop(request_id)
            live.answered.add(request_id)
            live.state = apply(live.state, Answer(request_id=request_id))
            body = PermissionDecisionBody(
                request_id=request_id,
                decision=decision.decision,
                message=decision.message,
                answers=decision.answers,
                suggestion=decision.suggestion,
                mode=decision.mode,
            ).as_body()
            seq = await self._emit(live, "permission.decision", body, by="web")
            if seq is None:
                # The decision is not in the log, so it is not applied: the driver is denied
                # and the session's end logs the request as denied ``by: closed``.
                live.requests[request_id] = open_request
                with contextlib.suppress(PermissionAnsweredError, UnknownPermissionError):
                    await self._driver.answer_permission(live.handle, request_id, closed_answer())
                raise await self._log_full(live)
            # Stored before the driver goes on, as ``interrupt`` does: the turn's own status
            # writes then always come after this one.
            await self._sync(live)
            try:
                await self._driver.answer_permission(live.handle, request_id, answer)
            except PermissionAnsweredError, UnknownPermissionError:
                # The CLI cancelled the request just before the click: the logged decision is
                # its one record, its ``PermissionClosed`` finds it closed, and a plan
                # approval's mode no longer applies.
                return self._marked(live.view())
            if decision.mode is not None:
                await self._driver.set_mode(live.handle, decision.mode)
                await self._emit(
                    live, "settings", SettingsBody(mode=decision.mode).as_body(), by="web"
                )
                await self._sync(live, {"mode": decision.mode})
        return self._marked(live.view())

    async def change_settings(
        self, agent_session_id: str, settings: SessionSettings
    ) -> AgentSession:
        """Change the mode, the model or the effort, logged as ``settings``. A session held to a
        restriction
        keeps its mode (``SessionModeLockedError``, nothing logged or changed)."""
        live = await self._commandable(agent_session_id)
        async with live.commands:
            self._refuse(live, ChangeSettings())
            if settings.mode is not None and agent_session_id in self._restrictions:
                raise SessionModeLockedError(agent_session_id)
            body = SettingsBody(
                mode=settings.mode,
                model=settings.model,
                effort=settings.effort,
                ultracode=settings.ultracode,
            ).as_body()
            if await self._emit(live, "settings", body, by="web") is None:
                raise await self._log_full(live)
            fields: AgentSessionFields = {}
            if settings.mode is not None:
                await self._driver.set_mode(live.handle, settings.mode)
                fields["mode"] = settings.mode
            if settings.model is not None:
                await self._driver.set_model(live.handle, settings.model)
                fields["model"] = settings.model
            if settings.effort is not None:
                await self._driver.set_effort(live.handle, settings.effort)
                fields["effort"] = settings.effort
            if settings.ultracode is not None:
                await self._driver.set_ultracode(live.handle, on=settings.ultracode)
                fields["ultracode"] = settings.ultracode
            await self._sync(live, fields)
        return self._marked(live.view())

    async def close(self, agent_session_id: str) -> AgentSession:
        """End the session ``closed`` (idempotent: an ended one is answered as it is)."""
        live = self._live.get(agent_session_id)
        if live is None:
            return self._marked(await asyncio.to_thread(self._store.get, agent_session_id))
        await asyncio.shield(self._ending(live, EndReason.CLOSED, by="web"))
        await self._drain(live)
        return self._marked(await asyncio.to_thread(self._store.get, agent_session_id))

    async def sweep(self, now: datetime | None = None, *, purge: bool = True) -> None:
        """Apply time (P9): deny requests past their deadline (``by: timeout``), end sessions
        idle past the idle timeout (``idle_timeout``) and, with ``purge``, remove sessions that
        ended more than the retention ago (AC-165.53)."""
        now = now or self._clock()
        await self._name(now)
        if not self._digested:
            self._digested = True
            await self._digest_stored()
        for live in list(self._live.values()):
            if live.pump is not None and live.pump.done() and not live.ended:
                # The pump died without ending the session (cancelled): reclaim it.
                with contextlib.suppress(Exception):
                    await asyncio.shield(self._ending(live, EndReason.FAILED, by="server"))
                continue
            for request_id, open_request in list(live.requests.items()):
                if expired(open_request.view, now):
                    await self._time_out(live, request_id)
            idle_since = live.idle_since
            idle = live.state.status == AgentSessionStatus.IDLE and not live.tasks
            if idle and idle_since is not None and now - idle_since >= self._limits.idle:
                await asyncio.shield(self._ending(live, EndReason.IDLE_TIMEOUT, by="timeout"))
        if purge:
            cutoff = now - self._limits.retention
            await asyncio.to_thread(self._store.purge_ended_before, cutoff)

    async def shutdown(self) -> None:
        """End every live session ``server_stopped`` (P12), in parallel; no session starts
        after this."""
        self._stopping = True
        lives = list(self._live.values())
        ends = [
            self._ending(
                live,
                EndReason.SERVER_STOPPED,
                by="server",
                before=before_of(
                    requests=bool(live.requests),
                    turns=live.state.turns,
                    tasks=bool(live.tasks),
                ),
            )
            for live in lives
        ]
        await asyncio.gather(*ends, return_exceptions=True)
        pumps = set(self._pumps)
        if pumps:
            _, late = await asyncio.wait(pumps, timeout=DRAIN_SECONDS)
            for pump in late:
                pump.cancel()

    # Reopening after a restart (ADR 0071)

    async def reopen_candidates(self) -> tuple[ReopenCandidate, ...]:
        """The local sessions to reopen now that hub web runs again (A2): the rows a crash left
        unfinished, and the rows a clean stop ended whose last record is its ``close``. Call it
        before ``end_unfinished``. Each log is read ``REOPEN_KINDS`` only, a page at a time, up
        to the log cap. A crash's requests with no decision are closed ``by: server``, and each
        of its candidates gets the ``close`` a clean stop writes (``before`` its kind). A log
        that cannot be read gets an ``error`` record and its session stays ended; the others
        go on."""
        return await asyncio.to_thread(self._reopen_candidates)

    def _reopen_candidates(self) -> tuple[ReopenCandidate, ...]:
        unfinished = self._store.list(statuses=_UNFINISHED, kind="local", limit=_REOPEN_ROWS)
        # The port's ``list`` has no end-reason filter: the newest ``_REOPEN_ROWS`` ended local
        # rows of any end reason are read, and the ``server_stopped`` ones among them kept, so
        # a stopped row older than that many ended rows stays ended.
        stopped = self._store.list(
            status=AgentSessionStatus.ENDED, kind="local", limit=_REOPEN_ROWS
        )
        candidates: list[ReopenCandidate] = []
        for row in (*unfinished, *stopped):
            if row.status == AgentSessionStatus.ENDED and (
                row.end_reason != EndReason.SERVER_STOPPED or self._stays_ended(row)
            ):
                continue
            try:
                records, last_at = self._reopen_records(row)
            except Exception:  # noqa: BLE001 -- one unreadable log never stops the others
                self._offline_error(row.id, UNREADABLE_LOG_MESSAGE)
                continue
            if row.status not in TERMINAL_STATUSES:  # a crash: no one can answer them now
                try:
                    self._close_open_requests(row.id, records)
                except Exception:  # noqa: BLE001 -- one failed write never stops the others
                    self._offline_error(row.id, UNCLOSED_REQUESTS_MESSAGE)
                    continue
            candidate = reopen_candidate(row, records, last_at=last_at)
            if candidate is None:
                continue
            if row.status not in TERMINAL_STATUSES:
                # ``end_unfinished`` ends the row with no ``close``: this one, dated when hub
                # web went down, lets the next start find the session if this reopen never
                # runs. A failed write still reopens it now.
                close = CloseBody(
                    reason=EndReason.SERVER_STOPPED.value, before=candidate.kind
                ).as_body()
                with contextlib.suppress(Exception):
                    self._append_offline(row.id, "close", close, at=last_at)
            candidates.append(candidate)
        return tuple(candidates)

    def _reopen_records(self, row: AgentSession) -> tuple[list[LogRecord], datetime]:
        """The row's ``REOPEN_KINDS`` records, a page at a time up to the log cap, with one page
        of every kind after its last reopen marker (progress since a reopen may be text only),
        and the time of its log's last record (the row's ``updated_at`` with no record)."""
        records: list[LogRecord] = []
        after = 0
        while len(records) < self._limits.log_records and (
            page := self._store.records(row.id, after=after, limit=_BUDGET_PAGE, kinds=REOPEN_KINDS)
        ):
            records.extend(page)
            after = page[-1].seq
        marker = last_reopen_marker(records)
        if marker is not None:
            since = self._store.records(row.id, after=marker.seq, limit=_BUDGET_PAGE)
            read_to = since[-1].seq if since else marker.seq
            records = [
                *(r for r in records if r.seq <= marker.seq),
                *since,
                *(r for r in records if r.seq > read_to),
            ]
        last = self._store.records(row.id, after=max(row.last_seq - 1, 0), limit=1)
        return records, last[-1].at if last else row.updated_at

    def _close_open_requests(self, agent_session_id: str, records: Sequence[LogRecord]) -> None:
        """Deny ``by: server`` each request with no decision in ``records``."""
        for request_id in open_requests(records):
            body = PermissionDecisionBody(
                request_id=request_id, decision="deny", message=SERVER_STOPPED_MESSAGE
            ).as_body()
            self._append_offline(agent_session_id, "permission.decision", body)

    def _offline_error(self, agent_session_id: str, message: str) -> None:
        """Log why a session that should reopen cannot, if its log takes the record."""
        with contextlib.suppress(Exception):
            self._append_offline(agent_session_id, "error", {"message": message})

    def _stays_ended(self, row: AgentSession) -> bool:
        """Whether a row a clean stop ended stays ended, told from its log's last records: its
        last ``REOPEN_KINDS`` record is not a ``close`` (or there is none among them), or that
        ``close`` says ``idle``."""
        tail = self._store.records(
            row.id,
            after=max(row.last_seq - _REOPEN_TAIL, 0),
            limit=_REOPEN_TAIL,
            kinds=REOPEN_KINDS,
        )
        return not tail or tail[-1].kind != "close" or reopen_kind(row.status, tail) is None

    def _append_offline(
        self,
        agent_session_id: str,
        kind: RecordKind,
        body: dict[str, JsonValue],
        *,
        at: datetime | None = None,
    ) -> None:
        """Append a ``by: server`` record to a session that is not live, redacted, after the
        stored row's ``last_seq``, at ``at`` (else now)."""
        stored = self._store.get(agent_session_id)
        raw = LogRecord(
            seq=stored.last_seq + 1, at=at or self._clock(), kind=kind, by="server", body=body
        )
        self._store.append(agent_session_id, [record_text.redacted(raw, self._limits)])

    async def reopen_after_restart(
        self, candidates: Sequence[ReopenCandidate]
    ) -> tuple[AgentSession, ...]:
        """Reopen the sessions ``reopen_candidates`` read, in place, each on the message that
        says hub web went down (``user.message`` ``by: server``; P11 / Q6): the waiting ones
        first, then the busy ones, each group latest first, at most ``sessions_max`` (0: no
        limit). One that cannot reopen, past the limit included, stays ended with an ``error``
        record that says why (D17); one failure never stops the others. One a message reopened
        first gets no second message. Returns the sessions live now."""
        ordered = sorted(candidates, key=lambda c: (c.kind != "waiting", -c.at.timestamp()))
        limit = self._limits.sessions_max
        reopened: list[AgentSession] = []
        for candidate in ordered:
            if limit and len(reopened) >= limit:
                why = str(LiveLimitError(limit=limit, sessions=()))
            else:
                try:
                    outcome = await self._reopen_after_restart(candidate)
                except (SessionsUnavailableError, LiveLimitError) as error:
                    why = str(error)
                except Exception:  # noqa: BLE001 -- one session's failure never stops the others
                    why = _START_FAILED
                else:
                    if isinstance(outcome, LiveSession):
                        reopened.append(self._marked(outcome.view()))
                        continue
                    why = outcome
            body: dict[str, JsonValue] = {"message": REOPEN_FAILED + why}
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._append_offline, candidate.session.id, "error", body)
        return tuple(reopened)

    async def _reopen_after_restart(self, candidate: ReopenCandidate) -> LiveSession | str:
        """The session reopened on the went-down message, or already live; else why not."""
        async with self._admission:
            live = self._live.get(candidate.session.id)
            if live is not None and not live.ended:
                return live  # a message reopened it first
            stored, why = await self._why_not_reopened(candidate.session.id)
        if why is not None:
            return why
        message = went_down_message(
            candidate.kind, candidate.at, lost=candidate.lost, waiting_on=candidate.waiting_on
        )
        live = await self._reopen(stored, message=message)
        return _CONVERSATION_MISSING if live is None else live

    async def _why_not_reopened(self, agent_session_id: str) -> tuple[AgentSession, str | None]:
        """The stored row, and why ``_reopen`` would leave it ended (None: it would not)."""
        stored = await asyncio.to_thread(self._store.get, agent_session_id)
        ended = stored.status in {AgentSessionStatus.ENDED, AgentSessionStatus.FAILED}
        if not ended or stored.kind != "local" or stored.claude_session_id is None:
            return stored, _NOT_LOCAL_ENDED
        resolved = (await self._listing(stored.project)).resolve(stored.workdir_id)
        listed = await self._driver.list_resumable(resolved.path)
        if all(past.session_id != stored.claude_session_id for past in listed):
            return stored, _CONVERSATION_MISSING
        return stored, None

    # Starting

    async def _listing(self, project: str) -> WorkdirListing:
        return await asyncio.to_thread(self._workdirs, project)

    def _check_size(self, text: str) -> None:
        size = len(text.encode())
        if size > self._limits.message_max_bytes:
            raise MessageTooLargeError(size=size, limit=self._limits.message_max_bytes)

    async def _check_can_start(self) -> None:
        if self._stopping:
            raise SessionsUnavailableError(_STOPPING)
        capabilities = await self._driver.capabilities()
        if not capabilities.available:
            raise SessionsUnavailableError(capabilities.reason or "sessions cannot start here")
        limit = self._limits.sessions_max
        if limit and len(self._live) >= limit:
            await self._free_slot()

    async def _free_slot(self) -> None:
        """At the live limit, end the local session idle the longest ``idle_timeout``, as the
        sweep later would: a message reopens it in place. The limit refuses only when every live
        session is busy (running, a request open, a task running) or a cloud one, which cannot be
        reopened; the refusal lists the live local sessions, for the owner to pick one to close."""
        waiting = [
            (live.idle_since, live)
            for live in self._live.values()
            if not live.ended
            and live.session.kind == "local"
            and live.state.status == AgentSessionStatus.IDLE
            and not live.requests
            and not live.tasks
            and live.idle_since is not None
        ]
        if not waiting:
            sessions = [
                LimitedSession(id=live.id, title=live.session.title, status=live.state.status)
                for live in self._live.values()
                if not live.ended and live.session.kind == "local"
            ]
            raise LiveLimitError(limit=self._limits.sessions_max, sessions=sessions)
        _, oldest = min(waiting, key=lambda pair: pair[0])
        await asyncio.shield(self._ending(oldest, EndReason.IDLE_TIMEOUT, by="server"))

    async def _resumed(self, request: CreateAgentSession, cwd: str) -> PastSession | None:
        wanted = request.resume_session_id
        if wanted is None:
            return None
        for past in await self._driver.list_resumable(cwd):
            if past.session_id == wanted:
                return past
        raise UnknownResumeError(wanted)

    async def _start(
        self,
        session: AgentSession,
        spec: StartSpec,
        state: SessionState,
        *,
        problems: tuple[str, ...] = (),
    ) -> LiveSession:
        try:
            handle = await self._driver.start(spec)
        except Exception:
            now = self._clock()
            await asyncio.to_thread(
                lambda: self._store.update(
                    session.id,
                    status=AgentSessionStatus.FAILED,
                    end_reason=EndReason.FAILED,
                    ended_at=now,
                    updated_at=now,
                )
            )
            raise
        live = LiveSession(
            session=session,
            handle=handle,
            state=state,
            limits=self._limits,
            cwd=spec.cwd,
            workspace={
                "add_dirs": list(spec.add_dirs),
                "allow_rules": list(spec.allowed_rules),
                "problems": list(problems),
            },
        )
        if state.status == AgentSessionStatus.IDLE:
            live.idle_since = session.created_at
        self._live[session.id] = live
        return live

    # Commands' checks

    async def _with_twins(self, sessions: list[AgentSession]) -> list[AgentSession]:
        """``sessions`` with ``observed_session_id`` set where the twin was observed; the
        lookup folds events, so it runs off the loop."""
        lookup = self._observed_sessions
        pairs = {
            (item.project, item.claude_session_id)
            for item in sessions
            if item.claude_session_id is not None
        }
        if lookup is None or not pairs:
            return sessions
        # One call, so one snapshot of the events answers the whole list.
        observed = await asyncio.to_thread(lookup.observed, pairs)
        return [
            item.model_copy(update={"observed_session_id": item.claude_session_id})
            if (item.project, item.claude_session_id) in observed
            else item
            for item in sessions
        ]

    def _view(self, session: AgentSession) -> AgentSession:
        live = self._live.get(session.id)
        return self._marked(session if live is None else live.view())

    async def _commandable(self, agent_session_id: str, *, reopen: bool = False) -> LiveSession:
        """The live session a command acts on; an ended (or unknown) one raises, unless
        ``reopen`` and it can be resumed in place."""
        live = self._live.get(agent_session_id)
        if live is not None and not live.ended:
            return live
        session = await asyncio.to_thread(self._store.get, agent_session_id)
        if session.end_reason == EndReason.LOG_FULL:
            raise LogFullError(agent_session_id)
        if reopen:
            reopened = await self._reopen(session)
            if reopened is not None:
                return reopened
        raise SessionTerminalError(agent_session_id, status=session.status.value)

    async def _reopen(
        self, session: AgentSession, *, message: str | None = None
    ) -> LiveSession | None:
        """Drive an ended local session again, same id and log, on its Claude conversation
        (``--resume``): ``idle``, its log budget counted from what it holds; with ``message``,
        ``running`` on that message ``by: server`` (sent only when this call reopens it). None
        when Claude no longer lists that conversation for the workdir (it never got a message,
        or was removed): the session stays ended."""
        async with self._admission:
            live = self._live.get(session.id)
            if live is not None and not live.ended:
                return live  # another message reopened it meanwhile
            claude_session_id = session.claude_session_id
            stored = await asyncio.to_thread(self._store.get, session.id)
            ended = stored.status in {AgentSessionStatus.ENDED, AgentSessionStatus.FAILED}
            if not ended or stored.kind != "local" or claude_session_id is None:
                return None
            await self._check_can_start()
            listing = await self._listing(session.project)
            resolved = listing.resolve(session.workdir_id)
            listed = await self._driver.list_resumable(resolved.path)
            if all(past.session_id != claude_session_id for past in listed):
                return None
            # Counted before the CLI starts: once ``_start`` registers the session, nothing
            # awaits until its budget is set, so no record is admitted by a fresh one.
            budget, digest = await asyncio.to_thread(self._log_of, session.id)
            now = self._clock()
            state = start_state(with_prompt=message is not None)
            fields: AgentSessionFields = {
                "status": state.status,
                "end_reason": None,
                "ended_at": None,
                "updated_at": now,
                **digest.fields(),
            }
            hidden = await self._hidden(session.project)
            # Any restriction that cannot be told or rebuilt refuses the reopen (fail closed,
            # E-13), a project no registered hub names included.
            kept = await self._restriction(session)
            # A read-only session stays read-only once reopened.
            folders, allowed = await self._workspace(
                listing, resolved.path, restriction=kept, tool_access=stored.tool_access
            )
            reopened = await asyncio.to_thread(lambda: self._store.update(session.id, **fields))
            spec = StartSpec(
                cwd=resolved.path,
                mode=reopened.mode,
                model=reopened.model,
                effort=reopened.effort,
                ultracode=reopened.ultracode,
                resume=claude_session_id,
                session_id=None,
                environment_extra=self._environment_extra,
                plugin_dirs=resolved.plugin_dirs,
                hidden_environment=hidden,
                tool_policy=None if kept is None else kept.tool_policy,
                system_prompt=None if kept is None else kept.system_prompt,
                tool_access=reopened.tool_access,
                add_dirs=folders,
                allowed_rules=allowed.rules,
            )
            live = await self._start(reopened, spec, state, problems=allowed.problems)
            if message is None:
                live.idle_since = now
            live.budget = budget
            try:
                await self._begin(live, message, (), by="server")
            except Exception:
                await self._fail_start(live)
                raise
            return live

    async def _workspace(
        self,
        listing: WorkdirListing,
        cwd: str,
        *,
        restriction: SessionRestriction | None,
        tool_access: ToolAccess,
        given: tuple[str, ...] = (),
    ) -> tuple[tuple[str, ...], AllowRules]:
        """The folders a session reads besides its cwd and the hub's allow rules it gets (ADR
        0070, Q2): ``given``, the workspace folders and the rules (read off the loop) for one
        with no restriction and every tool; ``given`` alone and no rule for an investigation or
        a read-only discovery."""
        if restriction is not None or tool_access != "all":
            return given, _NO_RULES
        folders = session_add_dirs(listing, cwd, temp_dir=self._temp_dir, given=given)
        read = self._hub_settings
        hub = next((entry.path for entry in listing.entries if entry.workdir.kind == "hub"), None)
        if read is None or hub is None:
            return folders, _NO_RULES
        return folders, await asyncio.to_thread(hub_allow_rules, hub, read)

    def _log_of(self, agent_session_id: str) -> tuple[LogBudget, SessionDigest]:
        """The log budget of a session that already holds records (it goes on, not anew), and
        the digest its log folds to."""
        records = 0
        stored_bytes = 0
        after = 0
        digest = SessionDigest()
        while page := self._store.records(agent_session_id, after=after, limit=_BUDGET_PAGE):
            records += len(page)
            stored_bytes += sum(record.text_bytes for record in page)
            for record in page:
                digest.add(record)
            after = page[-1].seq
        return LogBudget(self._limits, records=records, stored_bytes=stored_bytes), digest

    def _digest_of(self, agent_session_id: str) -> SessionDigest:
        """The digest of a stored log, reading only the kinds it folds."""
        digest = SessionDigest()
        after = 0
        while page := self._store.records(
            agent_session_id, after=after, limit=_BUDGET_PAGE, kinds=DIGEST_KINDS
        ):
            for record in page:
                digest.add(record)
            after = page[-1].seq
        return digest

    async def _digest_stored(self) -> None:
        """Give the stored sessions whose log holds records but whose digest is empty (they
        predate it) the digest their log folds to; a live session keeps its own."""
        stored = await asyncio.to_thread(lambda: self._store.list(kind="local"))
        for session in stored:
            if session.id in self._live or session.last_seq == 0:
                continue
            if not SessionDigest.of(session).empty:
                continue
            try:
                digest = await asyncio.to_thread(self._digest_of, session.id)
                if not digest.empty:
                    fields = digest.fields()
                    await asyncio.to_thread(partial(self._store.update, session.id, **fields))
            except AgentSessionNotFoundError:
                continue  # deleted meanwhile

    def _refuse(self, live: LiveSession, command: SessionCommand) -> None:
        if live.state.terminal and live.state.end_reason == EndReason.LOG_FULL:
            raise LogFullError(live.id)
        refuse(live.state, command, agent_session_id=live.id)

    async def _log_full(self, live: LiveSession) -> LogFullError:
        """Wait until the full session has ended; the error to raise."""
        if live.end_task is not None:
            await asyncio.shield(live.end_task)
        return LogFullError(live.id)

    # The log

    async def _emit(
        self,
        live: LiveSession,
        kind: RecordKind,
        body: dict[str, JsonValue],
        *,
        by: RecordBy,
        reserved: bool = False,
        stored: dict[str, JsonValue] | None = None,
    ) -> int | None:
        """Store the redacted copy of a record and publish the raw one; its ``seq``, or None
        when the log is full (the session then ends ``log_full``). ``stored`` is the body the
        stored copy is redacted from, when it is not ``body``."""
        reserved = reserved or live.ended or kind in _RESERVED_KINDS
        async with live.emit_lock:
            now = self._clock()
            raw = LogRecord(seq=live.last_seq + 1, at=now, kind=kind, by=by, body=body)
            source = raw if stored is None else raw.model_copy(update={"body": stored})
            admission = live.budget.admit(
                record_text.redacted(source, self._limits), reserved=reserved
            )
            if not isinstance(admission, Full):
                try:
                    await asyncio.to_thread(self._store.append, live.id, [admission.record])
                except AgentSessionNotFoundError:
                    if live.ended:  # deleted while its last records came in
                        return None
                    raise
                live.last_seq = raw.seq
                live.digest.add(admission.record)
                await live.publish(self._live_copy(raw, admission.record, admission))
                return raw.seq
        if not live.ended:
            self._ending(live, EndReason.LOG_FULL, by="server", full=admission)
        return None

    def _live_copy(self, raw: LogRecord, stored: LogRecord, admission: object) -> LogRecord:
        """The record subscribers see now: raw text, cut as the stored copy is (P8, E9)."""
        body = dict(raw.body)
        limits = self._limits
        if isinstance(admission, Truncated):
            content = body.get("content")
            text = content if isinstance(content, str) else record_text.compact_json(content)
            body |= {
                "content": record_text.clip_bytes(text, limits.tool_result_bytes),
                "truncated": True,
                "original_bytes": len(text.encode()),
            }
        message = body.get("message")
        if raw.kind == "error" and isinstance(message, str):
            body["message"] = record_text.clip_bytes(message, limits.error_bytes)
        return raw.model_copy(update={"body": body, "text_bytes": stored.text_bytes})

    async def _sync(self, live: LiveSession, fields: AgentSessionFields | None = None) -> None:
        """Store the session's status (and ``fields``); publish a status frame on a change.

        Writes of one session run one at a time (``sync_lock``) and each reads the state once it
        holds the lock, right before its store write: a write that waited never stores a state
        older than the one stored before it, and frames follow the stored order.
        """
        async with live.sync_lock:
            now = self._clock()
            state = live.state
            changed = state.status != live.session.status
            update: AgentSessionFields = {"status": state.status, "updated_at": now}
            if state.terminal:
                update |= {"end_reason": state.end_reason, "ended_at": now}
            digest, version = live.digest.pending()
            update |= digest
            update |= fields or {}
            if state.status != AgentSessionStatus.IDLE:
                live.idle_since = None
            elif changed or live.idle_since is None:
                live.idle_since = now
            live.session = await asyncio.to_thread(lambda: self._store.update(live.id, **update))
            live.digest.saved(version)
            if changed:
                await live.publish(StatusFrame(status=state.status, end_reason=state.end_reason))

    async def _close_request(
        self,
        live: LiveSession,
        request_id: str,
        *,
        by: RecordBy = "closed",
        message: str | None = None,
    ) -> bool:
        """Deny an open request because the session closes, is interrupted or the CLI dropped
        it (``by: closed``), or hub web stops cleanly (``by: server``); the driver denies it
        itself. False when it was not open, so a request never gets a second decision."""
        if live.requests.pop(request_id, None) is None:
            return False
        live.answered.add(request_id)
        body = PermissionDecisionBody(request_id=request_id, decision="deny").as_body()
        body["message"] = closed_answer().message if message is None else message
        await self._emit(live, "permission.decision", body, by=by, reserved=True)
        return True

    async def _on_closed(self, live: LiveSession, request_id: str) -> None:
        """The CLI cancelled a parked request (P5): it ends denied ``by: closed``; a request
        no longer open is left as it is."""
        if live.ended or not await self._close_request(live, request_id):
            return
        live.state = apply(live.state, Answer(request_id=request_id))
        await self._sync(live)

    async def _time_out(self, live: LiveSession, request_id: str) -> None:
        """Deny a request nobody answered before its deadline (AC-165.28)."""
        async with live.commands:
            if live.ended or request_id not in live.requests:
                return
            live.requests.pop(request_id)
            live.answered.add(request_id)
            live.state = apply(live.state, Answer(request_id=request_id))
            answer = timeout_answer()
            body = PermissionDecisionBody(
                request_id=request_id, decision="deny", message=answer.message
            ).as_body()
            await self._emit(live, "permission.decision", body, by="timeout", reserved=True)
            await self._sync(live)  # before the driver goes on, as in ``answer``
            # The driver may have ended the request itself meanwhile.
            with contextlib.suppress(PermissionAnsweredError, UnknownPermissionError):
                await self._driver.answer_permission(live.handle, request_id, answer)

    # Ending

    def _ending(
        self,
        live: LiveSession,
        reason: EndReason,
        *,
        by: RecordBy,
        full: Full | None = None,
        before: Before | None = None,
    ) -> asyncio.Task[None]:
        """The task that ends the session (the first reason wins); ``before`` goes to the
        ``close`` record."""
        if live.end_task is None:
            live.end_task = asyncio.create_task(
                self._end(live, reason, by=by, full=full, before=before)
            )
        return live.end_task

    async def _end(
        self,
        live: LiveSession,
        reason: EndReason,
        *,
        by: RecordBy,
        full: Full | None,
        before: Before | None = None,
    ) -> None:
        live.ended = True
        self._live.pop(live.id, None)
        exited = by == "driver"
        running = live.state.turns > 0
        live.state = apply(
            live.state, Close() if reason == EndReason.CLOSED else End(reason=reason)
        )
        try:
            if full is not None:
                truncated = LogTruncatedBody(cap=full.cap, limit=full.limit).as_body()
                await self._emit(live, "log.truncated", truncated, by="server")
            stopped = reason == EndReason.SERVER_STOPPED
            for request_id in list(live.requests):
                if stopped:
                    await self._close_request(
                        live, request_id, by="server", message=SERVER_STOPPED_MESSAGE
                    )
                else:
                    await self._close_request(live, request_id)
            if running and not exited and reason != EndReason.CLOSED:
                await self._emit(live, "interrupt", {}, by="server")
                await _bounded(self._driver.interrupt(live.handle), INTERRUPT_SECONDS)
            if not exited:
                close = CloseBody(reason=reason.value, before=before).as_body()
                await self._emit(live, "close", close, by=by)
            await self._sync(live, await self._title_fields(live))
        finally:
            # A store that fails while the session ends never keeps the CLI running.
            await _bounded(self._driver.close(live.handle), CLOSE_SECONDS)

    async def _drain(self, live: LiveSession) -> None:
        """Wait (bounded) until the driver's last events are logged."""
        if live.pump is not None and not live.pump.done():
            await asyncio.wait({live.pump}, timeout=DRAIN_SECONDS)

    # The pump

    async def _pump(self, live: LiveSession) -> None:
        try:
            async for event in self._driver.events(live.handle):
                await self._on_event(live, event)
            if not live.ended:
                await self._fail(live, "the session's events ended without an exit")
        except Exception as error:  # noqa: BLE001 -- a driver failure fails the session
            if not live.ended:
                await self._fail(live, f"the session's driver failed ({type(error).__name__})")
        finally:
            try:
                if live.end_task is not None:
                    with contextlib.suppress(Exception):  # the end's own failure is its caller's
                        await asyncio.shield(live.end_task)
            finally:
                await live.finish()

    async def _fail(self, live: LiveSession, message: str) -> None:
        """End the session ``failed`` first (so a store that fails cannot keep it live), then
        log the ``error``; a failure to log it is suppressed."""
        self._ending(live, EndReason.FAILED, by="server")
        with contextlib.suppress(Exception):
            await self._emit(live, "error", {"message": message}, by="server")

    async def _on_event(self, live: LiveSession, event: DriverEvent) -> None:
        self._track_task(live, event)
        match event:
            case TextDelta(block=block, text=text):
                async with live.emit_lock:
                    await live.publish(live.ring.push(live.last_seq, block, text))
            case InitEvent():
                await self._on_init(live, event)
            case PermissionRequest():
                await self._on_permission(live, event)
            case PermissionClosed(request_id=request_id):
                await self._on_closed(live, request_id)
            case TurnResult():
                await self._on_result(live, event)
            case Exited(code=code):
                await self._on_exit(live, code)
            case _:
                await self._record_event(live, event)

    async def _record_event(
        self,
        live: LiveSession,
        event: TextBlock | Thinking | ToolCall | ToolResult | Todos | TaskEvent | DriverError,
    ) -> None:
        """Log an event that is only a record of its own kind."""
        match event:
            case ToolCall():
                await self._emit(live, "tool.call", await _tool_call_record(event), by="driver")
            case DriverError():
                live.error_logged = True
                await self._emit(live, "error", _event_body(event), by="driver")
            case _:
                await self._emit(live, event.kind, _event_body(event), by="driver")

    def _track_task(self, live: LiveSession, event: DriverEvent) -> None:
        """Keep the session's running tasks (its record is logged as any other event). The idle
        timeout counts from the last task's end, since the session was at work until then."""
        if not isinstance(event, TaskEvent):
            return
        if event.status == "running":
            live.tasks.add(event.task_id)
        elif event.task_id in live.tasks:
            live.tasks.discard(event.task_id)
            if not live.tasks and live.idle_since is not None:
                live.idle_since = self._clock()

    async def _on_init(self, live: LiveSession, event: InitEvent) -> None:
        body = _event_body(event) | {"workspace": live.workspace}
        await self._emit(live, "init", body, by="driver")
        fields: AgentSessionFields = {"claude_session_id": event.session_id}
        if event.model is not None:
            fields["model"] = event.model
        if not live.ended:
            await self._sync(live, fields)

    async def _on_permission(self, live: LiveSession, request: PermissionRequest) -> None:
        # Only the suggestions "Always allow" may apply reach the records and the browser (A11);
        # a guard ask offers none, so only Allow once and Deny (ADR 0070, "The guard card").
        guard = is_guard_ask(request.reason)
        offered = () if guard else offered_suggestions(request.suggestions)
        if offered != request.suggestions:
            request = request.model_copy(update={"suggestions": offered})
        now = self._clock()
        limit = self._limits.summary_bytes
        if guard:
            shown = card_input(request.tool, request.input)
        else:
            shown = None if request.request_kind == "tool" else request.input
        view = OpenPermission(
            request_id=request.request_id,
            tool=request.tool,
            request_kind=request.request_kind,
            summary=record_text.summary(request.tool, request.input, limit=limit),
            input=shown,
            suggestions=request.suggestions,
            reason=clip_reason(request.reason, limit),
            asked_at=now,
            deadline_at=deadline(now, self._limits),
        )
        if live.ended:
            return
        live.requests[request.request_id] = OpenRequest(request=request, view=view)
        live.state = apply(live.state, request)
        body = PermissionRequestBody(
            request_id=view.request_id,
            tool=view.tool,
            request_kind=view.request_kind,
            summary=view.summary,
            input=view.input,
            suggestions=view.suggestions,
            reason=view.reason,
        ).as_body()
        # The stored copy's reason and card are cut from the redacted text, never redacted after
        # the cut: a cut inside a secret would leave a part of it no rule recognises (record_text).
        stored = body | {"reason": stored_reason(request.reason, limit)}
        if guard:
            stored |= {"input": stored_card_input(request.tool, request.input)}
        await self._emit(live, "permission.request", body, by="driver", stored=stored)
        await self._sync(live)

    async def _on_result(self, live: LiveSession, result: TurnResult) -> None:
        # A request still open (a subagent's) outlives the turn: it ends with its own decision.
        await self._emit(live, "result", _event_body(result), by="driver")
        session = live.session
        fields: AgentSessionFields = {
            "cost_usd": self._session_cost(live, result.cost_usd),
            "usage": _sum_usage(session.usage, result.usage),
        }
        fields |= await self._title_fields(live)
        if live.ended:
            async with live.sync_lock:
                digest, version = live.digest.pending()
                live.session = await asyncio.to_thread(
                    lambda: self._store.update(live.id, **(digest | fields))
                )
                live.digest.saved(version)
            return
        live.state = apply(live.state, result)
        await self._sync(live, fields)

    def _session_cost(self, live: LiveSession, reported: Decimal | None) -> Decimal | None:
        """The session's cost once this process reports ``reported``, its running total.

        Claude Code reports the session's total, restored on ``--resume`` from the transcript's
        cost-state line, so a process's results replace the stored cost. A process whose first
        total is below the stored cost restarted from 0 (its predecessor died before writing that
        line): its totals add to the stored cost. A restarted process whose first turn already
        exceeds the stored cost cannot be told from a restored one, and replaces it.
        """
        stored = live.session.cost_usd
        if reported is None:
            return stored
        if live not in self._cost_bases:
            # A restarted process (below the stored cost) adds to it; a restored one replaces it.
            self._cost_bases[live] = (
                stored if stored is not None and reported < stored else Decimal(0)
            )
        return self._cost_bases[live] + reported

    # Naming

    async def _title_fields(self, live: LiveSession) -> AgentSessionFields:
        """``title`` when Claude Code has given the session a new one, else nothing."""
        title = await self._claude_title(live.cwd, live.session.claude_session_id)
        if title is None:
            return {}
        live.named = True
        return {"title": title} if title != live.session.title else {}

    async def _name(self, now: datetime) -> None:
        """The sweep's naming: the stored sessions ended unnamed (once), then the live ones."""
        if not self._ended_named:
            self._ended_named = True
            await self._name_ended()
        for live in list(self._live.values()):
            if not live.named and not live.ended:
                await self._name_live(live, now)

    async def _name_live(self, live: LiveSession, now: datetime) -> None:
        """Take the title of a live session not named yet, at most once per ``TITLE_POLL``."""
        if live.title_checked_at is not None and now - live.title_checked_at < TITLE_POLL:
            return
        live.title_checked_at = now
        fields = await self._title_fields(live)
        if fields and not live.ended:
            await self._sync(live, fields)

    async def _name_ended(self) -> None:
        """Give the stored sessions that ended before Claude Code's title was read (a server
        stopped during the first turn) that title; a session whose workdir is gone keeps its own."""
        stored = await asyncio.to_thread(lambda: self._store.list(kind="local"))
        for session in stored:
            if session.id in self._live or session.ended_at is None:
                continue
            cwd = await self._workdir_path(session)
            title = await self._claude_title(cwd, session.claude_session_id)
            if title is not None and title != session.title:
                await asyncio.to_thread(partial(self._store.update, session.id, title=title))

    async def _workdir_path(self, session: AgentSession) -> str | None:
        """Where ``session`` ran, or None when its project or workdir is gone."""
        try:
            return (await self._listing(session.project)).resolve(session.workdir_id).path
        except Exception:  # noqa: BLE001 -- an unknown project or workdir keeps its title
            return None

    async def _claude_title(self, cwd: str | None, session_id: str | None) -> str | None:
        """The title Claude Code gave the session so far, or None (none yet, or no reader)."""
        read = self._session_title
        if read is None or cwd is None or session_id is None:
            return None
        try:
            return await asyncio.to_thread(read, cwd, session_id)
        except Exception:  # noqa: BLE001 -- a name is never worth failing the turn's record
            return None

    async def _on_exit(self, live: LiveSession, code: int | None) -> None:
        failed = code != 0
        if failed and not live.ended and not live.error_logged:
            message = f"claude exited with code {code}"
            await self._emit(live, "error", {"message": message}, by="server")
        await self._emit(live, "exited", {"code": code}, by="driver")
        if not live.ended:
            reason = EndReason.FAILED if failed else EndReason.CLOSED
            await self._ending(live, reason, by="driver")
