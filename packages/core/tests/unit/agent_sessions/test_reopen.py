import time
from collections.abc import Callable, Collection, Iterator, Sequence
from datetime import UTC, datetime

import pytest
from pydantic import JsonValue

from agent_hub.core.agent_sessions.agent_session import (
    AgentSession,
    AgentSessionStatus,
    EndReason,
    PermissionDecision,
    SendMessage,
)
from agent_hub.core.agent_sessions.driver import PastSession, PermissionRequest, TextBlock
from agent_hub.core.agent_sessions.errors import SessionTerminalError, UnknownPermissionError
from agent_hub.core.agent_sessions.limits import SessionLimits
from agent_hub.core.agent_sessions.records import Before, LogRecord, RecordBy, RecordKind
from agent_hub.core.agent_sessions.reopen import (
    before_of,
    lost_call,
    reopen_kind,
    went_down_message,
)
from agent_hub.core.testing.agent_session_rig import HUB_PATH, Rig
from agent_hub.core.testing.agent_session_store_fakes import InMemoryAgentSessionStore
from agent_hub.core.testing.read_model_builders import CLAUDE_SESSION_ID, an_agent_session
from agent_hub.core.testing.session_driver_fakes import Hold, InMemorySessionDriver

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
    [
        _message("server"),
        ("error", "server", {"message": "hub web could not reopen this session: its start failed"}),
    ],
    ids=["reopen-message", "error"],
)
def test_after_reopen_message_not_candidate_when_restarted_again(after: Entry) -> None:
    records = _log(_message("web"), _task("running"), _close("busy"), after)

    assert (reopen_kind(RUNNING, records), reopen_kind(ENDED, records)) == (None, None)


def test_kind_is_busy_when_crash_again_after_reopen_and_more_work() -> None:
    records = _log(_message("web"), _task("running"), _message("server"), _call("t-1"))

    assert reopen_kind(RUNNING, records) == "busy"


def test_kind_is_busy_when_owner_message_after_reopen_error() -> None:
    failed = ("error", "server", {"message": "hub web could not reopen this session: why"})
    records = _log(_message("web"), _close("busy"), failed, _message("web"))

    assert reopen_kind(RUNNING, records) == "busy"


def test_kind_is_busy_when_claude_exit_error_in_run() -> None:
    exited = ("error", "server", {"message": "claude exited with code 1"})
    records = _log(_message("web"), exited, _message("web"), _call("t-1"))
    last_error = _log(_message("web"), _call("t-1"), exited)

    assert (reopen_kind(RUNNING, records), reopen_kind(RUNNING, last_error)) == ("busy", "busy")


def test_kind_is_none_when_only_server_records_after_reopen_message() -> None:
    records = _log(_message("web"), _task("running"), _message("server"), _decide("r", "server"))

    assert reopen_kind(RUNNING, records) is None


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


class _NoDecisionStore(InMemoryAgentSessionStore):
    def append(self, agent_session_id: str, records: Sequence[LogRecord]) -> None:
        if agent_session_id == "s-bad" and any(r.kind == "permission.decision" for r in records):
            msg = "the disk is full"
            raise OSError(msg)
        super().append(agent_session_id, records)


@pytest.mark.anyio
async def test_says_requests_not_closed_when_reopen_decision_write_fails(
    make_rig: MakeRig,
) -> None:
    store = _NoDecisionStore()
    _stored(store, "s-bad", WAITING, _message("web"), _ask("req-1"))
    _stored(store, "s-ok", WAITING, _message("web"), _ask("req-1"))
    rig = make_rig(store=store)

    candidates = await rig.control.reopen_candidates()

    last = InMemoryAgentSessionStore.records(store, "s-bad", limit=100)[-1]
    assert [c.session.id for c in candidates] == ["s-ok"]
    assert (last.kind, last.by, last.body) == (
        "error",
        "server",
        {"message": "hub web could not reopen this session: its open requests could not be closed"},
    )


def _ended(store: InMemoryAgentSessionStore, session_id: str, reason: EndReason) -> None:
    store.update(
        session_id, status=ENDED, end_reason=reason, ended_at=CRASHED_AT, updated_at=CRASHED_AT
    )


@pytest.mark.anyio
async def test_reopen_reads_tail_only_when_stopped_row_has_no_close(make_rig: MakeRig) -> None:
    store = _CountingStore()
    texts: list[Entry] = [("text", "driver", {}) for _ in range(25)]
    _stored(store, "s-quiet", RUNNING, _message("web"), _task("running"), *texts)
    _ended(store, "s-quiet", EndReason.SERVER_STOPPED)
    rig = make_rig(store=store)

    candidates = await rig.control.reopen_candidates()

    assert (candidates, store.reads) == ((), {"s-quiet": [0]})


