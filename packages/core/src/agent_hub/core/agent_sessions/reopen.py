"""Sessions that reopen after ``hub web`` restarts (ADR 0071): what each one was doing."""

from collections.abc import Sequence
from typing import Literal

from agent_hub.core.agent_sessions.agent_session import AgentSessionStatus
from agent_hub.core.agent_sessions.records import Before, LogRecord

type ReopenKind = Literal["waiting", "busy"]
"""Why a session reopens: ``waiting`` for the owner on a request, or ``busy`` at work."""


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

    A last ``close`` says it (its ``before``; ``idle`` stays ended). Only the records after
    the last ``close`` count: a reopen's ``user.message`` or ``error`` by the server among
    them means the restart was already handled. Otherwise (a crash) a request with no
    decision, or a row ``waiting_permission``, is ``waiting``; a row ``running`` or a task
    with no end is ``busy``."""
    if records and records[-1].kind == "close":
        match records[-1].body.get("before"):
            case "waiting":
                return "waiting"
            case "busy":
                return "busy"
            case _:
                return None
    tail = _after_last_close(records)
    if any(r.by == "server" and r.kind in ("user.message", "error") for r in tail):
        return None
    if row_status == AgentSessionStatus.WAITING_PERMISSION or _open_requests(tail):
        return "waiting"
    if row_status == AgentSessionStatus.RUNNING or _open_tasks(tail):
        return "busy"
    return None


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


def _after_last_close(records: Sequence[LogRecord]) -> Sequence[LogRecord]:
    closes = [i for i, r in enumerate(records) if r.kind == "close"]
    return records[closes[-1] + 1 :] if closes else records


def _open_requests(records: Sequence[LogRecord]) -> bool:
    decided = {r.body.get("request_id") for r in records if r.kind == "permission.decision"}
    return any(
        r.kind == "permission.request" and r.body.get("request_id") not in decided for r in records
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
