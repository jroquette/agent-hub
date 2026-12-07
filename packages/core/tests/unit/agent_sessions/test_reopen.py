from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from pydantic import JsonValue

from agent_hub.core.agent_sessions.agent_session import AgentSessionStatus, PermissionDecision
from agent_hub.core.agent_sessions.driver import PermissionRequest, TextBlock
from agent_hub.core.agent_sessions.errors import SessionTerminalError
from agent_hub.core.agent_sessions.records import Before, LogRecord, RecordBy, RecordKind
from agent_hub.core.agent_sessions.reopen import before_of, lost_call, reopen_kind
from agent_hub.core.testing.agent_session_rig import Rig
from agent_hub.core.testing.session_driver_fakes import Hold

type MakeRig = Callable[..., Rig]

ASK = PermissionRequest(request_id="req-1", tool="Bash", input={"command": "ls"})
AT = datetime(2026, 12, 6, 17, 39, tzinfo=UTC)
ENDED = AgentSessionStatus.ENDED
RUNNING = AgentSessionStatus.RUNNING

type Entry = tuple[RecordKind, RecordBy, dict[str, JsonValue]]


def _log(*entries: Entry) -> tuple[LogRecord, ...]:
    return tuple(
        LogRecord(seq=seq, at=AT, kind=kind, by=by, body=body)
        for seq, (kind, by, body) in enumerate(entries, start=1)
    )


def _ask(request_id: str) -> Entry:
    return ("permission.request", "driver", {"request_id": request_id, "tool": "Bash"})


def _decide(request_id: str, by: RecordBy = "web") -> Entry:
    return ("permission.decision", by, {"request_id": request_id, "decision": "allow"})


def _task(status: str) -> Entry:
    return ("task", "driver", {"task_id": "task-1", "status": status})


def _call(tool_use_id: str) -> Entry:
    return ("tool.call", "driver", {"tool_use_id": tool_use_id, "name": "Bash", "input": {}})


def _result(tool_use_id: str) -> Entry:
    return ("tool.result", "driver", {"tool_use_id": tool_use_id, "content": "ok"})


def _close(before: Before) -> Entry:
    return ("close", "server", {"reason": "server_stopped", "before": before})


def _message(by: RecordBy) -> Entry:
    return ("user.message", by, {"text": "go on"})


type BeforeCase = tuple[bool, int, bool, Before]


@pytest.mark.parametrize(
    "case",
    [
        (True, 1, False, "waiting"),
        (False, 1, False, "busy"),
        (False, 0, True, "busy"),
        (False, 0, False, "idle"),
    ],
    ids=["request-open", "turn-running", "task-running", "nothing"],
)
def test_before_is_waiting_when_request_open(case: BeforeCase) -> None:
    requests, turns, tasks, expected = case

    assert before_of(requests=requests, turns=turns, tasks=tasks) == expected


def _close_body(rig: Rig, session_id: str) -> dict[str, JsonValue]:
    return next(r.body for r in rig.records(session_id) if r.kind == "close")


@pytest.mark.anyio
async def test_close_record_says_before_when_clean_stop(make_rig: MakeRig) -> None:
    rig = make_rig(
        replies={
            "Ask first.": (ASK, TextBlock(block=0, text="done")),
            "Work.": (TextBlock(block=0, text="working"), Hold()),
        }
    )
    waiting = await rig.create("Ask first.")
    await rig.until_status(waiting.id, "waiting_permission")
    busy = await rig.create("Work.")
    await rig.until(lambda: "text" in rig.kinds(busy.id))
    idle = await rig.create()

    await rig.control.shutdown()

    assert [_close_body(rig, s.id) for s in (waiting, busy, idle)] == [
        {"reason": "server_stopped", "before": "waiting"},
        {"reason": "server_stopped", "before": "busy"},
        {"reason": "server_stopped", "before": "idle"},
    ]


@pytest.mark.anyio
async def test_closes_open_request_by_server_when_clean_stop(make_rig: MakeRig) -> None:
    rig = make_rig(replies={"Ask first.": (ASK, TextBlock(block=0, text="done"))})
    waiting = await rig.create("Ask first.")
    await rig.until_status(waiting.id, "waiting_permission")

    await rig.control.shutdown()

    decisions = [(r.by, r.body) for r in rig.records(waiting.id) if r.kind == "permission.decision"]
    assert decisions == [
        ("server", {"request_id": "req-1", "decision": "deny", "message": "hub web went down"})
    ]
    with pytest.raises(SessionTerminalError):
        await rig.control.answer(waiting.id, "req-1", PermissionDecision(decision="allow"))


def test_kind_is_waiting_when_request_has_no_decision() -> None:
    records = _log(_message("web"), _ask("req-1"), _decide("req-1"), _ask("req-2"))

    assert reopen_kind(AgentSessionStatus.IDLE, records) == "waiting"


def test_kind_is_busy_when_row_running() -> None:
    records = _log(_message("web"), _ask("req-1"), _decide("req-1"))

    assert reopen_kind(RUNNING, records) == "busy"


def test_kind_is_busy_when_task_has_no_end() -> None:
    started = _log(_message("web"), _task("running"))
    finished = _log(_message("web"), _task("running"), _task("completed"))

    assert (
        reopen_kind(AgentSessionStatus.IDLE, started),
        reopen_kind(AgentSessionStatus.IDLE, finished),
    ) == ("busy", None)


@pytest.mark.parametrize("before", ["waiting", "busy", "idle"])
def test_idle_stays_ended_when_close_says_idle(before: Before) -> None:
    records = _log(_message("web"), _ask("req-1"), _decide("req-1", "server"), _close(before))

    assert reopen_kind(ENDED, records) == (None if before == "idle" else before)


@pytest.mark.parametrize(
    "after",
    [_message("server"), ("error", "server", {"message": "hub web could not reopen"})],
    ids=["reopen-message", "error"],
)
def test_after_reopen_message_not_candidate_when_restarted_again(after: Entry) -> None:
    records = _log(_message("web"), _task("running"), _close("busy"), after)

    assert (reopen_kind(RUNNING, records), reopen_kind(ENDED, records)) == (None, None)


def test_kind_is_busy_when_owner_message_reopened_after_close() -> None:
    records = _log(_message("web"), _task("running"), _close("idle"), _message("web"))

    assert (reopen_kind(RUNNING, records), reopen_kind(AgentSessionStatus.IDLE, records)) == (
        "busy",
        None,
    )


def test_lost_call_is_last_when_call_has_no_result() -> None:
    records = _log(_call("t-1"), _call("t-2"), _result("t-1"), _call("t-3"), _result("t-3"))

    lost = lost_call(records)

    assert lost is not None
    assert lost.body["tool_use_id"] == "t-2"


def test_lost_call_is_none_when_every_call_has_result() -> None:
    records = _log(_call("t-1"), _result("t-1"), _call("t-2"), _result("t-2"))

    assert lost_call(records) is None