@pytest.mark.anyio
async def test_reopen_reads_newest_ended_rows_only_when_many_ended(make_rig: MakeRig) -> None:
    store = InMemoryAgentSessionStore()
    early = datetime(2026, 1, 1, tzinfo=UTC)
    store.create(an_agent_session(id="s-old", status=RUNNING, last_seq=0, created_at=early))
    store.append("s-old", _log(_message("web"), _task("running"), _close("busy")))
    _ended(store, "s-old", EndReason.SERVER_STOPPED)
    for n in range(1000):
        store.create(an_agent_session(id=f"s-{n:04}", status=RUNNING, last_seq=0))
        _ended(store, f"s-{n:04}", EndReason.CLOSED)
    rig = make_rig(store=store)

    candidates = await rig.control.reopen_candidates()

    assert candidates == ()


FULL_LOG = 50_000
READ_PAGE = 1000


class _CountingStore(InMemoryAgentSessionStore):
    """Counts, per session, the ``records`` calls and the records they return."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: dict[str, list[int]] = {}

    def records(
        self,
        agent_session_id: str,
        *,
        after: int = 0,
        limit: int = 200,
        kinds: Collection[RecordKind] | None = None,
    ) -> tuple[LogRecord, ...]:
        page = super().records(agent_session_id, after=after, limit=limit, kinds=kinds)
        self.reads.setdefault(agent_session_id, []).append(len(page))
        return page


@pytest.mark.anyio
async def test_reads_candidates_within_budget_when_logs_full(make_rig: MakeRig) -> None:
    pairs = [entry for n in range(FULL_LOG // 2) for entry in (_call(f"t-{n}"), _result(f"t-{n}"))]
    records = _log(*pairs[:-1], _ask("req-1"))
    store = _CountingStore()
    for n in range(4):
        store.create(an_agent_session(id=f"s-{n}", status=RUNNING, last_seq=0))
        store.append(f"s-{n}", records)
    rig = make_rig(store=store)

    candidates = await rig.control.reopen_candidates()

    assert [(c.session.id, c.kind) for c in candidates] == [
        (f"s-{n}", "waiting") for n in (3, 2, 1, 0)
    ]
    assert {i: (len(reads), sum(reads)) for i, reads in store.reads.items()} == {
        f"s-{n}": (FULL_LOG // READ_PAGE + 1, FULL_LOG + 1) for n in range(4)
    }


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


CONVERSATION = PastSession(
    session_id=CLAUDE_SESSION_ID, title="Run the tests", last_activity=CRASHED_AT, cwd=HUB_PATH
)
REOPEN_ASK = PermissionRequest(request_id="req-2", tool="Bash", input={"command": "ls"})


async def _restart(rig: Rig) -> tuple[AgentSession, ...]:
    """What hub web does as it starts again: read the candidates, end what a crash left
    unfinished, then reopen them."""
    candidates = await rig.control.reopen_candidates()
    rig.store.end_unfinished(rig.clock(), EndReason.SERVER_STOPPED)
    return await rig.control.reopen_after_restart(candidates)


def _server_messages(rig: Rig, session_id: str) -> list[object]:
    return [
        r.body.get("text")
        for r in rig.records(session_id)
        if r.kind == "user.message" and r.by == "server"
    ]


@pytest.mark.anyio
@pytest.mark.usefixtures("tokyo_time")
async def test_sends_lost_command_message_when_reopen_after_crash(make_rig: MakeRig) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-run", RUNNING, _message("web"), _call("t-1"), ("text", "driver", {}))
    rig = make_rig(store=store, past_sessions=(CONVERSATION,))

    reopened = await _restart(rig)

    message = "hub web went down at 02:41; the running command Bash was lost; carry on from there"
    assert [s.id for s in reopened] == ["s-run"]
    assert _server_messages(rig, "s-run") == [message]
    assert [c.args[0] for c in rig.driver.calls if c.method == "send"] == [message]


@pytest.mark.anyio
async def test_reopen_reasks_when_waiting_at_crash(make_rig: MakeRig) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-wait", WAITING, _message("web"), _ask("req-1"))
    driver = InMemorySessionDriver(
        turns=[(REOPEN_ASK, TextBlock(block=0, text="done"))], past_sessions=(CONVERSATION,)
    )
    rig = make_rig(store=store, driver=driver)

    await _restart(rig)
    await rig.until_status("s-wait", "waiting_permission")

    requests = [
        r.body["request_id"] for r in rig.records("s-wait") if r.kind == "permission.request"
    ]
    assert requests == ["req-1", "req-2"]
    assert _decisions(store, "s-wait") == [
        ("server", {"request_id": "req-1", "decision": "deny", "message": "hub web went down"})
    ]
    with pytest.raises(UnknownPermissionError):
        await rig.control.answer("s-wait", "req-1", PermissionDecision(decision="allow"))
    assert len(_decisions(store, "s-wait")) == 1
    assert rig.store.get("s-wait").status == WAITING


@pytest.mark.anyio
async def test_reopen_after_crash_says_why_when_conversation_missing(make_rig: MakeRig) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-run", RUNNING, _message("web"), _task("running"))
    _stored(store, "s-no-id", RUNNING, _message("web"), _task("running"))
    store.update("s-no-id", claude_session_id=None)
    rig = make_rig(store=store)

    reopened = await _restart(rig)

    errors = {
        i: [(r.by, r.body) for r in rig.records(i) if r.kind == "error"]
        for i in ("s-run", "s-no-id")
    }
    assert reopened == ()
    assert errors == {
        "s-run": [
            (
                "server",
                {
                    "message": "hub web could not reopen this session:"
                    " Claude no longer has its conversation"
                },
            )
        ],
        "s-no-id": [
            (
                "server",
                {
                    "message": "hub web could not reopen this session:"
                    " the session is not a local ended one"
                },
            )
        ],
    }
    assert {rig.store.get(i).status for i in ("s-run", "s-no-id")} == {ENDED}


@pytest.mark.anyio
async def test_reopens_waiting_first_when_over_sessions_max(make_rig: MakeRig) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-busy", RUNNING, _message("web"), _task("running"))
    _stored(store, "s-wait", WAITING, _message("web"), _ask("req-1"))
    driver = InMemorySessionDriver(turns=[(Hold(),)], past_sessions=(CONVERSATION,))
    rig = make_rig(store=store, driver=driver, limits=SessionLimits(sessions_max=1))

    reopened = await _restart(rig)

    last = rig.records("s-busy")[-1]
    assert [s.id for s in reopened] == ["s-wait"]
    assert (rig.store.get("s-busy").status, last.kind, last.by, last.body) == (
        ENDED,
        "error",
        "server",
        {
            "message": "hub web could not reopen this session:"
            " at most 1 live agent sessions; close one to start another"
        },
    )


@pytest.mark.anyio
async def test_reopen_after_crash_sends_message_once_when_restarted_twice(
    make_rig: MakeRig,
) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-run", RUNNING, _message("web"), _task("running"))
    first = make_rig(store=store, past_sessions=(CONVERSATION,))
    await _restart(first)
    # The control writes the turn's ``result`` before the row's status: wait for the row to
    # settle (its turn over, it writes nothing more). It stays live, not stopped, while the
    # second control reads, as after a crash.
    await first.until_status("s-run", "idle")

    second = make_rig(store=store, past_sessions=(CONVERSATION,))
    candidates = await second.control.reopen_candidates()

    assert candidates == ()
    assert len(_server_messages(second, "s-run")) == 1


@pytest.mark.anyio
async def test_reopen_after_crash_again_when_work_went_on_after_reopen(
    make_rig: MakeRig,
) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-run", RUNNING, _message("web"), _task("running"))
    first = make_rig(store=store, past_sessions=(CONVERSATION,))
    await _restart(first)
    # The control writes the turn's ``result`` before the row's status: wait for the row to
    # settle (its turn over, it writes nothing more). It stays live, not stopped, while the
    # second control reads, as after a crash.
    await first.until_status("s-run", "idle")
    kind, by, body = _message("web")
    more = LogRecord(seq=store.get("s-run").last_seq + 1, at=AT, kind=kind, by=by, body=body)
    store.append("s-run", [more])
    store.update("s-run", status=RUNNING)

    second = make_rig(store=store, past_sessions=(CONVERSATION,))
    candidates = await second.control.reopen_candidates()

    assert [(c.session.id, c.kind) for c in candidates] == [("s-run", "busy")]


@pytest.mark.anyio
async def test_reopen_after_crash_sends_message_once_when_crashed_right_after_reopen(
    make_rig: MakeRig,
) -> None:
    # A first restart wrote the crash's ``close`` and its ``user.message`` (the reopen marker),
    # then hub web crashed again before anything else: the row is still ``running``.
    store = InMemoryAgentSessionStore()
    _stored(
        store,
        "s-run",
        RUNNING,
        _message("web"),
        _task("running"),
        _close("busy"),
        _message("server"),
    )
    rig = make_rig(store=store, past_sessions=(CONVERSATION,))

    candidates = await rig.control.reopen_candidates()
    rig.store.end_unfinished(rig.clock(), EndReason.SERVER_STOPPED)
    reopened = await rig.control.reopen_after_restart(candidates)

    assert (candidates, reopened) == ((), ())
    assert len(_server_messages(rig, "s-run")) == 1
    assert [c for c in rig.driver.calls if c.method == "send"] == []


@pytest.mark.anyio
async def test_reopen_returns_live_session_when_message_reopened_it_first(
    make_rig: MakeRig,
) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-run", RUNNING, _message("web"), _task("running"))
    rig = make_rig(store=store, past_sessions=(CONVERSATION,))
    candidates = await rig.control.reopen_candidates()
    store.end_unfinished(rig.clock(), EndReason.SERVER_STOPPED)

    await rig.control.send("s-run", SendMessage(text="Go on."))
    reopened = await rig.control.reopen_after_restart(candidates)

    assert [s.id for s in reopened] == ["s-run"]
    assert _server_messages(rig, "s-run") == []
    assert [c.args[0] for c in rig.driver.calls if c.method == "send"] == ["Go on."]


@pytest.mark.anyio
async def test_reopen_after_crash_when_restart_stopped_before_reopen(make_rig: MakeRig) -> None:
    store = InMemoryAgentSessionStore()
    _stored(store, "s-run", RUNNING, _message("web"), _call("t-1"))
    _stored(store, "s-wait", WAITING, _message("web"), _ask("req-1"))
    first = make_rig(store=store)
    await first.control.reopen_candidates()
    store.end_unfinished(first.clock(), EndReason.SERVER_STOPPED)

    second = make_rig(store=store, past_sessions=(CONVERSATION,))
    candidates = {c.session.id: c for c in await second.control.reopen_candidates()}
    reopened = await second.control.reopen_after_restart(tuple(candidates.values()))

    assert {i: (c.kind, c.at) for i, c in candidates.items()} == {
        "s-run": ("busy", CRASHED_AT),
        "s-wait": ("waiting", CRASHED_AT),
    }
    lost, waiting_on = candidates["s-run"].lost, candidates["s-wait"].waiting_on
    assert (lost and lost.body["tool_use_id"], waiting_on and waiting_on.body["request_id"]) == (
        "t-1",
        "req-1",
    )
    assert sorted(s.id for s in reopened) == ["s-run", "s-wait"]
    assert [len(_server_messages(second, i)) for i in ("s-run", "s-wait")] == [1, 1]


@pytest.mark.parametrize("kind", ["text", "thinking"])
@pytest.mark.anyio
async def test_reopen_after_crash_again_when_session_only_wrote_after_reopen(
    make_rig: MakeRig, kind: RecordKind
) -> None:
    store = InMemoryAgentSessionStore()
    progress: Entry = (kind, "driver", {"text": "on it"})
    _stored(store, "s-run", RUNNING, _task("running"), _close("busy"), _message("server"), progress)
    rig = make_rig(store=store)

    candidates = await rig.control.reopen_candidates()

    assert [(c.session.id, c.kind) for c in candidates] == [("s-run", "busy")]


CUT_AT = 200


@pytest.mark.parametrize(
    ("text", "shown"),
    [("a" * CUT_AT, "a" * CUT_AT), ("a" * (CUT_AT + 1), "a" * (CUT_AT - 1) + "…")],
    ids=["at-limit", "past-limit"],
)
@pytest.mark.usefixtures("tokyo_time")
def test_message_cuts_lost_command_when_longer_than_limit(text: str, shown: str) -> None:
    message = went_down_message("busy", AT, lost=_lost("Bash", {"command": text}), waiting_on=None)

    assert message == (
        f"hub web went down at 02:39; the running command {shown} was lost; carry on from there"
    )


@pytest.mark.parametrize(
    ("text", "shown"),
    [("a" * CUT_AT, "a" * CUT_AT), ("a" * (CUT_AT + 1), "a" * (CUT_AT - 1) + "…")],
    ids=["at-limit", "past-limit"],
)
@pytest.mark.usefixtures("tokyo_time")
def test_message_cuts_request_summary_when_longer_than_limit(text: str, shown: str) -> None:
    body: dict[str, JsonValue] = {"request_id": "req-1", "tool": "Bash", "summary": text}
    waiting_on = LogRecord(seq=2, at=AT, kind="permission.request", by="driver", body=body)

    message = went_down_message("waiting", AT, lost=None, waiting_on=waiting_on)

    assert message == (
        f"hub web went down at 02:39; you were waiting for the owner on {shown}; ask it again"
    )
