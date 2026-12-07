from collections.abc import Callable

import pytest
from pydantic import JsonValue

from agent_hub.core.agent_sessions.agent_session import PermissionDecision
from agent_hub.core.agent_sessions.driver import PermissionRequest, TextBlock
from agent_hub.core.agent_sessions.errors import SessionTerminalError
from agent_hub.core.agent_sessions.records import Before
from agent_hub.core.agent_sessions.reopen import before_of
from agent_hub.core.testing.agent_session_rig import Rig
from agent_hub.core.testing.session_driver_fakes import Hold

type MakeRig = Callable[..., Rig]

ASK = PermissionRequest(request_id="req-1", tool="Bash", input={"command": "ls"})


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
