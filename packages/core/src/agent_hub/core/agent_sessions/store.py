"""The ``AgentSessionStore`` port: agent sessions and their logs, persisted (P3, P10).

Synchronous (SQLAlchemy Core over SQLite in production); ``AgentSessionControl`` calls it off
the event loop. ``AgentSessionStoreContract`` checks every implementation:

- ``append`` keeps ``seq`` gap-free: the first record of a batch is ``last_seq + 1`` and each
  next one adds 1, else ``StoreSequenceError`` and nothing is written. It moves ``last_seq``.
- ``records`` and ``list`` keep order (``seq``; newest ``created_at`` first); ``records`` may
  keep only some kinds (the page then holds at most ``limit`` records of those kinds).
- ``links_of`` answers each asked id as ``link_of`` does; ``first_records`` answers each asked
  session's first record of some kinds. Both read many sessions at once, for the session lists.
- ``open_permission`` is never stored: ``get`` and ``list`` answer it as None.
- ``end_unfinished`` ends every non-terminal session (a crash left it so); ``purge_ended_before``
  removes terminal sessions that ended before the cutoff, with their records, and never a live
  one; ``delete`` removes one session and its records.
- An unknown id raises ``AgentSessionNotFoundError`` (``first_records`` leaves it out instead).
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Protocol, TypedDict, Unpack

from agent_hub.core.agent_sessions.agent_session import (
    AgentSession,
    AgentSessionKind,
    AgentSessionStatus,
    ChangedFile,
    EndReason,
    ReviewTarget,
)
from agent_hub.core.agent_sessions.driver import EffortLevel, PermissionMode
from agent_hub.core.agent_sessions.records import LogRecord, RecordKind
from agent_hub.core.readmodels.view_types import Money
from agent_hub.core.sessions.session import TokenUsage


class AgentSessionFields(TypedDict, total=False):
    """The fields ``update`` may change; the others are set once by ``create``."""

    claude_session_id: str | None
    cloud_id: str | None
    url: str | None
    status: AgentSessionStatus
    mode: PermissionMode
    model: str | None
    effort: EffortLevel | None
    ultracode: bool
    title: str | None
    updated_at: datetime
    ended_at: datetime | None
    end_reason: EndReason | None
    cost_usd: Money | None
    usage: TokenUsage | None
    last_prompt: str | None
    last_reply: str | None
    changed_files: tuple[ChangedFile, ...]
    review_targets: tuple[ReviewTarget, ...]


class AgentSessionStore(Protocol):
    """Where agent sessions and their logs are kept."""

    def create(self, session: AgentSession) -> None:
        """Store a new session (its ``last_seq`` must be 0)."""
        ...

    def append(self, agent_session_id: str, records: Sequence[LogRecord]) -> None:
        """Add records to the session's log, gap-free, in one transaction."""
        ...

    def update(self, agent_session_id: str, **fields: Unpack[AgentSessionFields]) -> AgentSession:
        """Change some fields; answers the session as stored now."""
        ...

    def get(self, agent_session_id: str) -> AgentSession:
        """One session."""
        ...

    def list(
        self,
        *,
        project: str | None = None,
        status: AgentSessionStatus | None = None,
        statuses: Collection[AgentSessionStatus] | None = None,
        kind: AgentSessionKind | None = None,
        wrote: str | None = None,
        limit: int = 200,
    ) -> tuple[AgentSession, ...]:
        """Sessions matching every filter given, newest first, at most ``limit``; with
        ``statuses``, only the ones in any of them (none when empty; with ``status`` too, both
        hold); with ``wrote``, only the ones with a ``tool.call`` that changed that file
        (``authorship.wrote``)."""
        ...

    def records(
        self,
        agent_session_id: str,
        *,
        after: int = 0,
        limit: int = 200,
        kinds: Collection[RecordKind] | None = None,
    ) -> tuple[LogRecord, ...]:
        """The session's records with ``seq`` above ``after``, in order, at most ``limit``;
        with ``kinds``, only the records of those kinds."""
        ...

    def link_of(self, project: str, claude_session_id: str) -> str | None:
        """The id of the newest agent session of ``project`` driving that Claude session."""
        ...

    def links_of(self, project: str, claude_session_ids: Collection[str]) -> Mapping[str, str]:
        """``link_of``'s answer for each of ``claude_session_ids`` that has one; the others are
        absent."""
        ...

    def first_records(
        self, agent_session_ids: Collection[str], *, kinds: Collection[RecordKind]
    ) -> Mapping[str, LogRecord]:
        """Each asked session's lowest-``seq`` record of ``kinds``; a session with none, or an
        unknown id, is absent."""
        ...

    def end_unfinished(self, at: datetime, reason: EndReason) -> int:
        """End every session not yet ``ended`` or ``failed``; answers how many."""
        ...

    def purge_ended_before(self, cutoff: datetime) -> int:
        """Remove terminal sessions that ended before ``cutoff``, with their records."""
        ...

    def delete(self, agent_session_id: str) -> None:
        """Remove one session and its records."""
        ...
