import time
from collections.abc import Callable, Collection, Iterator
from datetime import UTC, datetime

import pytest
from pydantic import JsonValue

from agent_hub.core.agent_sessions.agent_session import AgentSessionStatus, PermissionDecision
from agent_hub.core.agent_sessions.driver import PermissionRequest, TextBlock
from agent_hub.core.agent_sessions.errors import SessionTerminalError
from agent_hub.core.agent_sessions.records import Before, LogRecord, RecordBy, RecordKind
from agent_hub.core.agent_sessions.reopen import (
    before_of,
    lost_call,
    reopen_kind,
    went_down_message,
)
from agent_hub.core.testing.agent_session_rig import Rig
from agent_hub.core.testing.agent_session_store_fakes import InMemoryAgentSessionStore
from agent_hub.core.testing.read_model_builders import an_agent_session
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


WAITING = AgentSessionStatus.WAITING_PERMISSION
CRASHED_AT = datetime(2026, 12, 6, 17, 41, tzinfo=UTC)
UNREADABLE = "hub web could not reopen this session: its log could not be read"


def _stored(
    store: InMemoryAgentSessionStore, session_id: str, status: AgentSessionStatus, *entries: Entry
) -> None:
    store.create(an_agent_session(id=session_id, status=status, last_seq=0))
    records = _log(*entries)
    if records:
        last = records[-1].model_copy(update={"at": CRASHED_AT})
        store.append(session_id, (*records[:-1], last))


def _decisions(store: InMemoryAgentSessionStore, session_id: str) -> list[tuple[str, object]]:
    return [
        (r.by, r.body)
        for r in InMemoryAgentSessionStore.records(store, session_id, limit=100)
        if r.kind == "permission.decision"
    ]


@pytest.mark.anyio
async def test_reopen_after_crash_when_busy_or_waiting(make_rig: MakeRig) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-run", RUNNING, _message("web"), _call("t-1"), ("text", "driver", {}))
    _stored(store, "s-wait", WAITING, _message("web"), _ask("req-1"))
    _stored(store, "s-task", AgentSessionStatus.IDLE, _message("web"), _task("running"))
    rig = make_rig(store=store)

    candidates = {c.session.id: c for c in await rig.control.reopen_candidates()}

    assert {i: (c.kind, c.at) for i, c in candidates.items()} == {
        "s-run": ("busy", CRASHED_AT),
        "s-wait": ("waiting", CRASHED_AT),
        "s-task": ("busy", CRASHED_AT),
    }
    lost, waiting_on = candidates["s-run"].lost, candidates["s-wait"].waiting_on
    assert (lost and lost.body["tool_use_id"], waiting_on and waiting_on.body["request_id"]) == (
        "t-1",
        "req-1",
    )
    assert _decisions(store, "s-wait") == [
        ("server", {"request_id": "req-1", "decision": "deny", "message": "hub web went down"})
    ]


@pytest.mark.anyio
async def test_reopen_after_stop_when_close_says_busy_or_waiting(make_rig: MakeRig) -> None:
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
    await rig.create()
    await rig.control.shutdown()

    candidates = await rig.control.reopen_candidates()

    closes = {
        i: next(r.at for r in rig.records(i) if r.kind == "close") for i in (waiting.id, busy.id)
    }
    assert {(c.session.id, c.kind, c.at) for c in candidates} == {
        (waiting.id, "waiting", closes[waiting.id]),
        (busy.id, "busy", closes[busy.id]),
    }


@pytest.mark.anyio
async def test_keeps_idle_session_ended_when_reopen_after_crash(make_rig: MakeRig) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-idle", AgentSessionStatus.IDLE, _message("web"), _call("t-1"), _result("t-1"))
    rig = make_rig(store=store)

    candidates = await rig.control.reopen_candidates()

    assert (candidates, store.get("s-idle").last_seq) == ((), 3)


