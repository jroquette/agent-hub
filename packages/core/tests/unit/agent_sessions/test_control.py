import asyncio
import base64
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Unpack

import pytest
from pydantic import JsonValue

from agent_hub.core.agent_sessions import control as control_module
from agent_hub.core.agent_sessions.agent_session import (
    AgentSession,
    AgentSessionStatus,
    ChangedFile,
    CreateAgentSession,
    EndReason,
    PermissionDecision,
    SendMessage,
    SessionSettings,
)
from agent_hub.core.agent_sessions.control import (
    TITLE_POLL,
    AgentSessionCommands,
    AgentSessionControl,
)
from agent_hub.core.agent_sessions.diff import OFF_LOOP_BYTES, edit_diff
from agent_hub.core.agent_sessions.driver import (
    Allow,
    Deny,
    DriverCapabilities,
    DriverEvent,
    DriverFile,
    DriverHandle,
    DriverImage,
    PastSession,
    PermissionClosed,
    PermissionRequest,
    PermissionSuggestion,
    StartSpec,
    TaskEvent,
    TextBlock,
    Thinking,
    ToolCall,
    ToolResult,
    TurnResult,
)
from agent_hub.core.agent_sessions.errors import (
    AgentSessionNotFoundError,
    InvalidDecisionError,
    InvalidMessageFileError,
    InvalidScreenshotError,
    InvalidWorkdirError,
    LimitedSession,
    LiveLimitError,
    LogFullError,
    MessageTooLargeError,
    PermissionAnsweredError,
    ScreenshotTooLargeError,
    SessionLiveError,
    SessionsUnavailableError,
    SessionTerminalError,
    UnknownPermissionError,
    UnknownResumeError,
)
from agent_hub.core.agent_sessions.limits import KIB, SessionLimits
from agent_hub.core.agent_sessions.permission_policy import CLOSED_MESSAGE, TIMEOUT_MESSAGE
from agent_hub.core.agent_sessions.records import LogRecord, StatusFrame, StreamPosition
from agent_hub.core.agent_sessions.screenshot import MAX_SCREENSHOT_BYTES
from agent_hub.core.agent_sessions.store import AgentSessionFields
from agent_hub.core.agent_sessions.workdirs import ResolvedWorkdir, WorkdirListing
from agent_hub.core.readmodels.event_read_models import FoldedEventReadModels
from agent_hub.core.testing.agent_session_rig import HUB_PATH, START, WEB_URL, Rig
from agent_hub.core.testing.agent_session_store_fakes import InMemoryAgentSessionStore
from agent_hub.core.testing.builders import a_png_bytes
from agent_hub.core.testing.fakes import InMemoryEventStore
from agent_hub.core.testing.read_model_builders import WORKDIR_ID, a_permission_request, a_workdir
from agent_hub.core.testing.session_driver_fakes import (
    BackgroundRequest,
    Hold,
    InMemorySessionDriver,
    Turn,
)
from agent_hub.core.testing.session_scenarios import a_session_events

type MakeRig = Callable[..., Rig]

pytestmark = pytest.mark.anyio

PAST = PastSession(
    session_id="11111111-2222-4333-8444-555555555555",
    title="Fix the flaky test",
    last_activity=START - timedelta(days=1),
    cwd=HUB_PATH,
)
GITHUB_TOKEN = "ghp_" + "Ab1" * 12


def _start_spec(driver: InMemorySessionDriver, number: int = 0) -> StartSpec:
    starts = [call.args[0] for call in driver.calls if call.method == "start"]
    spec = starts[number]
    assert isinstance(spec, StartSpec)
    return spec


async def test_implements_agent_session_commands_when_built(make_rig: MakeRig) -> None:
    control: AgentSessionCommands = make_rig().control

    assert isinstance(control, AgentSessionControl)


async def test_logs_message_then_init_when_created_with_prompt(make_rig: MakeRig) -> None:
    rig = make_rig()

    created = await rig.create("Say hello.", mode="plan", model="sonnet")
    ended_turn = await rig.until_status(created.id, "idle")

    assert created.status == AgentSessionStatus.RUNNING
    assert rig.kinds(created.id) == ["user.message", "init", "text", "result"]
    assert [record.seq for record in rig.records(created.id)] == [1, 2, 3, 4]
    assert rig.records(created.id)[0].by == "web"
    spec = _start_spec(rig.driver)
    assert (spec.cwd, spec.mode, spec.model) == (HUB_PATH, "plan", "sonnet")
    assert spec.environment_extra == {"AGENT_HUB_WEB_URL": WEB_URL}
    assert spec.session_id is not None
    assert ended_turn.claude_session_id == spec.session_id
    assert ended_turn.cost_usd is not None
    assert ended_turn.usage is not None
    assert ended_turn.title == "Say hello."
    assert ended_turn.last_seq == 4


async def test_takes_claude_title_when_turn_ends_and_session_named(make_rig: MakeRig) -> None:
    asked: list[tuple[str, str]] = []

    def session_title(cwd: str, claude_session_id: str) -> str | None:
        asked.append((cwd, claude_session_id))
        return "Greeting the user"

    rig = make_rig(session_title=session_title)

    created = await rig.create("claude, could you please say hello to me?")
    ended_turn = await rig.until_status(created.id, "idle")

    assert created.title == "claude, could you please say hello to me?"
    assert ended_turn.title == "Greeting the user"
    assert asked == [(HUB_PATH, ended_turn.claude_session_id)]


async def test_keeps_prompt_title_when_claude_title_missing_or_failing(make_rig: MakeRig) -> None:
    def failing(_cwd: str, _claude_session_id: str) -> str | None:
        raise RuntimeError("unreadable")

    untitled = make_rig(session_title=lambda _cwd, _claude_session_id: None)
    broken = make_rig(session_title=failing)

    first = await untitled.create("Say hello.")
    second = await broken.create("Say hello.")

    assert (await untitled.until_status(first.id, "idle")).title == "Say hello."
    assert (await broken.until_status(second.id, "idle")).title == "Say hello."


async def test_takes_claude_title_while_first_turn_runs_when_swept(make_rig: MakeRig) -> None:
    asked: list[str] = []

    def session_title(_cwd: str, claude_session_id: str) -> str | None:
        asked.append(claude_session_id)
        return "Greeting the user"

    rig = make_rig(
        replies={"Work.": (TextBlock(block=0, text="working"), Hold())},
        session_title=session_title,
    )
    working = await rig.create("Work.")
    await rig.until(lambda: "text" in rig.kinds(working.id))

    await rig.control.sweep(rig.clock(), purge=False)
    await rig.control.sweep(rig.clock.advance(1), purge=False)

    named = rig.store.get(working.id)
    assert (named.status, named.title) == (AgentSessionStatus.RUNNING, "Greeting the user")
    assert asked == [named.claude_session_id]


async def test_checks_unnamed_live_session_once_per_poll_when_swept(make_rig: MakeRig) -> None:
    asked: list[str] = []

    def session_title(_cwd: str, claude_session_id: str) -> str | None:
        asked.append(claude_session_id)
        return None

    rig = make_rig(session_title=session_title)
    idle = await rig.create()

    await rig.control.sweep(rig.clock(), purge=False)
    await rig.control.sweep(rig.clock.advance(1), purge=False)
    await rig.control.sweep(rig.clock.advance(TITLE_POLL.total_seconds()), purge=False)

    assert len(asked) == 2
    assert rig.store.get(idle.id).title is None


async def test_takes_claude_title_when_stopped_during_first_turn(make_rig: MakeRig) -> None:
    rig = make_rig(
        replies={"Work.": (TextBlock(block=0, text="working"), Hold())},
        session_title=lambda _cwd, _claude_session_id: "Greeting the user",
    )
    working = await rig.create("Work.")
    await rig.until(lambda: "text" in rig.kinds(working.id))

    await rig.control.shutdown()

    stopped = rig.store.get(working.id)
    assert (stopped.end_reason, stopped.title) == (EndReason.SERVER_STOPPED, "Greeting the user")


async def test_names_stored_sessions_ended_unnamed_when_first_swept(make_rig: MakeRig) -> None:
    before = make_rig(replies={"Work.": (TextBlock(block=0, text="working"), Hold())})
    working = await before.create("Work.")
    await before.until(lambda: "text" in before.kinds(working.id))
    await before.control.shutdown()
    assert before.store.get(working.id).title == "Work."
    rig = make_rig(
        store=before.store, session_title=lambda _cwd, _claude_session_id: "Greeting the user"
    )

    await rig.control.sweep(rig.clock(), purge=False)

    assert rig.store.get(working.id).title == "Greeting the user"


async def test_starts_idle_without_init_when_created_without_prompt(make_rig: MakeRig) -> None:
    rig = make_rig()

    created = await rig.create()

    assert created.status == AgentSessionStatus.IDLE
    assert rig.kinds(created.id) == []
    assert [call.method for call in rig.driver.calls] == ["capabilities", "start"]


async def test_refuses_third_when_limit_two_and_both_running(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(sessions_max=2), replies={"Work.": (Hold(),)})
    first = await rig.create("Work.")
    await rig.create("Work.")

    with pytest.raises(LiveLimitError) as refused:
        await rig.create()
    await rig.control.close(first.id)
    third = await rig.create()

    assert refused.value.limit == 2
    assert third.status == AgentSessionStatus.IDLE


async def test_starts_every_session_when_no_limit(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(sessions_max=0), replies={"Work.": (Hold(),)})
    idle = await rig.create()
    busy = [await rig.create("Work.") for _ in range(3)]

    extra = await rig.create()

    assert extra.status == AgentSessionStatus.IDLE
    assert (await rig.control.snapshot(idle.id)).status == AgentSessionStatus.IDLE
    snapshots = [await rig.control.snapshot(s.id) for s in busy]
    assert all(s.ended_at is None for s in snapshots)


async def test_refuses_no_start_when_no_limit_and_every_session_running(
    make_rig: MakeRig,
) -> None:
    rig = make_rig(limits=SessionLimits(sessions_max=0), replies={"Work.": (Hold(),)})
    busy = [await rig.create("Work.") for _ in range(17)]

    extra = await rig.create()

    assert extra.status == AgentSessionStatus.IDLE
    snapshots = [await rig.control.snapshot(s.id) for s in busy]
    assert [s.ended_at for s in snapshots] == [None] * 17


async def test_ends_longest_idle_when_limit_reached(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(sessions_max=2), replies={"Work.": (Hold(),)})
    oldest = await rig.create()
    rig.clock.advance(1)
    newer = await rig.create()
    rig.clock.advance(1)

    third = await rig.create()
    ended = await rig.until_status(oldest.id, "ended")

    assert third.status == AgentSessionStatus.IDLE
    assert ended.end_reason == EndReason.IDLE_TIMEOUT
    close = next(r for r in rig.records(oldest.id) if r.kind == "close")
    assert (close.by, close.body) == ("server", {"reason": "idle_timeout"})
    assert (await rig.control.snapshot(newer.id)).status == AgentSessionStatus.IDLE


