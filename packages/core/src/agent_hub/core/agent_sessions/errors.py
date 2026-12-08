"""The errors of agent sessions; ``api/rfc9457.py`` maps each to one problem (RT).

Messages name ids, limits and causes only: never conversation text, tool input or a path the
browser sent (privacy NFR). One exception: ``LiveLimitError`` carries the owner's own session
titles (a title can be a first prompt) in ``sessions``, for its 429 body only, shown to the owner
who already sees them in the session list (AC-11). Its message and every ``repr`` stay
title-free, so a log of the error never holds one.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from agent_hub.core.agent_sessions.agent_session import AgentSessionStatus
from agent_hub.core.errors import AgentHubError
from agent_hub.core.readmodels.read_ports import EntityNotFoundError


class AgentSessionNotFoundError(EntityNotFoundError):
    """No agent session has this id (404)."""

    def __init__(self, agent_session_id: str) -> None:
        super().__init__(entity="agent session", entity_id=agent_session_id)


class SessionTerminalError(AgentHubError):
    """The session has ended or failed; only Resume goes on (409)."""

    def __init__(self, agent_session_id: str, *, status: str) -> None:
        self.agent_session_id = agent_session_id
        self.status = status
        super().__init__(f"agent session {agent_session_id} is {status}; resume it to go on")


class SessionBusyError(AgentHubError):
    """An interrupt is pending: the next message waits for the turn's result (409)."""

    def __init__(self, agent_session_id: str) -> None:
        self.agent_session_id = agent_session_id
        super().__init__(f"agent session {agent_session_id} is ending its turn; try again")


class SessionLiveError(SessionBusyError):
    """The session is live: close it before deleting it (409, as a busy session)."""

    def __init__(self, agent_session_id: str) -> None:
        self.agent_session_id = agent_session_id
        AgentHubError.__init__(
            self, f"agent session {agent_session_id} is live; close it before deleting it"
        )


@dataclass(frozen=True)
class LimitedSession:
    """A live session the limit spared: busy or waiting for the owner (AC-11). The title stays
    out of its ``repr``."""

    id: str
    title: str | None = field(repr=False)
    status: AgentSessionStatus


class LiveLimitError(AgentHubError):
    """As many sessions as allowed are live, none of them free to end; close one first (429).
    ``sessions`` lists the live local sessions, so the owner sees what to close."""

    def __init__(self, *, limit: int, sessions: Sequence[LimitedSession] = ()) -> None:
        self.limit = limit
        self.sessions = tuple(sessions)
        super().__init__(f"at most {limit} live agent sessions; close one to start another")


class LogFullError(AgentHubError):
    """The session's log reached its cap (E12); only Resume goes on (409)."""

    def __init__(self, agent_session_id: str) -> None:
        self.agent_session_id = agent_session_id
        super().__init__(f"agent session {agent_session_id} log is full; Resume to go on")


class PermissionAnsweredError(AgentHubError):
    """The permission request was already answered; the first answer won (409)."""

    def __init__(self, request_id: str) -> None:
        self.request_id = request_id
        super().__init__(f"permission request {request_id} was already answered")


class UnknownPermissionError(AgentHubError):
    """No pending permission request has this id (404)."""

    def __init__(self, request_id: str) -> None:
        self.request_id = request_id
        super().__init__(f"no pending permission request {request_id}")


class InvalidDecisionError(AgentHubError):
    """The answer does not fit the request (E7: a suggestion not ``localSettings``, answers
    to a tool request, a mode outside a plan approval) (422)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"invalid permission answer: {reason}")


class InvalidWorkdirError(AgentHubError):
    """The workdir id is not one ``GET /workdirs`` lists for the project (422)."""

    def __init__(self, workdir_id: str) -> None:
        self.workdir_id = workdir_id
        super().__init__(f"no workdir {workdir_id!r} in this project")


class UnknownResumeError(AgentHubError):
    """The session to resume is not one ``GET /resumable`` lists for the workdir (422)."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        super().__init__(f"no resumable session {session_id!r} in this workdir")


class MessageTooLargeError(AgentHubError):
    """A message or prompt is over the UTF-8 byte limit (413)."""

    def __init__(self, *, size: int, limit: int) -> None:
        self.size = size
        self.limit = limit
        super().__init__(f"message of {size} bytes is over the {limit} byte limit")


