"""Sessions that reopen after ``hub web`` restarts (ADR 0071): what each one was doing."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from agent_hub.core.agent_sessions.agent_session import (
    TERMINAL_STATUSES,
    AgentSession,
    AgentSessionStatus,
)
from agent_hub.core.agent_sessions.records import Before, LogRecord, RecordKind

type ReopenKind = Literal["waiting", "busy"]
"""Why a session reopens: ``waiting`` for the owner on a request, or ``busy`` at work."""

# The records read to tell whether a session reopens, and what it lost (the bounds of ADR 0071);
# after the last reopen marker, one page of every kind is read too.
REOPEN_KINDS: Final[frozenset[RecordKind]] = frozenset(
    {
        "permission.request",
        "permission.decision",
        "task",
        "tool.call",
        "tool.result",
        "close",
        "user.message",
        "error",
    }
)
# The start of the ``error`` record of a session that should reopen but cannot (D17).
REOPEN_FAILED: Final = "hub web could not reopen this session: "
# The most characters of the lost command or the request the went-down message names (as a
# session title's limit).
MAX_WENT_DOWN_DETAIL_CHARS: Final = 200


@dataclass(frozen=True, slots=True)
class ReopenCandidate:
    """A session to reopen after a restart: ``kind`` says why, ``at`` when hub web went down
    (P12), ``lost`` the tool call that got no result, ``waiting_on`` the request the owner
    did not answer."""

    session: AgentSession
    kind: ReopenKind
    at: datetime
    lost: LogRecord | None
    waiting_on: LogRecord | None


def reopen_candidate(
    session: AgentSession, records: Sequence[LogRecord], *, last_at: datetime
) -> ReopenCandidate | None:
    """The candidate a session is, from its ``REOPEN_KINDS`` records, or None.

    An ended row counts only when its last record is a ``close`` (a clean stop): ``at`` is
    that record's time; else (a crash) ``at`` is ``last_at``, the log's last record's time.
    ``lost`` and ``waiting_on`` are read from the last run alone (the records since the close
    before it)."""
    stopped = bool(records) and records[-1].kind == "close"
    if session.status in TERMINAL_STATUSES and not stopped:
        return None
    kind = reopen_kind(session.status, records)
    if kind is None:
        return None
    run = _last_run(records)
    return ReopenCandidate(
        session=session,
        kind=kind,
        at=records[-1].at if stopped else last_at,
        lost=lost_call(run),
        waiting_on=_unanswered(run) if kind == "waiting" else None,
    )


def before_of(*, requests: bool, turns: int, tasks: bool) -> Before:
    """What a session is doing: ``waiting`` on an open request, ``busy`` in a turn or task,
    else ``idle``."""
    if requests:
        return "waiting"
    if turns > 0 or tasks:
        return "busy"
    return "idle"


def reopen_kind(row_status: AgentSessionStatus, records: Sequence[LogRecord]) -> ReopenKind | None:
    """Whether a session reopens after a restart, and why; None when it stays ended.

    A last ``close`` says it (its ``before``; ``idle`` stays ended). Otherwise (a crash) only
    the records after the last ``close`` count, and of them only the ones after the last
    reopen marker (the server's ``user.message``, or its ``error`` saying a reopen failed):
    a marker with no record after it but the server's means the restart was already handled
    (any other record, of any kind, is progress: read them all after the marker).
    Then a request with no decision, or a row ``waiting_permission``, is ``waiting``; a row
    ``running`` or a task with no end is ``busy``."""
    if records and records[-1].kind == "close":
        match records[-1].body.get("before"):
            case "waiting":
                return "waiting"
            case "busy":
                return "busy"
            case _:
                return None
    tail = _after_last_close(records)
    marker = next((i for i in range(len(tail) - 1, -1, -1) if _reopen_marker(tail[i])), None)
    if marker is not None:
        tail = tail[marker + 1 :]
        if all(r.by == "server" for r in tail):
            return None
    if row_status == AgentSessionStatus.WAITING_PERMISSION or open_requests(tail):
        return "waiting"
    if row_status == AgentSessionStatus.RUNNING or _open_tasks(tail):
        return "busy"
    return None


def last_reopen_marker(records: Sequence[LogRecord]) -> LogRecord | None:
    """The reopen marker ``reopen_kind`` reads from: the last one after the last ``close``;
    None when there is none or the records end on a ``close``. Every record after it counts,
    of any kind: one not ``by: server`` is progress."""
    if records and records[-1].kind == "close":
        return None
    return next((r for r in reversed(_after_last_close(records)) if _reopen_marker(r)), None)


def lost_call(records: Sequence[LogRecord]) -> LogRecord | None:
    """The last ``tool.call`` with no ``tool.result``, else None."""
    answered = {r.body.get("tool_use_id") for r in records if r.kind == "tool.result"}
    return next(
        (
            r
            for r in reversed(records)
            if r.kind == "tool.call" and r.body.get("tool_use_id") not in answered
        ),
        None,
    )


def went_down_message(
    kind: ReopenKind, at: datetime, *, lost: LogRecord | None, waiting_on: LogRecord | None
) -> str:
    """The message hub web sends a reopened session (AC-14, AC-15): when it went down, in the
    local time zone, then the command it lost (busy) or the request to ask again (waiting),
    each on one line and cut to ``MAX_WENT_DOWN_DETAIL_CHARS``."""
    went_down = f"hub web went down at {at.astimezone():%H:%M}"
    if kind == "waiting":
        summary = _body_text(waiting_on, "summary") or _body_text(waiting_on, "tool") or "none"
        return f"{went_down}; you were waiting for the owner on {summary}; ask it again"
    return f"{went_down}; the running command {_lost_command(lost)} was lost; carry on from there"


def _lost_command(lost: LogRecord | None) -> str:
    """The lost call's command (Bash) or tool name, on one line; ``none`` with no lost call."""
    if lost is None:
        return "none"
    tool_input = lost.body.get("input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if lost.body.get("name") == "Bash" and isinstance(command, str) and command.strip():
        return _one_line(command)
    return _body_text(lost, "name") or "none"


def _body_text(record: LogRecord | None, key: str) -> str:
    value = record.body.get(key) if record is not None else None
    return _one_line(value) if isinstance(value, str) else ""


def _one_line(text: str) -> str:
    """``text`` on one line, cut to ``MAX_WENT_DOWN_DETAIL_CHARS`` ending in ``…``."""
    line = " ".join(part.strip() for part in text.splitlines() if part.strip())
    if len(line) <= MAX_WENT_DOWN_DETAIL_CHARS:
        return line
    return line[: MAX_WENT_DOWN_DETAIL_CHARS - 1] + "…"


def _reopen_marker(record: LogRecord) -> bool:
    """A record a reopen by the server leaves: its message, or the ``error`` saying why not."""
    if record.by != "server":
        return False
    if record.kind == "user.message":
        return True
    message = record.body.get("message")
    return record.kind == "error" and isinstance(message, str) and message.startswith(REOPEN_FAILED)


def _after_last_close(records: Sequence[LogRecord]) -> Sequence[LogRecord]:
    closes = [i for i, r in enumerate(records) if r.kind == "close"]
    return records[closes[-1] + 1 :] if closes else records


def _last_run(records: Sequence[LogRecord]) -> Sequence[LogRecord]:
    """The records since the ``close`` before the last run, without a ``close`` ending it."""
    end = len(records) - 1 if records and records[-1].kind == "close" else len(records)
    start = next((i + 1 for i in range(end - 1, -1, -1) if records[i].kind == "close"), 0)
    return records[start:end]


def _unanswered(records: Sequence[LogRecord]) -> LogRecord | None:
    """The last request no one answered: no decision, or one by the server as it went down."""
    answered = {
        r.body.get("request_id")
        for r in records
        if r.kind == "permission.decision" and r.by != "server"
    }
    return next(
        (
            r
            for r in reversed(records)
            if r.kind == "permission.request" and r.body.get("request_id") not in answered
        ),
        None,
    )


def open_requests(records: Sequence[LogRecord]) -> tuple[str, ...]:
    """The ids of the requests with no decision, in order."""
    decided = {r.body.get("request_id") for r in records if r.kind == "permission.decision"}
    return tuple(
        request_id
        for r in records
        if r.kind == "permission.request"
        and isinstance(request_id := r.body.get("request_id"), str)
        and request_id not in decided
    )


def _open_tasks(records: Sequence[LogRecord]) -> bool:
    running: set[object] = set()
    for record in records:
        if record.kind != "task":
            continue
        if record.body.get("status") == "running":
            running.add(record.body.get("task_id"))
        else:
            running.discard(record.body.get("task_id"))
    return bool(running)