async def test_keeps_idle_session_with_running_task_when_limit_reached(
    make_rig: MakeRig,
) -> None:
    started = TaskEvent(task_id="task-1", status="running", description="Review")
    rig = make_rig(limits=SessionLimits(sessions_max=1), replies={"Review.": (started,)})
    first = await rig.create("Review.")
    await rig.until_status(first.id, "idle")
    rig.clock.advance(60)

    with pytest.raises(LiveLimitError):
        await rig.create()

    assert (await rig.control.snapshot(first.id)).ended_at is None


async def _busy_and_waiting(rig: Rig) -> tuple[AgentSession, AgentSession, AgentSession]:
    """A session waiting on a request after its turn ended, a running one and an idle one with a
    task running, in that order, each started a second after the one before."""
    waiting = await rig.create("Spawn a subagent.")
    await rig.until(lambda: "result" in rig.kinds(waiting.id))
    await rig.until_status(waiting.id, "waiting_permission")
    rig.clock.advance(1)
    running = await rig.create("Work.")
    rig.clock.advance(1)
    tasked = await rig.create("Review.")
    await rig.until_status(tasked.id, "idle")
    rig.clock.advance(1)
    return waiting, running, tasked


LIMIT_REPLIES: dict[str, Turn] = {
    "Spawn a subagent.": (
        BackgroundRequest(a_permission_request(request_id="req-agent")),
        TextBlock(block=0, text="spawned"),
    ),
    "Work.": (Hold(),),
    "Review.": (TaskEvent(task_id="task-1", status="running", description="Review"),),
}


async def test_never_frees_waiting_or_busy_session_when_limit_reached(
    make_rig: MakeRig,
) -> None:
    rig = make_rig(limits=SessionLimits(sessions_max=4), replies=LIMIT_REPLIES)
    kept = await _busy_and_waiting(rig)
    idle = await rig.create()
    rig.clock.advance(60)

    await rig.create("Work.")
    freed = await rig.until_status(idle.id, "ended")
    with pytest.raises(LiveLimitError):
        await rig.create()

    assert freed.end_reason == EndReason.IDLE_TIMEOUT
    snapshots = [await rig.control.snapshot(s.id) for s in kept]
    assert [s.ended_at for s in snapshots] == [None, None, None]
    assert [s.status for s in snapshots] == [
        AgentSessionStatus.WAITING_PERMISSION,
        AgentSessionStatus.RUNNING,
        AgentSessionStatus.IDLE,
    ]


async def test_lists_sessions_when_limit_reached_and_every_session_busy_or_waiting(
    make_rig: MakeRig,
) -> None:
    rig = make_rig(limits=SessionLimits(sessions_max=3), replies=LIMIT_REPLIES)
    waiting, running, tasked = await _busy_and_waiting(rig)

    with pytest.raises(LiveLimitError) as refused:
        await rig.create()

    assert refused.value.limit == 3
    assert refused.value.sessions == (
        LimitedSession(
            id=waiting.id,
            title="Spawn a subagent.",
            status=AgentSessionStatus.WAITING_PERMISSION,
        ),
        LimitedSession(id=running.id, title="Work.", status=AgentSessionStatus.RUNNING),
        LimitedSession(id=tasked.id, title="Review.", status=AgentSessionStatus.IDLE),
    )


async def test_reopens_session_ended_for_a_slot_when_message_sent(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(sessions_max=1), past_sessions=(PAST,))
    first = await rig.create("Say hello.", resume_session_id=PAST.session_id)
    await rig.until_status(first.id, "idle")
    second = await rig.create()
    await rig.until_status(first.id, "ended")

    await rig.control.send(first.id, SendMessage(text="Go on."))
    reopened = await rig.until_status(first.id, "idle")

    assert (reopened.end_reason, reopened.ended_at) == (None, None)
    assert (await rig.control.snapshot(second.id)).status == AgentSessionStatus.ENDED


async def test_refuses_create_when_workdir_not_listed(make_rig: MakeRig) -> None:
    rig = make_rig()

    with pytest.raises(InvalidWorkdirError):
        await rig.create(workdir_id="0123456789abcdef")

    assert [call.method for call in rig.driver.calls if call.method == "start"] == []
    assert rig.store.list() == ()


async def test_refuses_create_when_prompt_over_byte_limit(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(message_max_bytes=KIB))

    with pytest.raises(MessageTooLargeError):
        await rig.create("é" * 600)

    assert rig.store.list() == ()


async def test_refuses_create_when_sessions_unavailable(make_rig: MakeRig) -> None:
    driver = InMemorySessionDriver(
        capabilities=DriverCapabilities(available=False, reason="claude is not on PATH")
    )
    rig = make_rig(driver=driver)

    with pytest.raises(SessionsUnavailableError) as refused:
        await rig.create("Say hello.")

    assert refused.value.reason == "claude is not on PATH"
    assert rig.store.list() == ()


async def test_resumes_session_when_listed_for_workdir(make_rig: MakeRig) -> None:
    rig = make_rig(past_sessions=(PAST,))

    resumed = await rig.create(resume_session_id=PAST.session_id)
    forked = await rig.create("Go on.", resume_session_id=PAST.session_id, fork=True)
    await rig.until_status(forked.id, "idle")

    first, second = _start_spec(rig.driver, 0), _start_spec(rig.driver, 1)
    assert (first.resume, first.fork, first.session_id) == (PAST.session_id, False, None)
    assert (second.resume, second.fork) == (PAST.session_id, True)
    assert resumed.claude_session_id == PAST.session_id
    assert resumed.title == PAST.title
    assert rig.store.get(forked.id).claude_session_id not in {None, PAST.session_id}


async def test_refuses_resume_when_not_listed(make_rig: MakeRig) -> None:
    rig = make_rig(past_sessions=(PAST,))

    with pytest.raises(UnknownResumeError):
        await rig.create(resume_session_id="99999999-2222-4333-8444-555555555555")


async def test_logs_message_in_order_when_sent_during_turn(make_rig: MakeRig) -> None:
    rig = make_rig(replies={"Work slowly.": (Hold(), TextBlock(block=0, text="done"))})
    created = await rig.create("Work slowly.")
    await rig.until(lambda: "init" in rig.kinds(created.id))

    accepted = await rig.control.send(created.id, SendMessage(text="And then this."))
    rig.driver.release(rig.handle())
    await rig.until(lambda: rig.kinds(created.id).count("result") == 2)
    # The status is stored just after the result record.
    await rig.until(lambda: rig.store.get(created.id).status == AgentSessionStatus.IDLE)

    assert accepted.seq == 3
    assert rig.kinds(created.id)[:3] == ["user.message", "init", "user.message"]
    sent = [call.args[0] for call in rig.driver.calls if call.method == "send"]
    assert sent == ["Work slowly.", "And then this."]
    assert rig.store.get(created.id).status == AgentSessionStatus.IDLE


async def test_refuses_message_when_over_byte_limit(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(message_max_bytes=KIB))
    created = await rig.create()

    with pytest.raises(MessageTooLargeError) as refused:
        await rig.control.send(created.id, SendMessage(text="x" * (KIB + 1)))

    assert (refused.value.size, refused.value.limit) == (KIB + 1, KIB)
    assert rig.kinds(created.id) == []


