"""``hub web`` reopens at start the sessions a clean stop left busy (AGH-907, ADR 0071).

A runtime over the SQLite agent session store and the in-memory driver starts a session on a
turn that holds, then stops cleanly. A second runtime, on the same database and a new driver
that lists the session's conversation, starts: the session is live again, with the same id.
"""

import asyncio
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Final

import pytest

from agent_hub.api.agent_session_runtime import SessionRuntime
from agent_hub.core.agent_sessions.agent_session import AgentSessionStatus, CreateAgentSession
from agent_hub.core.agent_sessions.control import AgentSessionControl
from agent_hub.core.agent_sessions.driver import PastSession, TextBlock
from agent_hub.core.agent_sessions.limits import SessionLimits
from agent_hub.core.testing.agent_session_rig import HUB_PATH, START, Clock, demo_workdirs
from agent_hub.core.testing.read_model_builders import WORKDIR_ID
from agent_hub.core.testing.session_driver_fakes import Hold, InMemorySessionDriver
from agent_hub.storage.agent_session_store import (
    SqliteAgentSessionStore,
    open_agent_session_store,
)

pytestmark = pytest.mark.anyio

WAIT_SECONDS: Final = 5.0


def _runtime(
    driver: InMemorySessionDriver, store: SqliteAgentSessionStore, clock: Clock
) -> tuple[AgentSessionControl, SessionRuntime]:
    control = AgentSessionControl(
        driver, store, workdirs=demo_workdirs, limits=SessionLimits(), clock=clock
    )
    return control, SessionRuntime(control, store, clock=clock)


async def _until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(WAIT_SECONDS):
        while not check():
            await asyncio.sleep(0.005)


def _sent(driver: InMemorySessionDriver) -> list[str]:
    return [str(call.args[0]) for call in driver.calls if call.method == "send"]


async def test_reopen_after_stop_when_session_was_busy(tmp_path: Path) -> None:
    clock = Clock()
    with closing(open_agent_session_store(tmp_path / "events.db")) as store:
        first = InMemorySessionDriver(
            replies={"Work.": (TextBlock(block=0, text="working"), Hold())}
        )
        control, runtime = _runtime(first, store, clock)
        await runtime.start()
        session = await control.create(
            CreateAgentSession(project="demo", workdir_id=WORKDIR_ID, prompt="Work.")
        )
        await _until(lambda: store.get(session.id).status == AgentSessionStatus.RUNNING)
        await runtime.stop()
        stopped = store.get(session.id)
        assert stopped.status == AgentSessionStatus.ENDED
        assert stopped.claude_session_id is not None
        conversation = PastSession(
            session_id=stopped.claude_session_id,
            title="Work",
            last_activity=START,
            cwd=HUB_PATH,
        )

        second = InMemorySessionDriver(past_sessions=(conversation,))
        control, runtime = _runtime(second, store, clock)
        await runtime.start()
        # The reopen runs in the background: the session is live once its message is sent.
        await _until(lambda: bool(_sent(second)))
        live = await control.snapshot(session.id)
        await runtime.stop()

    assert live.id == session.id
    assert live.status in {AgentSessionStatus.RUNNING, AgentSessionStatus.IDLE}
    assert [text.startswith("hub web went down") for text in _sent(second)] == [True]