class _UnreadableStore(InMemoryAgentSessionStore):
    def records(
        self,
        agent_session_id: str,
        *,
        after: int = 0,
        limit: int = 200,
        kinds: Collection[RecordKind] | None = None,
    ) -> tuple[LogRecord, ...]:
        if agent_session_id == "s-bad":
            msg = "the log is corrupt"
            raise OSError(msg)
        return super().records(agent_session_id, after=after, limit=limit, kinds=kinds)


@pytest.mark.anyio
async def test_leaves_session_ended_when_unreadable_log(make_rig: MakeRig) -> None:
    store = _UnreadableStore()
    _stored(store, "s-bad", RUNNING, _message("web"), _task("running"))
    _stored(store, "s-ok", RUNNING, _message("web"), _task("running"))
    rig = make_rig(store=store)

    candidates = await rig.control.reopen_candidates()

    last = InMemoryAgentSessionStore.records(store, "s-bad", limit=100)[-1]
    assert [c.session.id for c in candidates] == ["s-ok"]
    assert (last.kind, last.by, last.body) == ("error", "server", {"message": UNREADABLE})


FULL_LOG = 50_000


@pytest.mark.anyio
async def test_reads_candidates_within_budget_when_logs_full(make_rig: MakeRig) -> None:
    pairs = [entry for n in range(FULL_LOG // 2) for entry in (_call(f"t-{n}"), _result(f"t-{n}"))]
    records = _log(*pairs[:-1], _ask("req-1"))
    store = InMemoryAgentSessionStore()
    for n in range(4):
        store.create(an_agent_session(id=f"s-{n}", status=RUNNING, last_seq=0))
        store.append(f"s-{n}", records)
    rig = make_rig(store=store)

    started = time.process_time()
    candidates = await rig.control.reopen_candidates()
    spent = time.process_time() - started

    assert [c.kind for c in candidates] == ["waiting"] * 4
    assert spent <= 2.0


@pytest.fixture
def tokyo_time(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The process's local time is UTC+9 (a POSIX TZ, no tz database needed)."""
    monkeypatch.setenv("TZ", "JST-9")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _lost(name: str, tool_input: dict[str, JsonValue]) -> LogRecord:
    body: dict[str, JsonValue] = {"tool_use_id": "t-1", "name": name, "input": tool_input}
    return LogRecord(seq=1, at=AT, kind="tool.call", by="driver", body=body)


@pytest.mark.parametrize(
    ("lost", "shown"),
    [
        (_lost("Bash", {"command": "make check"}), "make check"),
        (_lost("Bash", {"command": "cd app\nmake check"}), "cd app make check"),
        (_lost("Read", {"file_path": "docs/a.md"}), "Read"),
    ],
)
@pytest.mark.usefixtures("tokyo_time")
def test_message_names_lost_command_when_busy(lost: LogRecord, shown: str) -> None:
    message = went_down_message("busy", AT, lost=lost, waiting_on=None)

    assert message == (
        f"hub web went down at 02:39; the running command {shown} was lost; carry on from there"
    )


@pytest.mark.usefixtures("tokyo_time")
def test_message_says_none_when_no_lost_call() -> None:
    message = went_down_message("busy", AT, lost=None, waiting_on=None)

    assert message == (
        "hub web went down at 02:39; the running command none was lost; carry on from there"
    )


@pytest.mark.usefixtures("tokyo_time")
def test_message_asks_again_when_waiting() -> None:
    body: dict[str, JsonValue] = {
        "request_id": "req-1",
        "tool": "Bash",
        "request_kind": "tool",
        "summary": "rm -rf build\nmake",
    }
    waiting_on = LogRecord(seq=2, at=AT, kind="permission.request", by="driver", body=body)

    lost = _lost("Bash", {"command": "rm"})

    message = went_down_message("waiting", AT, lost=lost, waiting_on=waiting_on)

    assert message == (
        "hub web went down at 02:39; you were waiting for the owner on rm -rf build make;"
        " ask it again"
    )
