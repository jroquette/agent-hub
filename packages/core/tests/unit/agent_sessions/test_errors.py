from dataclasses import asdict

from agent_hub.core.agent_sessions.agent_session import AgentSessionStatus
from agent_hub.core.agent_sessions.errors import (
    AgentSessionNotFoundError,
    InvalidScreenshotError,
    LimitedSession,
    LiveLimitError,
    LogFullError,
    MessageTooLargeError,
    ScreenshotTooLargeError,
    StoreSequenceError,
)
from agent_hub.core.readmodels.read_ports import EntityNotFoundError


def test_maps_to_entity_not_found_when_session_unknown() -> None:
    error = AgentSessionNotFoundError("01929a4e-6c1d-7f3a-9b2e-5d1c0a8e4f17")

    assert isinstance(error, EntityNotFoundError)
    assert error.entity == "agent session"


def test_names_limits_when_raised() -> None:
    assert LiveLimitError(limit=4, sessions=()).limit == 4
    assert "Resume" in str(LogFullError("s-1"))
    assert MessageTooLargeError(size=70_000, limit=65_536).limit == 65_536
    assert StoreSequenceError("s-1", expected=3, got=5).expected == 3


def test_keeps_sessions_when_live_limit_error_built() -> None:
    open_ones = (
        LimitedSession(id="s-1", title="Fix the build", status=AgentSessionStatus.RUNNING),
        LimitedSession(id="s-2", title=None, status=AgentSessionStatus.WAITING_PERMISSION),
    )

    error = LiveLimitError(limit=2, sessions=open_ones)

    assert (error.limit, error.sessions) == (2, open_ones)
    assert LiveLimitError(limit=2, sessions=[]).sessions == ()
    assert asdict(open_ones[1]) == {"id": "s-2", "title": None, "status": "waiting_permission"}


def test_keeps_titles_out_of_message_and_repr_when_live_limit_error_built() -> None:
    title = "Fix the build in the payments module"
    session = LimitedSession(id="s-1", title=title, status=AgentSessionStatus.RUNNING)

    error = LiveLimitError(limit=1, sessions=(session,))

    assert title not in str(error)
    assert title not in repr(error)
    assert title not in repr(session)
    assert "s-1" in repr(session)


def test_names_reason_and_sizes_when_screenshot_refused() -> None:
    too_large = ScreenshotTooLargeError(size=6_000_000, limit=5_242_880)

    assert (too_large.size, too_large.limit) == (6_000_000, 5_242_880)
    assert InvalidScreenshotError("not a PNG").reason == "not a PNG"