class SessionsUnavailableError(AgentHubError):
    """Sessions cannot start on this machine: no ``claude``, or the extra not installed (503)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"agent sessions unavailable: {reason}")


class SessionsOffError(AgentHubError):
    """Session control is off in the container (L2) (404 ``agent-sessions-off``)."""

    def __init__(self) -> None:
        super().__init__("agent sessions are off in the container")


class CloudUnavailableError(AgentHubError):
    """The installed ``claude`` cannot start or follow up cloud sessions (501, guidance)."""

    def __init__(self, guidance: str) -> None:
        self.guidance = guidance
        super().__init__(f"cloud sessions unavailable: {guidance}")


class CloudFailedError(AgentHubError):
    """A cloud command failed or answered what cannot be read (502); ``step`` names it."""

    def __init__(self, step: str) -> None:
        self.step = step
        super().__init__(f"cloud command failed at {step}")


class CloudTimeoutError(AgentHubError):
    """A cloud command passed its deadline and was stopped (504)."""

    def __init__(self, *, seconds: int) -> None:
        self.seconds = seconds
        super().__init__(f"cloud command passed its {seconds} s deadline")


class StoreSequenceError(AgentHubError):
    """An append would leave a gap or repeat a ``seq``: the log stays gap-free."""

    def __init__(self, agent_session_id: str, *, expected: int, got: int) -> None:
        self.agent_session_id = agent_session_id
        self.expected = expected
        self.got = got
        super().__init__(f"agent session {agent_session_id}: expected seq {expected}, got {got}")


class InvalidScreenshotError(AgentHubError):
    """The screenshot is not valid base64 or not a PNG (422); ``reason`` is fixed text, never
    the data. ``pointer`` is the JSON pointer of its ``data`` in the request body."""

    def __init__(self, reason: str, *, pointer: str = "/screenshot/data") -> None:
        self.reason = reason
        self.pointer = pointer
        super().__init__(f"invalid screenshot: {reason}")


class ScreenshotTooLargeError(AgentHubError):
    """The decoded screenshot is over the byte limit (413)."""

    def __init__(self, *, size: int, limit: int) -> None:
        self.size = size
        self.limit = limit
        super().__init__(f"screenshot of {size} bytes is over the {limit} byte limit")


class InvalidMessageFileError(AgentHubError):
    """A message's file is not valid base64, or not what its media type says (422); ``reason``
    is fixed text, never the data. ``pointer`` is the JSON pointer of its ``data``."""

    def __init__(self, reason: str, *, pointer: str) -> None:
        self.reason = reason
        self.pointer = pointer
        super().__init__(f"invalid file: {reason}")


class MessageFileTooLargeError(AgentHubError):
    """A message's decoded file is over the byte limit (413)."""

    def __init__(self, *, size: int, limit: int) -> None:
        self.size = size
        self.limit = limit
        super().__init__(f"file of {size} bytes is over the {limit} byte limit")


class HubLocalInvalidError(AgentHubError):
    """The hub's ``hub.local.json`` cannot be read, or conflicts with ``hub.json``, so the
    credentials and environments it may declare are unknown: no driven session starts in that
    project (409, E-8, AM-13), and no scenario plan, start, pick or issue create runs (E-14).
    ``before`` names what waits for the fix (a session), else nothing is named."""

    def __init__(self, project: str, *, before: str | None = None) -> None:
        self.project = project
        waiting = f" before {before}" if before else ""
        super().__init__(
            f"project {project}: hub.local.json cannot be read or conflicts with hub.json, so the"
            f" credentials and environments it declares are unknown; fix it (hub doctor){waiting}"
        )


class SessionRestrictionError(AgentHubError):
    """An investigation session whose tool policy cannot be rebuilt: it is not reopened (409,
    E-13)."""

    def __init__(self, agent_session_id: str, reason: str) -> None:
        self.agent_session_id = agent_session_id
        self.reason = reason
        super().__init__(reason)


class RestrictionUnreadableError(SessionRestrictionError):
    """Whether a session is held to a restriction could not be told: its project's runs could
    not be read, or no registered hub names its project. A reopen is refused (fail closed,
    E-13), and a read of the session caches nothing (review round 4, Q1, Q2; round 5, Q2)."""


class SessionModeLockedError(AgentHubError):
    """A permission-mode change asked of a session held to a ``SessionRestriction`` (an
    investigation session, E-13, E-15): its mode stays as started, so the calls its policy
    allows keep asking (409)."""

    def __init__(self, agent_session_id: str) -> None:
        self.agent_session_id = agent_session_id
        super().__init__(f"agent session {agent_session_id}: its permission mode is fixed")


class HubRegistryUnreadableError(HubLocalInvalidError):
    """The hub registry cannot be read, so which hub (and credentials) a project has is
    unknown: no driven session starts (409, E-8)."""

    def __init__(self, project: str) -> None:
        self.project = project
        AgentHubError.__init__(
            self,
            f"project {project}: the hub registry cannot be read, so the hub's credentials are"
            " unknown; fix the registry (hub list) before starting a session",
        )
