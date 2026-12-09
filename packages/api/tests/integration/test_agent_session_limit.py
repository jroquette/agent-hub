"""The session limit refusal over HTTP (AC-11): when every live session is busy or waiting for
the owner, the start answers 429 with the limit in its detail and the sessions it spared."""

from typing import Any

from agent_hub.core.agent_sessions.agent_session import AgentSessionStatus
from agent_hub.core.agent_sessions.errors import LimitedSession, LiveLimitError
from agent_hub.core.testing.read_model_builders import WORKDIR_ID

BASE = "/api/v1/agent-sessions"
CREATE = {"project": "demo", "workdir_id": WORKDIR_ID}


def test_limit_refusal_lists_sessions_when_every_session_busy_or_waiting(
    recorded_app: Any,
) -> None:
    recorded_app.control.failures["create"] = LiveLimitError(
        limit=2,
        sessions=(
            LimitedSession("as-busy", "Fix the login", AgentSessionStatus.RUNNING),
            LimitedSession("as-asking", None, AgentSessionStatus.WAITING_PERMISSION),
        ),
    )

    response = recorded_app.client.post(BASE, json=CREATE)

    assert response.status_code == 429, response.text
    assert response.headers["content-type"] == "application/problem+json"
    document = response.json()
    assert document["type"] == "urn:agent-hub:problem:agent-session-limit"
    assert document["title"] == "Too many live agent sessions"
    assert document["detail"] == "2 sessions open, all busy or waiting for you"
    assert document["limit"] == 2
    assert document["sessions"] == [
        {"id": "as-busy", "title": "Fix the login", "status": "running"},
        {"id": "as-asking", "title": None, "status": "waiting_permission"},
    ]
