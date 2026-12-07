"""Sessions that reopen after ``hub web`` restarts (ADR 0071): what each one was doing."""

from agent_hub.core.agent_sessions.records import Before


def before_of(*, requests: bool, turns: int, tasks: bool) -> Before:
    """What a session is doing: ``waiting`` on an open request, ``busy`` in a turn or task,
    else ``idle``."""
    if requests:
        return "waiting"
    if turns > 0 or tasks:
        return "busy"
    return "idle"
