from collections.abc import Sequence

import pytest

from agent_hub.core.testing.agent_session_store_fakes import InMemoryAgentSessionStore
from agent_hub.core.testing.read_model_builders import (
    a_log_record,
    an_agent_session,
    an_open_permission,
)


def test_refuses_session_when_id_taken_or_log_not_empty() -> None:
    store = InMemoryAgentSessionStore()
    store.create(an_agent_session(last_seq=0))

    with pytest.raises(ValueError, match="exists"):
        store.create(an_agent_session(last_seq=0))
    with pytest.raises(ValueError, match="last_seq"):
        store.create(an_agent_session(id="01929a4e-7a11-7c00-8a00-00000000a002", last_seq=3))


def test_drops_open_permission_when_stored() -> None:
    store = InMemoryAgentSessionStore()
    session = an_agent_session(last_seq=0, open_permission=an_open_permission())

    store.create(session)

    assert store.get(session.id).open_permission is None


class _GappedStore(InMemoryAgentSessionStore):
    """A store whose log is seeded as is, gaps included (a log ``append`` cannot write)."""

    def seed(self, agent_session_id: str, seqs: Sequence[int]) -> None:
        self._records[agent_session_id] = [a_log_record("text", seq=seq) for seq in seqs]


def test_reads_records_above_seq_when_log_has_gaps() -> None:
    store = _GappedStore()
    session = an_agent_session(last_seq=0)
    store.create(session)
    store.seed(session.id, [3, 7, 8, 12])

    pages = [[r.seq for r in store.records(session.id, after=a, limit=2)] for a in (0, 3, 9, 12)]

    assert pages == [[3, 7], [7, 8], [12], []]