async def test_logs_interrupt_then_result_when_interrupted(make_rig: MakeRig) -> None:
    rig = make_rig(replies={"Work slowly.": (TextBlock(block=0, text="working"), Hold())})
    created = await rig.create("Work slowly.")
    await rig.until(lambda: "text" in rig.kinds(created.id))

    await rig.control.interrupt(created.id)
    await rig.until_status(created.id, "idle")
    await rig.control.send(created.id, SendMessage(text="Next."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 2)

    kinds = rig.kinds(created.id)
    assert kinds[:6] == ["user.message", "init", "text", "interrupt", "result", "user.message"]
    assert rig.records(created.id)[4].body["terminal_reason"] == "aborted_streaming"
    assert [call.method for call in rig.driver.calls].count("interrupt") == 1


async def test_logs_settings_when_mode_and_model_changed(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create()

    await rig.control.change_settings(created.id, SessionSettings(mode="plan"))
    await rig.control.change_settings(created.id, SessionSettings(mode="acceptEdits"))
    changed = await rig.control.change_settings(created.id, SessionSettings(model="opus"))

    assert (changed.mode, changed.model) == ("acceptEdits", "opus")
    assert [record.body for record in rig.records(created.id)] == [
        {"mode": "plan"},
        {"mode": "acceptEdits"},
        {"model": "opus"},
    ]
    calls = [(call.method, call.args) for call in rig.driver.calls if call.method.startswith("set")]
    assert calls == [
        ("set_mode", ("plan",)),
        ("set_mode", ("acceptEdits",)),
        ("set_model", ("opus",)),
    ]


async def test_passes_effort_to_driver_and_stores_it_when_settings_change(
    make_rig: MakeRig,
) -> None:
    """AC-681.2: the driver gets the effort, the session keeps it, a ``settings`` record logs it."""
    rig = make_rig()
    created = await rig.create()

    changed = await rig.control.change_settings(created.id, SessionSettings(effort="max"))

    assert changed.effort == "max"
    assert [record.body for record in rig.records(created.id)] == [{"effort": "max"}]
    calls = [(call.method, call.args) for call in rig.driver.calls if call.method.startswith("set")]
    assert calls == [("set_effort", ("max",))]


async def test_turns_ultracode_off_and_on_through_driver_when_settings_change(
    make_rig: MakeRig,
) -> None:
    """AC-681.9: Ultracode switches either way while the session runs."""
    rig = make_rig()
    created = await rig.create()

    changed = await rig.control.change_settings(created.id, SessionSettings(ultracode=True))
    assert changed.ultracode is True
    changed = await rig.control.change_settings(created.id, SessionSettings(ultracode=False))

    assert changed.ultracode is False
    assert [record.body for record in rig.records(created.id)] == [
        {"ultracode": True},
        {"ultracode": False},
    ]
    calls = [(call.method, call.args) for call in rig.driver.calls if call.method.startswith("set")]
    assert calls == [("set_ultracode", (True,)), ("set_ultracode", (False,))]


async def test_starts_with_effort_and_ultracode_when_created_with_them(make_rig: MakeRig) -> None:
    """AC-681.1, AC-681.9: the start spec and the session carry what the request chose."""
    rig = make_rig()

    created = await rig.create("Say hello.", effort="xhigh", ultracode=True)

    spec = _start_spec(rig.driver)
    assert (spec.effort, spec.ultracode) == ("xhigh", True)
    assert (created.effort, created.ultracode) == ("xhigh", True)
    stored = rig.store.get(created.id)
    assert (stored.effort, stored.ultracode) == ("xhigh", True)


async def test_leaves_effort_to_cli_when_created_without_effort(make_rig: MakeRig) -> None:
    """AC-681.1, AC-681.9: no effort reaches the CLI, and Ultracode starts off."""
    rig = make_rig()

    created = await rig.create("Say hello.")

    spec = _start_spec(rig.driver)
    assert (spec.effort, spec.ultracode) == (None, False)
    assert (created.effort, created.ultracode) == (None, False)


async def test_logs_settings_once_when_effort_and_ultracode_changed_together(
    make_rig: MakeRig,
) -> None:
    """AC-681.2, AC-681.9: one ``settings`` record names both; the driver gets each."""
    rig = make_rig()
    created = await rig.create()

    changed = await rig.control.change_settings(
        created.id, SessionSettings(effort="high", ultracode=True)
    )

    assert (changed.effort, changed.ultracode, changed.mode) == ("high", True, "default")
    assert [record.body for record in rig.records(created.id)] == [
        {"effort": "high", "ultracode": True}
    ]
    calls = [(call.method, call.args) for call in rig.driver.calls if call.method.startswith("set")]
    assert calls == [("set_effort", ("high",)), ("set_ultracode", (True,))]
    stored = rig.store.get(created.id)
    assert (stored.effort, stored.ultracode) == ("high", True)


async def test_reopens_with_stored_effort_and_ultracode_when_message_sent(
    make_rig: MakeRig,
) -> None:
    """AC-681.3, AC-681.9: a reopened session starts with what it was last set to."""
    rig = make_rig(past_sessions=(PAST,))
    created = await rig.create("Say hello.", effort="low", resume_session_id=PAST.session_id)
    await rig.until_status(created.id, "idle")
    await rig.control.change_settings(created.id, SessionSettings(effort="max", ultracode=True))
    await rig.control.close(created.id)

    await rig.control.send(created.id, SendMessage(text="Go on."))
    reopened = await rig.until_status(created.id, "idle")

    spec = _start_spec(rig.driver, 1)
    assert (spec.effort, spec.ultracode, spec.resume) == ("max", True, PAST.session_id)
    assert (reopened.effort, reopened.ultracode) == ("max", True)


async def test_closes_once_when_closed_twice(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create("Say hello.")
    await rig.until_status(created.id, "idle")

    closed = await rig.control.close(created.id)
    again = await rig.control.close(created.id)

    assert (closed.status, closed.end_reason) == (AgentSessionStatus.ENDED, EndReason.CLOSED)
    assert closed.ended_at == START
    assert again == rig.store.get(created.id)
    assert [call.method for call in rig.driver.calls].count("close") == 1
    assert rig.kinds(created.id)[-2:] == ["close", "exited"]
    with pytest.raises(SessionTerminalError):
        await rig.control.send(created.id, SendMessage(text="More?"))


async def test_reopens_ended_session_in_place_when_message_sent(make_rig: MakeRig) -> None:
    rig = make_rig(past_sessions=(PAST,))
    created = await rig.create("Say hello.", resume_session_id=PAST.session_id)
    await rig.until_status(created.id, "idle")
    await rig.control.close(created.id)
    before = rig.records(created.id)

    accepted = await rig.control.send(created.id, SendMessage(text="Go on."))
    reopened = await rig.until_status(created.id, "idle")

    assert accepted.seq == before[-1].seq + 1
    assert rig.kinds(created.id)[len(before)] == "user.message"
    assert rig.kinds(created.id).count("result") == 2
    assert (reopened.end_reason, reopened.ended_at) == (None, None)
    assert reopened.claude_session_id == PAST.session_id
    spec = _start_spec(rig.driver, 1)
    assert (spec.resume, spec.fork, spec.session_id) == (PAST.session_id, False, None)
    assert (spec.mode, spec.cwd) == (created.mode, HUB_PATH)
    assert len(rig.store.list()) == 1


async def test_starts_and_reopens_with_hub_plugins_when_workdir_lists_them(
    make_rig: MakeRig,
) -> None:
    plugins = ("/hubs/demo-hub/plugin/hub-workflow",)

    def workdirs(project: str) -> WorkdirListing:
        assert project == "demo"
        entry = ResolvedWorkdir(workdir=a_workdir(), path=HUB_PATH, plugin_dirs=plugins)
        return WorkdirListing(entries=(entry,))

    rig = make_rig(workdirs=workdirs, past_sessions=(PAST,))
    created = await rig.create("Say hello.", resume_session_id=PAST.session_id)
    await rig.until_status(created.id, "idle")
    await rig.control.close(created.id)
    await rig.control.send(created.id, SendMessage(text="Go on."))
    await rig.until_status(created.id, "idle")

    assert _start_spec(rig.driver, 0).plugin_dirs == plugins
    assert _start_spec(rig.driver, 1).plugin_dirs == plugins


async def test_counts_the_log_it_already_holds_when_reopened(make_rig: MakeRig) -> None:
    turn = tuple(Thinking(text=f"step {number}") for number in range(60))
    limits = SessionLimits(log_records=100, log_bytes=64 * KIB, headroom=16)
    rig = make_rig(
        replies={"Think.": turn, "Think more.": turn}, limits=limits, past_sessions=(PAST,)
    )
    created = await rig.create("Think.", resume_session_id=PAST.session_id)
    await rig.until_status(created.id, "idle")
    await rig.control.close(created.id)

    await rig.control.send(created.id, SendMessage(text="Think more."))
    ended = await rig.until_status(created.id, "ended")

    assert ended.end_reason == EndReason.LOG_FULL
    assert len(rig.kinds(created.id)) <= 100


def _turn_costing(total: str | None) -> tuple[TextBlock, TurnResult]:
    """A turn whose result reports ``total``: Claude Code's running cost for the session."""
    cost = None if total is None else Decimal(total)
    return TextBlock(block=0, text="ok"), TurnResult(subtype="success", cost_usd=cost)


async def test_stores_latest_cumulative_cost_when_three_turns_end(make_rig: MakeRig) -> None:
    # The turns cost 0.01, 0.02 and 0.03; each result carries the session's running total.
    replies = {"One.": _turn_costing("0.01"), "Two.": _turn_costing("0.03")}
    rig = make_rig(replies=replies | {"Three.": _turn_costing("0.06")})
    created = await rig.create("One.")
    await rig.until_status(created.id, "idle")
    await rig.control.send(created.id, SendMessage(text="Two."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 2)
    await rig.until_status(created.id, "idle")

    await rig.control.send(created.id, SendMessage(text="Three."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 3)
    ended_turn = await rig.until_status(created.id, "idle")

    assert ended_turn.cost_usd == Decimal("0.06")


async def test_keeps_carried_cumulative_cost_when_reopened_session_reports_total(
    make_rig: MakeRig,
) -> None:
    # The resumed Claude session had spent 0.05; the reopened process restores it and adds 0.02.
    replies = {"Say hello.": _turn_costing("0.05"), "Go on.": _turn_costing("0.07")}
    rig = make_rig(replies=replies, past_sessions=(PAST,))
    created = await rig.create("Say hello.", resume_session_id=PAST.session_id)
    await rig.until_status(created.id, "idle")
    await rig.control.close(created.id)

    await rig.control.send(created.id, SendMessage(text="Go on."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 2)
    reopened = await rig.until_status(created.id, "idle")

    assert reopened.cost_usd == Decimal("0.07")


async def test_adds_restarted_cumulative_cost_to_stored_when_reopened_process_lost_total(
    make_rig: MakeRig,
) -> None:
    # The first process died before writing its cost-state line: the reopened one restarts at 0.
    replies = {"Say hello.": _turn_costing("0.05"), "Go on.": _turn_costing("0.02")}
    rig = make_rig(replies=replies | {"More.": _turn_costing("0.03")}, past_sessions=(PAST,))
    created = await rig.create("Say hello.", resume_session_id=PAST.session_id)
    await rig.until_status(created.id, "idle")
    await rig.control.close(created.id)

    await rig.control.send(created.id, SendMessage(text="Go on."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 2)
    reopened = await rig.until_status(created.id, "idle")
    await rig.control.send(created.id, SendMessage(text="More."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 3)
    later = await rig.until_status(created.id, "idle")

    assert (reopened.cost_usd, later.cost_usd) == (Decimal("0.07"), Decimal("0.08"))


async def test_keeps_stored_cumulative_cost_when_result_has_no_cost(make_rig: MakeRig) -> None:
    rig = make_rig(replies={"One.": _turn_costing("0.01"), "Two.": _turn_costing(None)})
    created = await rig.create("One.")
    await rig.until_status(created.id, "idle")

    await rig.control.send(created.id, SendMessage(text="Two."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 2)
    ended_turn = await rig.until_status(created.id, "idle")

    assert ended_turn.cost_usd == Decimal("0.01")


async def test_keeps_session_ended_when_claude_lists_no_conversation(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create()
    await rig.control.close(created.id)

    with pytest.raises(SessionTerminalError):
        await rig.control.send(created.id, SendMessage(text="Still there?"))

    assert rig.store.get(created.id).status == AgentSessionStatus.ENDED
    assert [call.method for call in rig.driver.calls].count("start") == 1


async def test_fails_session_when_driver_exits_non_zero(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create()

    rig.driver.fail_with(rig.handle(), 3, "claude crashed")
    failed = await rig.until_status(created.id, "failed")

    assert failed.end_reason == EndReason.FAILED
    assert rig.kinds(created.id) == ["error", "exited"]
    assert rig.records(created.id)[1].body == {"code": 3}
    assert await rig.create() is not None


async def test_logs_error_when_exit_non_zero_without_message(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create()

    rig.driver.fail_with(rig.handle(), 9, "")
    await rig.until_status(created.id, "failed")

    assert rig.kinds(created.id) == ["error", "exited"]


async def test_ends_log_full_when_cap_reached(make_rig: MakeRig) -> None:
    turn = tuple(Thinking(text=f"step {number}") for number in range(120))
    limits = SessionLimits(log_records=100, log_bytes=64 * KIB, headroom=16)
    rig = make_rig(replies={"Think a lot.": turn}, limits=limits)
    created = await rig.create("Think a lot.")

    ended = await rig.until_status(created.id, "ended")
    await rig.until(lambda: "exited" in rig.kinds(created.id))

    assert ended.end_reason == EndReason.LOG_FULL
    kinds = rig.kinds(created.id)
    assert len(kinds) <= 100
    assert kinds.count("thinking") == 100 - 16 - 2
    assert "log.truncated" in kinds
    assert rig.records(created.id)[kinds.index("log.truncated")].body == {
        "cap": "records",
        "limit": 100,
    }
    with pytest.raises(LogFullError):
        await rig.control.send(created.id, SendMessage(text="More?"))


async def test_truncates_tool_result_when_over_limit(make_rig: MakeRig) -> None:
    content = "x" * (70 * KIB)
    turn = (
        ToolCall(tool_use_id="toolu_1", name="Read", input={"file_path": "big.txt"}),
        ToolResult(tool_use_id="toolu_1", content=content),
    )
    rig = make_rig(replies={"Read it.": turn})
    created = await rig.create("Read it.")
    await rig.until_status(created.id, "idle")

    stored = next(r for r in rig.records(created.id) if r.kind == "tool.result")

    assert stored.body["truncated"] is True
    assert stored.body["original_bytes"] == 70 * KIB


async def test_keeps_engine_diff_on_result_record_when_reported(make_rig: MakeRig) -> None:
    patched = "--- a/x.py\n+++ b/x.py\n@@ -7,1 +7,1 @@\n-a\n+b\n"
    turn = (
        ToolCall(tool_use_id="toolu_1", name="Edit", input={"file_path": "x.py"}),
        ToolResult(tool_use_id="toolu_1", content="updated", diff=patched),
        ToolCall(tool_use_id="toolu_2", name="Read", input={"file_path": "y.py"}),
        ToolResult(tool_use_id="toolu_2", content="text"),
    )
    rig = make_rig(replies={"Edit it.": turn})
    created = await rig.create("Edit it.")
    await rig.until_status(created.id, "idle")

    results = [r.body for r in rig.records(created.id) if r.kind == "tool.result"]

    assert results[0]["diff"] == patched
    assert "diff" not in results[1]


async def test_adds_diff_when_edit_called(make_rig: MakeRig) -> None:
    edit = ToolCall(
        tool_use_id="toolu_1",
        name="Edit",
        input={"file_path": "src/app.py", "old_string": "a = 1\n", "new_string": "a = 2\n"},
    )
    rig = make_rig(replies={"Edit it.": (edit,)})
    created = await rig.create("Edit it.")
    await rig.until_status(created.id, "idle")

    call = next(r for r in rig.records(created.id) if r.kind == "tool.call")

    assert call.body["diff"] == "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n"


@pytest.mark.parametrize(
    ("size", "off_loop"), [(OFF_LOOP_BYTES, False), (OFF_LOOP_BYTES + 1, True)]
)
async def test_diffs_off_loop_when_edit_input_large(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch, *, size: int, off_loop: bool
) -> None:
    threads: list[int] = []

    def recording_diff(path: str, old: str, new: str) -> str:
        threads.append(threading.get_ident())
        return edit_diff(path, old, new)

    monkeypatch.setattr(control_module, "edit_diff", recording_diff)
    old = "a" * (size - 1) + "\n"
    edit = ToolCall(
        tool_use_id="toolu_1",
        name="Edit",
        input={"file_path": "big.txt", "old_string": old, "new_string": ""},
    )
    rig = make_rig(replies={"Edit it.": (edit,)})
    created = await rig.create("Edit it.")
    await rig.until_status(created.id, "idle")

    call = next(r for r in rig.records(created.id) if r.kind == "tool.call")

    assert (threads[0] != threading.get_ident()) is off_loop
    assert call.body["diff"] == edit_diff("big.txt", old, "")


async def test_redacts_stored_copy_when_text_holds_token(make_rig: MakeRig) -> None:
    rig = make_rig(replies={"Show it.": (TextBlock(block=0, text=f"token {GITHUB_TOKEN}"),)})
    created = await rig.create("Show it.")
    await rig.until_status(created.id, "idle")

    text = next(r for r in rig.records(created.id) if r.kind == "text")

    assert GITHUB_TOKEN not in str(text.body)
    assert "[redacted" in str(text.body)


async def test_deletes_session_when_ended(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create()

    with pytest.raises(SessionLiveError):
        await rig.control.delete(created.id)
    await rig.control.close(created.id)
    await rig.control.delete(created.id)

    with pytest.raises(AgentSessionNotFoundError):
        await rig.control.snapshot(created.id)


async def test_lists_sessions_and_pages_events_when_read(make_rig: MakeRig) -> None:
    rig = make_rig()
    first = await rig.create("Say hello.")
    await rig.until_status(first.id, "idle")
    rig.clock.advance(1)
    second = await rig.create()

    listed = await rig.control.list_sessions(project="demo", status=None)
    idle = await rig.control.list_sessions(project=None, status=AgentSessionStatus.IDLE)
    page = await rig.control.events(first.id, after=1, limit=2)
    last = await rig.control.events(first.id, after=3, limit=2)

    assert [item.id for item in listed.items] == [second.id, first.id]
    assert {item.id for item in idle.items} == {first.id, second.id}
    assert [record.seq for record in page.items] == [2, 3]
    assert page.next_after == 3
    assert ([record.seq for record in last.items], last.next_after) == ([4], None)


async def test_lists_workdirs_resumable_and_capabilities_when_asked(make_rig: MakeRig) -> None:
    rig = make_rig(past_sessions=(PAST,))

    workdirs = await rig.control.workdirs("demo")
    resumable = await rig.control.resumable("demo", workdirs.items[0].workdir_id)
    capabilities = await rig.control.capabilities()

    assert [item.label for item in workdirs.items] == ["demo-hub"]
    assert resumable.items == (PAST,)
    assert capabilities.available is True


# Permissions and time (UC.2)

ASK = PermissionRequest(
    request_id="req-1",
    tool="Bash",
    input={"command": f"curl -H 'token: {GITHUB_TOKEN}' https://example.test"},
    suggestions=(
        PermissionSuggestion(
            index=0,
            destination="localSettings",
            rule={
                "type": "addRules",
                "rules": [{"toolName": "Bash", "ruleContent": "curl *"}],
                "behavior": "allow",
                "destination": "localSettings",
            },
        ),
        PermissionSuggestion(
            index=1,
            destination="session",
            rule={"type": "setMode", "mode": "acceptEdits", "destination": "session"},
        ),
    ),
)
# Suggestions "Always allow" never applies (A11): they widen the session without a prompt.
UNSAFE_ASK = ASK.model_copy(
    update={
        "suggestions": (
            *ASK.suggestions,
            PermissionSuggestion(
                index=2,
                destination="localSettings",
                rule={
                    "type": "setMode",
                    "mode": "bypassPermissions",
                    "destination": "localSettings",
                },
            ),
            PermissionSuggestion(
                index=3,
                destination="localSettings",
                rule={
                    "type": "addDirectories",
                    "directories": ["/"],
                    "destination": "localSettings",
                },
            ),
        )
    }
)


async def _waiting(make_rig: MakeRig, request: PermissionRequest = ASK, **options: object) -> Rig:
    rig = make_rig(replies={"Ask first.": (request, TextBlock(block=0, text="done"))}, **options)
    created = await rig.create("Ask first.")
    await rig.until_status(created.id, "waiting_permission")
    return rig


def _suggestion_indexes(body: dict[str, JsonValue]) -> list[JsonValue]:
    suggestions = body["suggestions"]
    assert isinstance(suggestions, list)
    return [item["index"] for item in suggestions if isinstance(item, dict)]


def _decisions(rig: Rig) -> list[tuple[str | None, JsonValue]]:
    records = rig.records(rig.created[0].id)
    return [(r.by, r.body.get("decision")) for r in records if r.kind == "permission.decision"]


async def test_keeps_raw_open_request_and_stores_redacted_when_permission_requested(
    make_rig: MakeRig,
) -> None:
    rig = await _waiting(make_rig)
    session_id = rig.created[0].id

    snapshot = await rig.control.snapshot(session_id)
    stored = next(r for r in rig.records(session_id) if r.kind == "permission.request")

    assert snapshot.status == AgentSessionStatus.WAITING_PERMISSION
    assert snapshot.open_permission is not None
    assert GITHUB_TOKEN in snapshot.open_permission.summary
    assert snapshot.open_permission.deadline_at == START + timedelta(days=1)
    assert GITHUB_TOKEN not in str(stored.body)
    assert stored.body["request_id"] == "req-1"
    assert _suggestion_indexes(stored.body) == [0]


@pytest.mark.parametrize("index", [1, 2, 3])
async def test_hides_and_refuses_suggestion_when_not_local_allow_rule(
    make_rig: MakeRig, index: int
) -> None:
    rig = await _waiting(make_rig, UNSAFE_ASK)
    session_id = rig.created[0].id

    snapshot = await rig.control.snapshot(session_id)
    stored = next(r for r in rig.records(session_id) if r.kind == "permission.request")
    with pytest.raises(InvalidDecisionError):
        await rig.control.answer(
            session_id, "req-1", PermissionDecision(decision="always", suggestion=index)
        )

    assert snapshot.open_permission is not None
    assert snapshot.open_permission.suggestions == (ASK.suggestions[0],)
    assert _suggestion_indexes(stored.body) == [0]
    assert rig.driver.answers == {}


async def test_allows_once_when_permission_answer_allow(make_rig: MakeRig) -> None:
    rig = await _waiting(make_rig)
    session_id = rig.created[0].id

    answered = await rig.control.answer(session_id, "req-1", PermissionDecision(decision="allow"))
    await rig.until_status(session_id, "idle")

    assert answered.open_permission is None
    assert rig.driver.answers == {"req-1": Allow()}
    assert _decisions(rig) == [("web", "allow")]
    assert rig.kinds(session_id)[-3:] == ["permission.decision", "text", "result"]


async def test_allows_local_suggestion_when_permission_answer_always(make_rig: MakeRig) -> None:
    rig = await _waiting(make_rig)
    session_id = rig.created[0].id

    with pytest.raises(InvalidDecisionError):
        await rig.control.answer(
            session_id, "req-1", PermissionDecision(decision="always", suggestion=1)
        )
    await rig.control.answer(
        session_id, "req-1", PermissionDecision(decision="always", suggestion=0)
    )

    assert rig.driver.answers == {"req-1": Allow(updated_permissions=(ASK.suggestions[0],))}
    assert _decisions(rig) == [("web", "always")]


async def test_denies_driver_and_raises_log_full_when_decision_cannot_be_logged(
    make_rig: MakeRig,
) -> None:
    # user.message, init, 81 thinking and the request fill the 84 records before the headroom.
    limits = SessionLimits(log_records=100, log_bytes=64 * KIB, headroom=16)
    turn = (*(Thinking(text=f"step {n}") for n in range(81)), ASK, TextBlock(block=0, text="x"))
    rig = make_rig(replies={"Ask first.": turn}, limits=limits)
    created = await rig.create("Ask first.")
    await rig.until_status(created.id, "waiting_permission")

    with pytest.raises(LogFullError):
        await rig.control.answer(created.id, "req-1", PermissionDecision(decision="allow"))
    ended = await rig.until_status(created.id, "ended")

    assert rig.driver.answers == {"req-1": Deny(message=CLOSED_MESSAGE)}
    assert ended.end_reason == EndReason.LOG_FULL
    assert _decisions(rig) == [("closed", "deny")]


async def test_refuses_second_permission_answer_when_already_answered(make_rig: MakeRig) -> None:
    rig = await _waiting(make_rig)
    session_id = rig.created[0].id
    await rig.control.answer(
        session_id, "req-1", PermissionDecision(decision="deny", message="not now")
    )

    with pytest.raises(PermissionAnsweredError):
        await rig.control.answer(session_id, "req-1", PermissionDecision(decision="allow"))
    with pytest.raises(UnknownPermissionError):
        await rig.control.answer(session_id, "req-9", PermissionDecision(decision="allow"))

    assert rig.driver.answers == {"req-1": Deny(message="not now")}


async def test_passes_answers_when_ask_user_question_answered(make_rig: MakeRig) -> None:
    question = PermissionRequest(
        request_id="req-q",
        tool="AskUserQuestion",
        input={"questions": [{"question": "Which runner?"}]},
        request_kind="ask_user_question",
    )
    rig = await _waiting(make_rig, question)
    session_id = rig.created[0].id
    snapshot = await rig.control.snapshot(session_id)

    await rig.control.answer(
        session_id,
        "req-q",
        PermissionDecision(decision="allow", answers={"Which runner?": "pytest"}),
    )

    assert snapshot.open_permission is not None
    assert snapshot.open_permission.input == question.input
    assert rig.driver.answers["req-q"] == Allow(
        updated_input=question.input | {"answers": {"Which runner?": "pytest"}}
    )
    decision = next(r for r in rig.records(session_id) if r.kind == "permission.decision")
    assert decision.body["answers"] == {"Which runner?": "pytest"}


async def test_allows_then_sets_mode_when_plan_approval_answered(make_rig: MakeRig) -> None:
    plan = PermissionRequest(
        request_id="req-p",
        tool="ExitPlanMode",
        input={"plan": "1. Fix the test"},
        request_kind="plan_approval",
    )
    rig = await _waiting(
        make_rig,
        plan,
    )
    session_id = rig.created[0].id

    approved = await rig.control.answer(
        session_id, "req-p", PermissionDecision(decision="allow", mode="acceptEdits")
    )

    assert rig.driver.answers["req-p"] == Allow()
    methods = [call.method for call in rig.driver.calls]
    assert methods.index("answer_permission") < methods.index("set_mode")
    assert rig.kinds(session_id)[3:5] == ["permission.decision", "settings"]
    assert rig.records(session_id)[4].body == {"mode": "acceptEdits"}
    assert approved.mode == "acceptEdits"


async def test_denies_by_timeout_when_deadline_passes(make_rig: MakeRig) -> None:
    rig = await _waiting(make_rig, limits=SessionLimits(permission_timeout_seconds=1))
    session_id = rig.created[0].id

    await rig.control.sweep(rig.clock.advance(0.5))
    still = await rig.control.snapshot(session_id)
    await rig.control.sweep(rig.clock.advance(0.5))
    await rig.until_status(session_id, "idle")

    assert still.open_permission is not None
    assert rig.driver.answers == {"req-1": Deny(message=TIMEOUT_MESSAGE)}
    assert _decisions(rig) == [("timeout", "deny")]


async def test_keeps_waiting_past_idle_limit_and_denies_after_a_day_when_default_limits(
    make_rig: MakeRig,
) -> None:
    rig = await _waiting(make_rig)
    session_id = rig.created[0].id

    await rig.control.sweep(rig.clock.advance(2 * 3600))
    waiting = await rig.control.snapshot(session_id)
    await rig.control.sweep(rig.clock.advance(86_400 - 2 * 3600))
    await rig.until_status(session_id, "idle")

    assert waiting.status == AgentSessionStatus.WAITING_PERMISSION
    assert waiting.open_permission is not None
    assert waiting.end_reason is None
    assert rig.driver.answers == {"req-1": Deny(message=TIMEOUT_MESSAGE)}
    assert _decisions(rig) == [("timeout", "deny")]


async def test_records_closed_when_session_closed_with_pending_permission_timeout(
    make_rig: MakeRig,
) -> None:
    rig = await _waiting(make_rig)
    session_id = rig.created[0].id

    closed = await rig.control.close(session_id)

    assert closed.status == AgentSessionStatus.ENDED
    assert _decisions(rig) == [("closed", "deny")]
    assert rig.kinds(session_id)[-3:] == ["permission.decision", "close", "exited"]


async def test_denies_pending_by_closed_when_interrupted(make_rig: MakeRig) -> None:
    rig = await _waiting(make_rig)
    session_id = rig.created[0].id

    await rig.control.interrupt(session_id)
    await rig.until_status(session_id, "idle")

    assert _decisions(rig) == [("closed", "deny")]
    assert rig.kinds(session_id)[3:6] == ["interrupt", "permission.decision", "result"]


# Requests that outlive their turn (AC-7, AC-8): a subagent's request stays open past the turn's
# result, takes its answer then, and every request ends with exactly one decision.

SUBAGENT = a_permission_request(request_id="req-agent")
OTHER = a_permission_request(request_id="req-other")
SPAWN = "Spawn a subagent."
SPAWN_TWO = "Spawn two subagents."
OWN_ASK = "Ask in the turn."
CANCEL = "Cancel the subagent."
SPAWN_WORKING = "Spawn a subagent that runs its tool."
SUBAGENT_RAN = ToolResult(tool_use_id="toolu_agent", content="ok")
REQUEST_REPLIES: dict[str, Turn] = {
    SPAWN: (BackgroundRequest(SUBAGENT), TextBlock(block=0, text="spawned")),
    SPAWN_TWO: (BackgroundRequest(SUBAGENT), BackgroundRequest(OTHER)),
    OWN_ASK: (SUBAGENT, TextBlock(block=0, text="done")),
    CANCEL: (PermissionClosed(request_id=SUBAGENT.request_id),),
    SPAWN_WORKING: (BackgroundRequest(SUBAGENT, then=(SUBAGENT_RAN,)),),
}


async def _open_after_turn_end(make_rig: MakeRig, prompt: str = SPAWN, **options: object) -> Rig:
    """A session whose first turn ended (its ``result`` logged) with a subagent's request open."""
    rig = make_rig(replies=REQUEST_REPLIES, **options)
    created = await rig.create(prompt)
    await rig.until(lambda: "result" in rig.kinds(created.id))
    await rig.until_status(created.id, "waiting_permission")
    return rig


def _decisions_of(rig: Rig) -> dict[str, list[str | None]]:
    """Who decided each request the session asked, in the log's order."""
    records = rig.records(rig.created[0].id)
    decided: dict[str, list[str | None]] = {
        str(r.body["request_id"]): [] for r in records if r.kind == "permission.request"
    }
    for record in records:
        if record.kind == "permission.decision":
            decided.setdefault(str(record.body["request_id"]), []).append(record.by)
    return decided


async def test_answers_subagent_request_after_turn_end_when_turn_ended_first(
    make_rig: MakeRig,
) -> None:
    rig = await _open_after_turn_end(make_rig)
    session_id = rig.created[0].id

    answered = await rig.control.answer(
        session_id, SUBAGENT.request_id, PermissionDecision(decision="allow")
    )

    assert answered.open_permission is None
    assert answered.status == AgentSessionStatus.IDLE
    assert rig.driver.answers == {SUBAGENT.request_id: Allow()}
    assert _decisions(rig) == [("web", "allow")]


async def test_stays_idle_when_subagent_runs_tool_after_turn_end(make_rig: MakeRig) -> None:
    # Answered after its turn ended, the subagent runs its tool with no ``result`` behind it (as
    # the stub CLI and the driver contract play it): that activity opens no turn, so the session
    # stays idle and can still idle out, freeing its slot under the limit.
    rig = await _open_after_turn_end(make_rig, SPAWN_WORKING, limits=SessionLimits(idle_seconds=2))
    session_id = rig.created[0].id

    await rig.control.answer(session_id, SUBAGENT.request_id, PermissionDecision(decision="allow"))
    await rig.until(lambda: "tool.result" in rig.kinds(session_id))
    after = await rig.control.snapshot(session_id)
    await rig.control.sweep(rig.clock.advance(2))
    ended = await rig.until_status(session_id, "ended")

    assert after.status == AgentSessionStatus.IDLE
    assert rig.kinds(session_id).count("result") == 1
    assert ended.end_reason == EndReason.IDLE_TIMEOUT


async def _answer(rig: Rig, session_id: str) -> None:
    await rig.control.answer(session_id, SUBAGENT.request_id, PermissionDecision(decision="deny"))


async def _time_out(rig: Rig, session_id: str) -> None:
    await rig.control.sweep(rig.clock.advance(1))


async def _close(rig: Rig, session_id: str) -> None:
    await rig.control.close(session_id)


async def _interrupt(rig: Rig, session_id: str) -> None:
    await rig.control.interrupt(session_id)


async def _cancel(rig: Rig, session_id: str) -> None:
    await rig.control.send(session_id, SendMessage(text=CANCEL))
    await rig.until(lambda: rig.kinds(session_id).count("result") == 2)


async def _shut_down(rig: Rig, session_id: str) -> None:
    await rig.control.shutdown()


type RequestEnd = tuple[str, Callable[[Rig, str], Awaitable[None]], str]


@pytest.mark.parametrize(
    "case",
    [
        (SPAWN, _answer, "web"),
        (OWN_ASK, _time_out, "timeout"),
        (SPAWN, _time_out, "timeout"),  # a subagent's request has the same deadline (D5)
        (SPAWN, _close, "closed"),
        (SPAWN, _interrupt, "closed"),
        (SPAWN, _cancel, "closed"),  # the CLI cancelled it (``PermissionClosed``)
        (SPAWN, _shut_down, "server"),  # hub web stopped with it open (ADR 0071)
    ],
    ids=["answer", "timeout", "subagent-timeout", "close", "interrupt", "cli-closed", "shutdown"],
)
async def test_every_request_ends_with_a_decision_record_when_request_ends(
    make_rig: MakeRig, case: RequestEnd
) -> None:
    prompt, end, by = case
    limits = SessionLimits(permission_timeout_seconds=1)
    rig = make_rig(replies=REQUEST_REPLIES, limits=limits)
    created = await rig.create(prompt)
    await rig.until_status(created.id, "waiting_permission")
    if prompt == SPAWN:
        await rig.until(lambda: "result" in rig.kinds(created.id))

    await end(rig, created.id)
    settled = await rig.until_status(created.id, "idle", "running", "ended")

    assert _decisions_of(rig) == {SUBAGENT.request_id: [by]}
    assert settled.status != AgentSessionStatus.WAITING_PERMISSION


@pytest.mark.parametrize("end", [_answer, _cancel], ids=["answered", "cli-closed"])
async def test_late_click_never_answers_another_request_when_its_request_closed(
    make_rig: MakeRig, end: Callable[[Rig, str], Awaitable[None]]
) -> None:
    rig = await _open_after_turn_end(make_rig, SPAWN_TWO)
    session_id = rig.created[0].id
    await end(rig, session_id)
    answers_before = dict(rig.driver.answers)

    with pytest.raises(PermissionAnsweredError):
        await rig.control.answer(
            session_id, SUBAGENT.request_id, PermissionDecision(decision="allow")
        )
    still = await rig.control.snapshot(session_id)
    await rig.control.answer(session_id, OTHER.request_id, PermissionDecision(decision="deny"))

    assert rig.driver.answers.keys() == answers_before.keys() | {OTHER.request_id}
    assert all(rig.driver.answers[key] == answer for key, answer in answers_before.items())
    assert still.open_permission is not None
    assert still.open_permission.request_id == OTHER.request_id
    assert _decisions_of(rig)[OTHER.request_id] == ["web"]
    assert len(_decisions_of(rig)[SUBAGENT.request_id]) == 1


@pytest.mark.parametrize(
    "closed", [PermissionAnsweredError, UnknownPermissionError], ids=["answered", "unknown"]
)
async def test_click_succeeds_with_one_decision_when_cli_cancelled_request_just_before(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch, closed: type[Exception]
) -> None:
    rig = await _open_after_turn_end(make_rig)
    session_id = rig.created[0].id

    async def cancelled_first(handle: object, request_id: str, answer: object) -> None:
        # The CLI cancelled the request in the driver; its ``PermissionClosed`` is still on
        # its way to control.
        raise closed(request_id)

    monkeypatch.setattr(rig.driver, "answer_permission", cancelled_first)
    answered = await rig.control.answer(
        session_id, SUBAGENT.request_id, PermissionDecision(decision="allow")
    )
    await rig.control.send(session_id, SendMessage(text=CANCEL))
    await rig.until(lambda: rig.kinds(session_id).count("result") == 2)

    assert answered.open_permission is None
    assert _decisions_of(rig) == {SUBAGENT.request_id: ["web"]}


# The idle clock spares a session waiting for the owner (AC-9, AC-10): it starts from the answer.


async def test_waiting_session_never_idles_out_when_subagent_request_open(
    make_rig: MakeRig,
) -> None:
    rig = await _open_after_turn_end(make_rig, limits=SessionLimits(idle_seconds=2))
    session_id = rig.created[0].id

    await rig.control.sweep(rig.clock.advance(3))
    waiting = await rig.control.snapshot(session_id)
    await rig.control.answer(session_id, SUBAGENT.request_id, PermissionDecision(decision="allow"))
    await rig.control.sweep(rig.clock.advance(1))
    kept = await rig.control.snapshot(session_id)
    await rig.control.sweep(rig.clock.advance(1))
    ended = await rig.until_status(session_id, "ended")

    assert waiting.status == AgentSessionStatus.WAITING_PERMISSION
    assert waiting.ended_at is None
    assert kept.status == AgentSessionStatus.IDLE
    assert kept.ended_at is None
    assert ended.end_reason == EndReason.IDLE_TIMEOUT


async def test_idle_session_still_closes_when_nothing_open(make_rig: MakeRig) -> None:
    rig = make_rig(replies=REQUEST_REPLIES, limits=SessionLimits(idle_seconds=2))
    created = await rig.create(OWN_ASK)
    await rig.until_status(created.id, "waiting_permission")
    await rig.control.answer(created.id, SUBAGENT.request_id, PermissionDecision(decision="allow"))
    await rig.until_status(created.id, "idle")

    await rig.control.sweep(rig.clock.advance(1))
    still = await rig.control.snapshot(created.id)
    await rig.control.sweep(rig.clock.advance(1))
    ended = await rig.until_status(created.id, "ended")

    assert still.open_permission is None
    assert still.ended_at is None
    assert ended.end_reason == EndReason.IDLE_TIMEOUT


async def test_ends_idle_timeout_when_idle_past_limit(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(idle_seconds=2))
    created = await rig.create("Say hello.")
    await rig.until_status(created.id, "idle")

    await rig.control.sweep(rig.clock.advance(1))
    still = await rig.control.snapshot(created.id)
    await rig.control.sweep(rig.clock.advance(1))
    ended = await rig.until_status(created.id, "ended")
    await rig.until(lambda: "exited" in rig.kinds(created.id))

    assert still.status == AgentSessionStatus.IDLE
    assert ended.end_reason == EndReason.IDLE_TIMEOUT
    close = next(r for r in rig.records(created.id) if r.kind == "close")
    assert (close.by, close.body) == ("timeout", {"reason": "idle_timeout"})
    assert len(rig.records(created.id)) == 6


async def test_keeps_running_session_when_idle_limit_passes(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(idle_seconds=2), replies={"Work.": (Hold(),)})
    created = await rig.create("Work.")

    await rig.control.sweep(rig.clock.advance(60))

    assert (await rig.control.snapshot(created.id)).status == AgentSessionStatus.RUNNING


async def test_keeps_idle_session_until_its_tasks_end_when_idle_limit_passes(
    make_rig: MakeRig,
) -> None:
    started = TaskEvent(task_id="task-1", status="running", description="Review")
    ended = TaskEvent(task_id="task-1", status="completed")
    rig = make_rig(
        limits=SessionLimits(idle_seconds=2),
        replies={"Review.": (started,), "Report.": (ended,)},
    )
    created = await rig.create("Review.")
    await rig.until_status(created.id, "idle")

    await rig.control.sweep(rig.clock.advance(60))
    kept = await rig.control.snapshot(created.id)
    await rig.control.send(created.id, SendMessage(text="Report."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 2)
    await rig.control.sweep(rig.clock.advance(1))
    still = await rig.control.snapshot(created.id)
    await rig.control.sweep(rig.clock.advance(2))

    assert kept.status == AgentSessionStatus.IDLE
    assert still.ended_at is None
    assert (await rig.until_status(created.id, "ended")).end_reason == EndReason.IDLE_TIMEOUT
    task = next(r for r in rig.records(created.id) if r.kind == "task")
    assert (task.by, task.body["status"]) == ("driver", "running")


async def test_stops_running_task_only_when_asked(make_rig: MakeRig) -> None:
    started = TaskEvent(task_id="task-1", status="running", description="Review")
    rig = make_rig(replies={"Review.": (started,)})
    created = await rig.create("Review.")
    await rig.until_status(created.id, "idle")

    await rig.control.stop_task(created.id, "task-1")
    await rig.control.stop_task(created.id, "task-unknown")

    stops = [call.args for call in rig.driver.calls if call.method == "stop_task"]
    assert stops == [("task-1",)]


async def test_purges_ended_after_retention_when_swept(make_rig: MakeRig) -> None:
    rig = make_rig(limits=SessionLimits(retention_days=30, idle_seconds=86_400))
    old = await rig.create()
    await rig.control.close(old.id)
    rig.clock.advance(timedelta(days=29).total_seconds())
    recent = await rig.create()
    await rig.control.close(recent.id)
    live = await rig.create()

    await rig.control.sweep(rig.clock.advance(timedelta(days=1, seconds=1).total_seconds()))

    assert {session.id for session in rig.store.list()} == {recent.id, live.id}


async def test_ends_server_stopped_when_shutdown(make_rig: MakeRig) -> None:
    rig = make_rig(replies={"Work.": (TextBlock(block=0, text="working"), Hold())})
    working = await rig.create("Work.")
    idle = await rig.create()
    await rig.until(lambda: "text" in rig.kinds(working.id))

    await rig.control.shutdown()

    for session_id in (working.id, idle.id):
        stopped = rig.store.get(session_id)
        assert (stopped.status, stopped.end_reason) == (
            AgentSessionStatus.ENDED,
            EndReason.SERVER_STOPPED,
        )
    assert rig.kinds(working.id)[3:5] == ["interrupt", "close"]
    assert rig.kinds(idle.id) == ["close", "exited"]
    calls = [(call.method, call.handle) for call in rig.driver.calls]
    assert calls.index(("interrupt", rig.handle(1))) < calls.index(("close", rig.handle(1)))
    with pytest.raises(SessionsUnavailableError):
        await rig.create()


# Failure paths: a store or driver that raises never leaves a session live or its driver open.


class FailingStore(InMemoryAgentSessionStore):
    """Raises ``OSError`` on ``append`` of the record kinds in ``fail_kinds``, and on every
    ``append`` and ``update`` once ``broken``."""

    def __init__(self, *fail_kinds: str) -> None:
        super().__init__()
        self.fail_kinds = set(fail_kinds)
        self.broken = False

    def append(self, agent_session_id: str, records: Sequence[LogRecord]) -> None:
        if self.broken or any(record.kind in self.fail_kinds for record in records):
            raise OSError("disk full")
        super().append(agent_session_id, records)

    def update(self, agent_session_id: str, **fields: Unpack[AgentSessionFields]) -> AgentSession:
        if self.broken:
            raise OSError("disk full")
        return super().update(agent_session_id, **fields)


class SendFailingDriver(InMemorySessionDriver):
    async def send(
        self,
        handle: DriverHandle,
        text: str,
        *,
        images: tuple[DriverImage, ...] = (),
        files: tuple[DriverFile, ...] = (),
    ) -> None:
        raise RuntimeError("pipe closed")


class DyingDriver(InMemorySessionDriver):
    """Its events stop as a cancelled pump would, without an exit."""

    async def events(self, handle: DriverHandle) -> AsyncIterator[DriverEvent]:
        raise asyncio.CancelledError
        yield  # pragma: no cover -- makes this an async generator


def _closes(rig: Rig) -> int:
    return [call.method for call in rig.driver.calls].count("close")


def _is_live(rig: Rig, session: AgentSession) -> bool:
    assert session.claude_session_id is not None
    return rig.control.live_link("demo", session.claude_session_id) is not None


async def test_closes_driver_once_and_leaves_live_when_store_fails_while_ending(
    make_rig: MakeRig,
) -> None:
    store = FailingStore()
    rig = make_rig(store=store)
    created = await rig.create()
    store.broken = True

    with pytest.raises(OSError, match="disk full"):
        await rig.control.close(created.id)
    await rig.until(lambda: _closes(rig) == 1)

    assert _closes(rig) == 1
    assert not _is_live(rig, created)


async def test_fails_session_when_event_and_error_records_cannot_be_stored(
    make_rig: MakeRig,
) -> None:
    store = FailingStore("thinking", "error")
    rig = make_rig(replies={"Think.": (Thinking(text="step"),)}, store=store)
    created = await rig.create("Think.")

    ended = await rig.until_status(created.id, "failed")
    await rig.until(lambda: _closes(rig) == 1)

    assert ended.end_reason == EndReason.FAILED
    assert _closes(rig) == 1
    assert not _is_live(rig, created)
    # The pump stopped at the failure, so the driver's exit is not logged.
    assert rig.kinds(created.id) == ["user.message", "init", "interrupt", "close"]


async def test_fails_session_when_first_message_cannot_be_stored(make_rig: MakeRig) -> None:
    store = FailingStore("user.message")
    rig = make_rig(store=store)

    with pytest.raises(OSError, match="disk full"):
        await rig.create("Hello")
    session = store.list(project="demo", status=None, kind="local")[0]

    assert session.status == AgentSessionStatus.FAILED
    assert session.end_reason == EndReason.FAILED
    assert _closes(rig) == 1
    assert not _is_live(rig, session)


async def test_fails_session_when_first_prompt_cannot_be_sent(make_rig: MakeRig) -> None:
    rig = make_rig(driver=SendFailingDriver())

    with pytest.raises(RuntimeError, match="pipe closed"):
        await rig.create("Hello")
    session = rig.store.list(project="demo", status=None, kind="local")[0]

    assert session.status == AgentSessionStatus.FAILED
    assert _closes(rig) == 1
    assert not _is_live(rig, session)


async def test_reclaims_session_when_pump_died_while_running(make_rig: MakeRig) -> None:
    rig = make_rig(driver=DyingDriver())
    created = await rig.create("Hello")
    await asyncio.sleep(0)

    await rig.control.sweep(rig.clock(), purge=False)
    ended = await rig.until_status(created.id, "failed")

    assert ended.end_reason == EndReason.FAILED
    assert _closes(rig) == 1
    assert not _is_live(rig, created)


# Status writes (evaluator): the store write of an answer or a timeout must never land after the
# pump's write of the turn's result, so memory, store and stream agree once the turn ends.


class SlowRunningStore(InMemoryAgentSessionStore):
    """Once ``armed``, holds the next ``running`` status write for 0.3 s."""

    def __init__(self) -> None:
        super().__init__()
        self.armed = False
        self.delayed = threading.Event()

    def update(self, agent_session_id: str, **fields: Unpack[AgentSessionFields]) -> AgentSession:
        if self.armed and fields.get("status") == AgentSessionStatus.RUNNING:
            self.armed = False
            time.sleep(0.3)
            updated = super().update(agent_session_id, **fields)
            self.delayed.set()
            return updated
        return super().update(agent_session_id, **fields)


async def _statuses_after(
    rig: Rig, store: SlowRunningStore, act: Callable[[str], Awaitable[object]]
) -> tuple[str, list[AgentSessionStatus]]:
    """Run ``act`` with the next ``running`` write held; the status frames seen until the
    session is idle in memory and in the store and the held write is done."""
    session_id = rig.created[0].id
    frames = await rig.control.subscribe(session_id, None)
    await anext(frames)  # the current status; the subscriber is attached from here
    statuses: list[AgentSessionStatus] = []

    async def collect() -> None:
        async for item in frames:
            if isinstance(item, StatusFrame):
                statuses.append(item.status)

    collector = asyncio.create_task(collect())
    store.armed = True
    await act(session_id)
    live = rig.control._live[session_id]
    idle = AgentSessionStatus.IDLE
    await rig.until(lambda: live.state.status == idle and store.get(session_id).status == idle)
    await rig.until(store.delayed.is_set)
    await asyncio.sleep(0.05)  # let a late write or frame land, if any
    collector.cancel()
    return session_id, statuses


async def test_agrees_on_idle_when_running_write_slow_after_permission_answer(
    make_rig: MakeRig,
) -> None:
    store = SlowRunningStore()
    rig = await _waiting(make_rig, store=store)

    async def answer(session_id: str) -> object:
        return await rig.control.answer(session_id, "req-1", PermissionDecision(decision="allow"))

    session_id, statuses = await _statuses_after(rig, store, answer)

    assert rig.control._live[session_id].state.status == AgentSessionStatus.IDLE
    assert store.get(session_id).status == AgentSessionStatus.IDLE
    assert (await rig.control.snapshot(session_id)).status == AgentSessionStatus.IDLE
    assert statuses == [AgentSessionStatus.RUNNING, AgentSessionStatus.IDLE]


async def test_agrees_on_idle_when_running_write_slow_after_permission_timeout(
    make_rig: MakeRig,
) -> None:
    store = SlowRunningStore()
    rig = await _waiting(make_rig, store=store, limits=SessionLimits(permission_timeout_seconds=1))

    async def time_out(session_id: str) -> object:
        del session_id
        return await rig.control.sweep(rig.clock.advance(1), purge=False)

    session_id, statuses = await _statuses_after(rig, store, time_out)

    assert rig.control._live[session_id].state.status == AgentSessionStatus.IDLE
    assert store.get(session_id).status == AgentSessionStatus.IDLE
    assert (await rig.control.snapshot(session_id)).status == AgentSessionStatus.IDLE
    assert statuses == [AgentSessionStatus.RUNNING, AgentSessionStatus.IDLE]


class ObservedSessions:
    """The observed sessions' ids by project, as the session read models would know them."""

    def __init__(self) -> None:
        self.ids: set[tuple[str, str]] = set()
        self.calls = 0

    def observed(self, pairs: Iterable[tuple[str, str]]) -> frozenset[tuple[str, str]]:
        self.calls += 1
        return frozenset(pair for pair in pairs if pair in self.ids)


class MarkCountingStore(InMemoryEventStore):
    """An event store counting the high-water marks read (one per read-model snapshot)."""

    def __init__(self) -> None:
        super().__init__()
        self.marks = 0

    def high_water_mark(self) -> int:
        self.marks += 1
        return super().high_water_mark()


async def test_fills_observed_session_id_when_twin_observed(make_rig: MakeRig) -> None:
    observed = ObservedSessions()
    rig = make_rig(observed_sessions=observed)
    twin, alone = await rig.create(), await rig.create()
    assert twin.claude_session_id is not None
    observed.ids.add(("demo", twin.claude_session_id))

    listed = {
        item.id: item for item in (await rig.control.list_sessions(project=None, status=None)).items
    }
    live = await rig.control.snapshot(twin.id)
    await rig.control.close(twin.id)
    stored = await rig.control.snapshot(twin.id)

    assert listed[twin.id].observed_session_id == twin.claude_session_id
    assert listed[alone.id].observed_session_id is None
    assert live.observed_session_id == twin.claude_session_id
    assert stored.observed_session_id == twin.claude_session_id
    assert (await rig.control.snapshot(alone.id)).observed_session_id is None


async def test_leaves_observed_session_id_empty_when_no_lookup_given(
    make_rig: MakeRig,
) -> None:
    rig = make_rig()
    created = await rig.create()

    assert (await rig.control.snapshot(created.id)).observed_session_id is None


async def test_reads_one_snapshot_when_listing_twinned_sessions(make_rig: MakeRig) -> None:
    events = MarkCountingStore()
    read_models = FoldedEventReadModels(events, now=lambda: START + timedelta(hours=1))
    rig = make_rig(observed_sessions=read_models)
    created = [await rig.create() for _ in range(3)]
    for session in created:
        assert session.claude_session_id is not None
        events.append(a_session_events(session.claude_session_id, start=START, ended=False))
    # A first list folds the events (its fold reads the mark again); the next one is warm.
    await rig.control.list_sessions(project=None, status=None)
    events.marks = 0

    listed = (await rig.control.list_sessions(project=None, status=None)).items

    assert events.marks == 1
    assert {item.observed_session_id for item in listed} == {
        session.claude_session_id for session in created
    }


async def test_skips_twin_lookup_when_reading_log_page(make_rig: MakeRig) -> None:
    observed = ObservedSessions()
    rig = make_rig(observed_sessions=observed)
    created = await rig.create()

    page = await rig.control.events(created.id, after=0, limit=10)

    assert observed.calls == 0
    assert page.next_after is None


PNG = a_png_bytes()
PNG_BASE64 = base64.b64encode(PNG).decode("ascii")
SCREENSHOT_MARKER = {"kind": "screenshot", "media_type": "image/png", "bytes": len(PNG)}


def _screenshot(data: bytes = PNG) -> dict[str, str]:
    return {"media_type": "image/png", "data": base64.b64encode(data).decode("ascii")}


async def test_sends_prompt_with_image_when_screenshot_sent(make_rig: MakeRig) -> None:
    rig = make_rig()

    created = await rig.create("Say hello.", screenshot=_screenshot())
    await rig.until_status(created.id, "idle")

    sends = [call.args for call in rig.driver.calls if call.method == "send"]
    assert sends == [("Say hello.", (DriverImage(media_type="image/png", data=PNG),))]
    first = rig.records(created.id)[0]
    assert first.kind == "user.message"
    assert first.body == {"text": "Say hello.", "attachments": [SCREENSHOT_MARKER]}


async def test_sends_prompt_with_capture_images_and_files_when_all_attached(
    make_rig: MakeRig,
) -> None:
    # AC-419.5: the capture, then the images, and the files go with the first prompt.
    rig = make_rig()
    notes = b"# Brief\nExport orders.\n"
    attached = {
        "name": "brief.md",
        "media_type": "text/plain",
        "data": base64.b64encode(notes).decode("ascii"),
    }

    created = await rig.create(
        "Start it.", screenshot=_screenshot(), screenshots=[_screenshot()], files=[attached]
    )
    await rig.until_status(created.id, "idle")

    image = DriverImage(media_type="image/png", data=PNG)
    file = DriverFile(name="brief.md", media_type="text/plain", data=notes)
    sends = [call.args for call in rig.driver.calls if call.method == "send"]
    assert sends == [("Start it.", (image, image), (file,))]
    file_marker = {
        "kind": "file",
        "media_type": "text/plain",
        "bytes": len(notes),
        "name": "brief.md",
    }
    assert rig.records(created.id)[0].body == {
        "text": "Start it.",
        "attachments": [file_marker, SCREENSHOT_MARKER, SCREENSHOT_MARKER],
    }


async def test_refuses_before_driver_when_first_prompt_file_refused(make_rig: MakeRig) -> None:
    # AC-419.5: a refused file stops the start before anything runs.
    rig = make_rig()
    fake_pdf = {
        "name": "a.pdf",
        "media_type": "application/pdf",
        "data": base64.b64encode(b"hi").decode("ascii"),
    }

    with pytest.raises(InvalidMessageFileError) as refused:
        await rig.create("Start it.", files=[fake_pdf])

    assert refused.value.pointer == "/files/0/data"
    assert [call.method for call in rig.driver.calls] == []


@pytest.mark.parametrize(
    ("data", "refusal"),
    [
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * MAX_SCREENSHOT_BYTES, ScreenshotTooLargeError),
        (b"\xff\xd8\xff\xe0JFIF", InvalidScreenshotError),
    ],
    ids=["too-large", "jpeg"],
)
async def test_refuses_before_driver_when_screenshot_refused(
    make_rig: MakeRig, data: bytes, refusal: type[Exception]
) -> None:
    rig = make_rig()

    with pytest.raises(refusal):
        await rig.create("Say hello.", screenshot=_screenshot(data))

    assert rig.driver.calls == []
    assert rig.store.list() == ()


async def test_logs_marker_without_bytes_when_screenshot_sent(make_rig: MakeRig) -> None:
    rig = make_rig()

    created = await rig.create("Say hello.", screenshot=_screenshot())
    await rig.until_status(created.id, "idle")
    frames = await rig.control.subscribe(created.id, StreamPosition(seq=0))
    streamed: list[str] = []
    async with asyncio.timeout(5):
        async for item in frames:
            streamed.append(item.model_dump_json())
            if isinstance(item, LogRecord) and item.kind == "result":
                break

    stored = [record.model_dump_json() for record in rig.records(created.id)]
    assert rig.records(created.id)[0].body["attachments"] == [SCREENSHOT_MARKER]
    for text in stored + streamed:
        assert PNG_BASE64 not in text
        assert "iVBORw0KGgo" not in text


async def test_sends_message_with_images_when_screenshots_sent(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create("Say hello.")
    await rig.until_status(created.id, "idle")

    accepted = await rig.control.send(
        created.id,
        SendMessage.model_validate({"text": "Look.", "screenshots": [_screenshot()] * 2}),
    )
    await rig.until_status(created.id, "idle")

    sends = [call.args for call in rig.driver.calls if call.method == "send"]
    image = DriverImage(media_type="image/png", data=PNG)
    assert sends[-1] == ("Look.", (image, image))
    message = next(record for record in rig.records(created.id) if record.seq == accepted.seq)
    assert message.body == {"text": "Look.", "attachments": [SCREENSHOT_MARKER] * 2}
    assert PNG_BASE64 not in message.model_dump_json()


async def test_sends_message_with_files_when_files_attached(make_rig: MakeRig) -> None:
    # AC-419.1, AC-419.4: sent to the driver, logged as markers.
    rig = make_rig()
    created = await rig.create("Say hello.")
    await rig.until_status(created.id, "idle")
    text = b"id,name\n1,Ada\n"
    attached = {
        "name": "people.csv",
        "media_type": "text/plain",
        "data": base64.b64encode(text).decode(),
    }

    accepted = await rig.control.send(
        created.id, SendMessage.model_validate({"text": "Read it.", "files": [attached]})
    )
    await rig.until_status(created.id, "idle")

    sends = [call.args for call in rig.driver.calls if call.method == "send"]
    assert sends[-1] == (
        "Read it.",
        (),
        (DriverFile(name="people.csv", media_type="text/plain", data=text),),
    )
    message = next(record for record in rig.records(created.id) if record.seq == accepted.seq)
    marker = {"kind": "file", "media_type": "text/plain", "bytes": len(text), "name": "people.csv"}
    assert message.body == {"text": "Read it.", "attachments": [marker]}
    assert "1,Ada" not in message.model_dump_json()


async def test_refuses_message_file_before_logging_when_not_pdf(make_rig: MakeRig) -> None:
    # AC-419.2: refused before anything is logged or sent.
    rig = make_rig()
    created = await rig.create("Say hello.")
    await rig.until_status(created.id, "idle")
    before = rig.kinds(created.id)
    fake_pdf = {
        "name": "a.pdf",
        "media_type": "application/pdf",
        "data": base64.b64encode(b"hi").decode(),
    }

    with pytest.raises(InvalidMessageFileError) as refused:
        await rig.control.send(
            created.id, SendMessage.model_validate({"text": "Read it.", "files": [fake_pdf]})
        )

    assert refused.value.pointer == "/files/0/data"
    assert rig.kinds(created.id) == before


async def test_refuses_message_image_before_logging_when_not_png(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create("Say hello.")
    await rig.until_status(created.id, "idle")
    before = rig.kinds(created.id)

    with pytest.raises(InvalidScreenshotError) as refused:
        await rig.control.send(
            created.id,
            SendMessage.model_validate(
                {"text": "Look.", "screenshots": [_screenshot(), _screenshot(b"GIF89a")]}
            ),
        )

    assert refused.value.pointer == "/screenshots/1/data"
    assert rig.kinds(created.id) == before
    assert [call.method for call in rig.driver.calls].count("send") == 1


# The list's glimpse (digest): the last prompt, the last reply and the files changed.

EDIT_TURN = (
    TextBlock(block=0, text="## Editing **now**"),
    ToolCall(
        tool_use_id="toolu_edit",
        name="Edit",
        input={"file_path": "/repo/a.py", "old_string": "a", "new_string": "b"},
    ),
    Hold(),
    ToolCall(tool_use_id="toolu_write", name="Write", input={"file_path": "/repo/b.py"}),
    TextBlock(block=1, text="Done."),
)


async def test_shows_digest_live_then_stores_it_when_turn_ends(make_rig: MakeRig) -> None:
    rig = make_rig(replies={f"Edit {GITHUB_TOKEN}.": EDIT_TURN})
    created = await rig.create(f"Edit {GITHUB_TOKEN}.")
    await rig.until(lambda: "tool.call" in rig.kinds(created.id))

    listed = (await rig.control.list_sessions(project=None, status=None)).items[0]
    stored_mid_turn = rig.store.get(created.id)
    rig.driver.release(rig.handle())
    ended_turn = await rig.until_status(created.id, "idle")

    assert created.last_prompt == "Edit [redacted: github token]."
    assert (listed.last_prompt, listed.last_reply) == (created.last_prompt, "Editing now")
    assert listed.changed_files == (ChangedFile(path="/repo/a.py", last_change_id="toolu_edit"),)
    assert (stored_mid_turn.last_reply, stored_mid_turn.changed_files) == (None, ())
    assert ended_turn.last_reply == "Done."
    assert ended_turn.changed_files == (
        ChangedFile(path="/repo/b.py", last_change_id="toolu_write"),
        ChangedFile(path="/repo/a.py", last_change_id="toolu_edit"),
    )


async def test_stores_prompt_when_message_sent(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create()

    await rig.control.send(created.id, SendMessage(text="Say\n  hello."))

    assert rig.store.get(created.id).last_prompt == "Say hello."


async def test_folds_stored_logs_without_digest_when_first_swept(make_rig: MakeRig) -> None:
    before = make_rig(replies={"Edit.": EDIT_TURN})
    created = await before.create("Edit.")
    await before.until(lambda: "tool.call" in before.kinds(created.id))
    before.driver.release(before.handle())
    await before.until_status(created.id, "idle")
    untouched = await before.create()
    await before.control.shutdown()
    folded = before.store.get(created.id)
    before.store.update(created.id, last_prompt=None, last_reply=None, changed_files=())
    rig = make_rig(store=before.store)

    await rig.control.sweep(rig.clock(), purge=False)
    await rig.control.sweep(rig.clock.advance(1), purge=False)

    again = rig.store.get(created.id)
    assert (again.last_prompt, again.last_reply) == ("Edit.", "Done.")
    assert again.changed_files == folded.changed_files
    assert rig.store.get(untouched.id).last_prompt is None


async def test_folds_log_again_when_reopened(make_rig: MakeRig) -> None:
    rig = make_rig(replies={"Edit.": EDIT_TURN}, past_sessions=(PAST,))
    created = await rig.create("Edit.", resume_session_id=PAST.session_id)
    await rig.until(lambda: "tool.call" in rig.kinds(created.id))
    rig.driver.release(rig.handle())
    await rig.until_status(created.id, "idle")
    await rig.control.close(created.id)
    rig.store.update(created.id, last_prompt=None, last_reply=None, changed_files=())

    await rig.control.send(created.id, SendMessage(text="Go on."))
    reopened = await rig.until_status(created.id, "idle")

    assert reopened.last_prompt == "Go on."
    assert [item.last_change_id for item in reopened.changed_files] == [
        "toolu_write",
        "toolu_edit",
    ]


# AC-418.1
async def test_starts_and_reopens_read_only_when_server_asks_for_it(make_rig: MakeRig) -> None:
    rig = make_rig(past_sessions=(PAST,))
    request = CreateAgentSession(
        project="demo",
        workdir_id=WORKDIR_ID,
        prompt="Read the repos.",
        resume_session_id=PAST.session_id,
    )
    created = await rig.control.create(
        request, tool_access="read_only", add_dirs=("/hubs/demo-api",)
    )
    await rig.until_status(created.id, "idle")
    await rig.control.close(created.id)

    await rig.control.send(created.id, SendMessage(text="Look again."))
    await rig.until_status(created.id, "idle")

    first, reopened = _start_spec(rig.driver, 0), _start_spec(rig.driver, 1)
    assert (first.tool_access, first.add_dirs) == ("read_only", ("/hubs/demo-api",))
    assert reopened.tool_access == "read_only"
    assert rig.store.get(created.id).tool_access == "read_only"
    assert "tool_access" not in created.model_dump()


# AC-418.1
async def test_starts_with_all_tools_when_created_from_the_body(make_rig: MakeRig) -> None:
    rig = make_rig()

    created = await rig.create("Say hello.")

    assert _start_spec(rig.driver).tool_access == "all"
    assert rig.store.get(created.id).tool_access == "all"


# AC-418.2
async def test_answers_text_after_last_message_when_final_reply_read(make_rig: MakeRig) -> None:
    rig = make_rig(
        replies={
            "First.": (TextBlock(block=0, text="old answer"),),
            "Second.": (TextBlock(block=0, text="part one"), TextBlock(block=1, text="part two")),
        }
    )
    created = await rig.create("First.")
    await rig.until_status(created.id, "idle")
    await rig.control.send(created.id, SendMessage(text="Second."))
    await rig.until(lambda: rig.kinds(created.id).count("result") == 2)

    reply = await rig.control.final_reply(created.id)

    assert (reply.text, reply.interrupted) == ("part one\n\npart two", False)


# AC-418.2
async def test_answers_none_when_final_reply_read_before_any_text(make_rig: MakeRig) -> None:
    rig = make_rig()
    created = await rig.create()

    reply = await rig.control.final_reply(created.id)

    assert (reply.text, reply.interrupted) == (None, False)
