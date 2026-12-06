from collections.abc import Callable

import pytest
from pydantic import JsonValue

from agent_hub.core.agent_sessions.driver import PermissionRequest, TextBlock
from agent_hub.core.testing.agent_session_rig import Rig
from agent_hub.core.testing.session_driver_fakes import Hold

type MakeRig = Callable[..., Rig]

pytestmark = pytest.mark.anyio

ASK = PermissionRequest(request_id="req-1", tool="Bash", input={"command": "ls"})


def _close_body(rig: Rig, session_id: str) -> dict[str, JsonValue]:
    return next(r.body for r in rig.records(session_id) if r.kind == "close")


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
