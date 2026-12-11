"""``build_app``: the API as ``hub web`` serves it, wired to the real adapters.

The event store at ``settings.db_path`` (opened and upgraded here), the hook mapper and live
transcript tail of the collector, the hub registry at ``settings.registry_path`` and the hubs'
files read as ``hub doctor`` reads them, the read models folded on request, the change feed
the streams wait on, the learning reads and decisions, which open hub pull requests through
``hub_git`` (ADR 0024), and the hubs' workflows (the generator's discovery). Git config stays
with the caller (the CLI): ``read_git`` makes the git config reader of one hub folder, so the
branch prefix and author match ``hub doctor``.

The feature tickets read Linear through ``CachedTicketSnapshots`` (ADR 0025): ``TicketReaders``
gives its reader per request, None (not connected) when ``LINEAR_API_KEY`` is unset in
``environ``, whatever the hub's ``tracker.transport`` (ADR 0060); the key is read at call time and
never logged or shown. ``TicketWarmer`` keeps that cache warm while a tab is open (AGH-613), so the
Features list, which reads only the cache, shows Linear's tickets.

The agent sessions (AGH-165, ADR 0031) run over the Claude driver and cloud launcher of
``agent_hub.claude_sessions``, imported in ``claude_adapters`` alone: without the ``sessions``
extra the driver is ``UnavailableSessionDriver`` (P2). Their store is the same database's
agent-session tables; ``SessionRuntime`` sweeps and shuts them down with the app. Inside the
container (``settings.sessions_off``, L2) none of it is built.

The workflow-run commands (AC-213.19) start ``hub workflow run`` children through
``ProcessRunLauncher`` with ``environ`` (minus ``LINEAR_API_KEY``) and the web's database; like
the sessions, they are not built inside the container. So are the scenario writes (AGH-350
plan T12), which share the launcher and the run commands' lock; a finding's issue goes to the
hub's tracker (``tracker_client_of``). The scenario reads are always built.

An item's history (AGH-295) captures through one ``CaptureItemVersions`` shared by the reads
and the write step; a Restore writes through ``FileSystemHubItemWriter`` (or the
``item_writer`` given, for a fault test) as the hub's effective identity, the learning
decisions' ``hub_of`` (a hub without one refuses with ``no_author``, O2).
"""

import hashlib
import ipaddress
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from fastapi import FastAPI

from agent_hub.api.ac_check import AcCheckError, AcCheckRunner, ac_check_problem
from agent_hub.api.agent_session_runtime import (
    HubCredentials,
    SessionRuntime,
    UnavailableCloudLauncher,
    UnavailableSessionDriver,
)
from agent_hub.api.app import AppLifecycle, CombinedLifecycle, create_app
from agent_hub.api.change_feed import ChangeFeed, SystemTimer
from agent_hub.api.change_request_files import HubDecisionWriter
from agent_hub.api.connected_browsers import ConnectedBrowsers
from agent_hub.api.dependencies import ApiPorts
from agent_hub.api.discovery_files import HubDiscoveryFiles
from agent_hub.api.doctor_refresher import POLL_SECONDS, DaemonTicker, DoctorRefresher, Ticker
from agent_hub.api.feature_names import FILE_NAME as FEATURE_NAMES_FILE
from agent_hub.api.feature_names import FeatureNames
from agent_hub.api.linear_connection import (
    KEY_FILE_NAME,
    LinearConnection,
    LinearEnviron,
    LinearKeyFile,
)
from agent_hub.api.owner_signoff_files import HubEvalWriter, ProjectHubPaths
from agent_hub.api.owner_status_files import HubStatusWriter
from agent_hub.api.rfc9457 import (
    ProblemFactory,
    busy_problem,
    fts5_unavailable_problem,
    hub_conflict_problem,
    hub_invalid_problem,
    hub_registry_problem,
    invalid_cursor_problem,
    migration_problem,
    owner_signoff_problem,
)
from agent_hub.api.run_gate_kinds import RecordedGateKinds
from agent_hub.api.run_launcher import ProcessRunLauncher
from agent_hub.api.scenario_catalog import ScenarioCatalog, ScenarioCommands, TrackerOf
from agent_hub.api.scenario_investigation import (
    InvestigationRestrictions,
    ScenarioInvestigations,
)
from agent_hub.api.scheduled_starts_runtime import ScheduledStartsRuntime
from agent_hub.api.settings import ApiSettings, utc_now
from agent_hub.api.spool_import import SpoolImport
from agent_hub.api.start_ledger import FileStartLedger
from agent_hub.api.static_files import WEB_DIST
from agent_hub.api.ticket_snapshots import (
    READ_BUDGET_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    CachedTicketSnapshots,
)
from agent_hub.api.ticket_warmer import WARM_SECONDS, TicketWarmer
from agent_hub.api.workdir_listing import RegisteredWorkdirs
from agent_hub.collector.claude_hooks import ClaudeHookMapper
from agent_hub.collector.hook_spool import HookSpool
from agent_hub.collector.transcript_tail import TranscriptTail
from agent_hub.core.agent_sessions.cloud import CloudLauncher, CloudSessions
from agent_hub.core.agent_sessions.control import AgentSessionControl, WorkdirSource
from agent_hub.core.agent_sessions.driver import SessionDriver
from agent_hub.core.agent_sessions.links import AgentSessionLinks, ObservedSessionLookup
from agent_hub.core.agent_sessions.repo_changes import RepoChangesReader
from agent_hub.core.agent_sessions.store import AgentSessionStore
from agent_hub.core.environment_discovery.environment_discoveries import EnvironmentDiscoveries
from agent_hub.core.features.change_request_decision import DecideChangeRequest
from agent_hub.core.features.owner_signoff import OwnerSignOffError, SignOffOwnerSteps
from agent_hub.core.features.owner_status import SetOwnerStatus
from agent_hub.core.features.ticket_snapshots import (
    SnapshotRequest,
    TicketSnapshots,
    TrackerTransport,
)
from agent_hub.core.hub_config.effective_identity import (
    GitReader,
    IdentityKey,
    IdentityValues,
    resolve_identity,
)
from agent_hub.core.hub_config.local_config import LocalConfig
from agent_hub.core.hub_config.model import HubConfig
from agent_hub.core.hubs.hub_document import read_hub_document
from agent_hub.core.hubs.hub_read_models import HubFilesReadModels, ProjectActivitySource
from agent_hub.core.hubs.hub_registry import (
    HubConflictError,
    HubFileReader,
    HubInvalidError,
    HubRegistry,
    HubRegistryError,
)
from agent_hub.core.ingestion.ingest_events import IngestEvents
from agent_hub.core.ingestion.ingest_hook import IngestHook
from agent_hub.core.ingestion.ingestion_status import IngestionCounters
from agent_hub.core.item_versions.capture_item_versions import CaptureItemVersions
from agent_hub.core.item_versions.hub_item_writer import HubItemWriter
from agent_hub.core.item_versions.item_version import VersionAuthor
from agent_hub.core.item_versions.publish_draft import PublishDraft
from agent_hub.core.item_versions.read_item_versions import ReadItemVersions
from agent_hub.core.item_versions.record_and_write import AuthorLookup, NoAuthor, RecordAndWrite
from agent_hub.core.item_versions.restore_and_publish import RestoreAndPublish
from agent_hub.core.item_versions.restore_item_version import RestoreItemVersion
from agent_hub.core.item_versions.version_store import ItemVersionStore
from agent_hub.core.knowledge.knowledge_index import KnowledgeIndex
from agent_hub.core.knowledge.knowledge_reads import KnowledgeSources, ReadKnowledge
from agent_hub.core.knowledge.sync_knowledge import KnowledgeCheckoutError
from agent_hub.core.learnings.brain_change_requests import BrainChangeRequests, CommitAuthor
from agent_hub.core.learnings.decide_learning import DecideLearning
from agent_hub.core.learnings.learning_ports import LearningHub
from agent_hub.core.learnings.read_learnings import (
    HUB_NOT_REGISTERED,
    ReadLearnings,
    UnavailableHub,
)
from agent_hub.core.readmodels.cursor import InvalidCursorError
from agent_hub.core.readmodels.event_read_models import FoldedEventReadModels
from agent_hub.core.readmodels.read_ports import HubReadModels
from agent_hub.core.readmodels.settings_view import SettingsView
from agent_hub.core.redaction.redact import KINDS as REDACTION_KINDS
from agent_hub.core.schedules.scheduled_starts import EventSource, StartScheduledRuns
from agent_hub.core.screens.screen_reads import ScreenReads
from agent_hub.core.sessions.pricing import PRICES, PRICES_AS_OF
from agent_hub.core.sessions.session_label import LabelRules
from agent_hub.core.skills.skill_reads import SkillUsageSource
from agent_hub.core.tracker.tracker_client import TrackerClient
from agent_hub.core.tracker.tracker_reader import TrackerReader
from agent_hub.core.workflows.gate_decisions import DecideWorkflowGate, WorkflowGates
from agent_hub.core.workflows.launch import ControlWorkflowRun, RunGuard, StartWorkflowRun
from agent_hub.core.workflows.workflow_reads import (
    ListedWorkflowSource,
    ProjectHubs,
    ReadWorkflows,
)
from agent_hub.generator.hub_item_writer import FileSystemHubItemWriter
from agent_hub.generator.registered_hub_files import GitReaderFactory, HubFileSystem
from agent_hub.generator.workflow_source import DiscoveredWorkflowSource
from agent_hub.hub_git.brain_change_requests import GitBrainChangeRequests
from agent_hub.hub_git.git_runner import GitRunner
from agent_hub.hub_git.github_events import GhEventSource
from agent_hub.hub_git.knowledge_checkout import GitKnowledgeCheckout
from agent_hub.hub_git.repo_changes import GitRepoChanges
from agent_hub.storage.agent_session_store import open_agent_session_store
from agent_hub.storage.errors import Fts5UnavailableError, MigrationError
from agent_hub.storage.event_store import DatabaseBusyError, SqliteEventStore, open_event_store
from agent_hub.storage.hub_registry import JsonHubRegistry
from agent_hub.storage.item_version_store import open_item_version_store
from agent_hub.storage.knowledge_index import SqliteKnowledgeIndex, open_knowledge_index
from agent_hub.tracker_linear.graphql import LinearGraphqlTrackerClient
from agent_hub.tracker_linear.graphql_reader import LinearGraphqlTrackerReader
from agent_hub.tracker_linear.graphql_transport import LINEAR_API_KEY_VARIABLE, Post
from agent_hub.tracker_linear.mcp import McpTrackerClient

# The errors of the wired adapters, each answered by its problem (API.md "Error mapping").
COMPOSED_PROBLEMS: Mapping[type[Exception], ProblemFactory] = {
    OwnerSignOffError: owner_signoff_problem,
    AcCheckError: ac_check_problem,
    DatabaseBusyError: busy_problem,
    InvalidCursorError: invalid_cursor_problem,
    HubInvalidError: hub_invalid_problem,
    HubConflictError: hub_conflict_problem,
    HubRegistryError: hub_registry_problem,
    Fts5UnavailableError: fts5_unavailable_problem,
    MigrationError: migration_problem,
}


# How long a hub's facts (hub.json, hub.local.json, git config) and a hub's action availability
# (up to three child processes) are reused before they are read again.
HUB_FACTS_SECONDS: Final = 5.0
AVAILABILITY_SECONDS: Final = 10.0
NO_AUTHOR: Final = "No commit author for this hub (set author_name and author_email)"
HUB_CONFIG_INVALID: Final = "Hub config is invalid"
HUB_LOCAL_INVALID: Final = "hub.local.json is invalid"
_IDENTITY_KEYS: Final = tuple(IdentityKey)


def default_projects_root() -> Path:
    """Where Claude Code keeps its transcripts: ``~/.claude/projects``."""
    return Path.home() / ".claude" / "projects"


class _HubPaths:
    """A project's hub path for "How to decide"; None when no valid registered hub names it.

    Bound after the hub read models exist, which themselves read the event read models. Asked
    on every fold of the events, so it reads only where the hubs are (``project_hubs``), never
    a project's detail, whose lock state may run the doctor over a hub's whole tree.
    """

    def __init__(self) -> None:
        self.hubs: ProjectHubs | None = None

    def __call__(self, project: str) -> str | None:
        if self.hubs is None:
            return None
        try:
            return next((path for name, path in self.hubs.project_hubs() if name == project), None)
        except HubRegistryError:
            return None


class _ObservedSessions:
    """``ObservedSessionLookup`` over the event read models (D2); bound once they exist,
    since they are built with the agent sessions' links."""

    def __init__(self) -> None:
        self.events: FoldedEventReadModels | None = None

    def observed(self, pairs: Iterable[tuple[str, str]]) -> frozenset[tuple[str, str]]:
        return frozenset() if self.events is None else self.events.observed(pairs)


def _no_git(_keys: frozenset[str]) -> Mapping[str, str]:
    return {}


def _files_only(_hub_path: str) -> GitReader:
    return _no_git


@dataclass(frozen=True, slots=True)
class _HubFacts:
    """What the learning actions and the session labels need of one project's hub."""

    hub: LearningHub | UnavailableHub
    label_rules: LabelRules | None
    transport: TrackerTransport | None = None


_UNREGISTERED: Final = _HubFacts(hub=UnavailableHub(reason=HUB_NOT_REGISTERED), label_rules=None)


class RegisteredHubFacts:
    """Each project's hub as the registry and its files name it, reread every ``ttl`` seconds.

    ``hub_of`` is the hub a learning decision acts on (``hub.json`` with ``hub.local.json``,
    else git config, for the author and branch prefix: ADR 0016), or why it cannot act;
    ``label_rules_of`` the tracker teams and branch prefix a session's issue is read with;
    ``tracker_transport_of`` the hub's ``tracker.transport``. When
    two hubs name a project, the first valid one registered wins, as in the hub read models.
    """

    def __init__(
        self,
        *,
        registry: HubRegistry,
        reader: HubFileReader,
        running_version: str,
        read_git: Callable[[str], GitReader] = _files_only,
        ttl: float = HUB_FACTS_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._registry = registry
        self._reader = reader
        self._running = running_version
        self._read_git = read_git
        self._ttl = ttl
        self._clock = clock
        self._guard = threading.Lock()
        self._read_at: float | None = None
        self._facts: Mapping[str, _HubFacts] = {}

    def hub_of(self, project: str) -> LearningHub | UnavailableHub:
        """The project's hub for a learning decision, or why there is none."""
        return self._current().get(project, _UNREGISTERED).hub

    def label_rules_of(self, project: str) -> LabelRules | None:
        """The project's tracker teams and branch prefix; None when no valid hub names it."""
        return self._current().get(project, _UNREGISTERED).label_rules

    def tracker_transport_of(self, project: str) -> TrackerTransport | None:
        """The project's ``tracker.transport``; None when no valid hub names it."""
        return self._current().get(project, _UNREGISTERED).transport

    def _current(self) -> Mapping[str, _HubFacts]:
        with self._guard:
            now = self._clock()
            if self._read_at is None or now - self._read_at >= self._ttl:
                self._facts = self._read()
                self._read_at = now
            return self._facts

    def _read(self) -> dict[str, _HubFacts]:
        try:
            entries = self._registry.entries()
        except HubRegistryError:
            return {}
        valid: dict[str, _HubFacts] = {}
        invalid: dict[str, _HubFacts] = {}
        for entry in entries:
            document = read_hub_document(
                self._reader.read_hub_json(entry.path), running_version=self._running
            )
            config = document.config
            if config is None:
                if document.project is not None and document.project not in invalid:
                    hub = UnavailableHub(reason=HUB_CONFIG_INVALID, path=entry.path)
                    invalid[document.project] = _HubFacts(hub=hub, label_rules=None)
            elif config.project.name not in valid:
                valid[config.project.name] = self._facts_of(entry.path, config)
        return invalid | valid

    def _facts_of(self, hub_path: str, config: HubConfig) -> _HubFacts:
        transport = config.tracker.transport
        local = self._reader.read_local(hub_path)
        if not isinstance(local, LocalConfig):
            rules = LabelRules(
                teams=config.tracker.team_keys, branch_prefix=config.project.branch_prefix or ""
            )
            return _HubFacts(
                hub=UnavailableHub(reason=HUB_LOCAL_INVALID, path=hub_path),
                label_rules=rules,
                transport=transport,
            )
        values = resolve_identity(
            local=IdentityValues.of(local.project),
            hub=IdentityValues.of(config.project),
            keys=_IDENTITY_KEYS,
            read_git=self._read_git(hub_path),
        ).values
        prefix = values[IdentityKey.BRANCH_PREFIX]
        branch_prefix = "" if prefix is None else prefix.value
        rules = LabelRules(teams=config.tracker.team_keys, branch_prefix=branch_prefix)
        name, email = values[IdentityKey.AUTHOR_NAME], values[IdentityKey.AUTHOR_EMAIL]
        if name is None or email is None:
            return _HubFacts(
                hub=UnavailableHub(reason=NO_AUTHOR, path=hub_path),
                label_rules=rules,
                transport=transport,
            )
        hub = LearningHub(
            project=config.project.name,
            path=hub_path,
            hub_repo=config.project.hub_repo,
            default_branch=config.project.default_branch,
            branch_prefix=branch_prefix,
            author=CommitAuthor(name=name.value, email=email.value),
        )
        return _HubFacts(hub=hub, label_rules=rules, transport=transport)


def item_author_of(hub_of: Callable[[str], LearningHub | UnavailableHub]) -> AuthorLookup:
    """Who an item write is by: the project's hub's effective identity, the one a learning
    decision commits as (ADR 0016), or why there is none (``no_author``, O2)."""

    def author_of(project: str) -> VersionAuthor | NoAuthor:
        hub = hub_of(project)
        if isinstance(hub, UnavailableHub):
            return NoAuthor(reason=hub.reason)
        return VersionAuthor(name=hub.author.name, email=hub.author.email)

    return author_of


def decider_of(
    hub_of: Callable[[str], LearningHub | UnavailableHub],
) -> Callable[[str], str | None]:
    """Who decides a change request in hub web: the person the project's hub commits as (the
    item writes' author, ADR 0016), None when the hub names none."""
    author_of = item_author_of(hub_of)

    def decider(project: str) -> str | None:
        author = author_of(project)
        return author.name if isinstance(author, VersionAuthor) else None

    return decider


def _item_writes(  # noqa: PLR0913 - the shared write step's ports, all keyword-only
    versions: ItemVersionStore,
    *,
    reader: HubFileReader,
    writer: HubItemWriter,
    author_of: AuthorLookup,
    clock: Callable[[], datetime],
    capture: CaptureItemVersions,
    hubs: HubFilesReadModels,
    workflows: ReadWorkflows,
) -> RestoreAndPublish:
    """Restore and Publish over one ``RecordAndWrite``: one write at a time in the app."""
    step = RecordAndWrite(
        versions, reader=reader, writer=writer, author_of=author_of, clock=clock, capture=capture
    )
    return RestoreAndPublish(
        restore=RestoreItemVersion(
            versions, toolkit_units=hubs, workflow_units=workflows, step=step
        ),
        publish=PublishDraft(step, writer=writer, reader=reader, toolkit_units=hubs, catalog=hubs),
        step=step,
    )


class CachedAvailability:
    """``BrainChangeRequests.availability`` per hub, reused for ``ttl`` seconds.

    A check spawns up to three processes; a learnings list asks it once per project. The
    decision itself checks again, uncached, before it acts.
    """

    def __init__(
        self,
        check: Callable[[str], str | None],
        *,
        ttl: float = AVAILABILITY_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._check = check
        self._ttl = ttl
        self._clock = clock
        self._guard = threading.Lock()
        self._seen: dict[str, tuple[float, str | None]] = {}

    def __call__(self, hub_path: str) -> str | None:
        now = self._clock()
        with self._guard:
            seen = self._seen.get(hub_path)
        if seen is not None and now - seen[0] < self._ttl:
            return seen[1]
        reason = self._check(hub_path)
        with self._guard:
            self._seen[hub_path] = (now, reason)
        return reason


class TicketReaders:
    """The ``reader_of`` of ``CachedTicketSnapshots``: ``reader``, or None when not connected.

    Not connected: ``LINEAR_API_KEY`` is unset or empty in ``environ`` (the environment, then
    Settings' key file). A hub whose ``tracker.transport`` is ``mcp`` is still read through
    GraphQL when a key is there: the transport is how the hub's agents reach Linear, and hub web
    never reads through MCP. The key is read on every call, so a key set while ``hub web`` runs
    takes effect at once; no network here, and the key is only tested for presence.
    """

    def __init__(
        self, facts: RegisteredHubFacts, *, environ: Mapping[str, str], reader: TrackerReader
    ) -> None:
        self._facts = facts
        self._environ = environ
        self._reader = reader

    def __call__(self, request: SnapshotRequest) -> TrackerReader | None:
        if not self._environ.get(LINEAR_API_KEY_VARIABLE):
            return None
        return self._reader


def ticket_snapshots(
    facts: RegisteredHubFacts,
    *,
    environ: Mapping[str, str] | None = None,
    linear_post: Post | None = None,
    tracker_reader: TrackerReader | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> CachedTicketSnapshots:
    """The feature tickets' cache over Linear's GraphQL reader (``tracker_reader`` in tests).

    ``environ`` defaults to this process's environment, read at call time; ``linear_post`` is
    the reader's HTTP transport (default ``urllib``); ``clock`` times the cache (the app's).
    """
    env: Mapping[str, str] = os.environ if environ is None else environ
    reader = (
        LinearGraphqlTrackerReader(
            environ=env,
            post=linear_post,
            timeout_s=REQUEST_TIMEOUT_SECONDS,
            deadline_s=READ_BUDGET_SECONDS,
        )
        if tracker_reader is None
        else tracker_reader
    )
    return CachedTicketSnapshots(TicketReaders(facts, environ=env, reader=reader), clock=clock)


def tracker_client_of(environ: Mapping[str, str], linear_environ: Mapping[str, str]) -> TrackerOf:
    """A hub's tracker client for a finding's issue, given its effective config (``hub.json``
    with ``hub.local.json`` over it, so a local ``tracker.transport`` wins): for transport
    ``mcp``, the Linear MCP server through ``claude -p`` in the hub, with ``environ``; else
    Linear's GraphQL API with ``LINEAR_API_KEY`` from ``linear_environ`` (the environment, then
    Settings' key file), None when no key is there (not connected). The key is read at call
    time, never shown."""

    def of(config: HubConfig, hub_path: str) -> TrackerClient | None:
        if config.tracker.transport == "mcp":
            return McpTrackerClient(environ=environ, cwd=Path(hub_path))
        if not linear_environ.get(LINEAR_API_KEY_VARIABLE):
            return None
        return LinearGraphqlTrackerClient(environ=linear_environ)

    return of


def key_digest(linear_environ: Mapping[str, str]) -> Callable[[], str | None]:
    """The ticket warmer's ``key_digest``: the SHA-256 of the key the reader would send now
    (``LINEAR_API_KEY`` in ``linear_environ``, the environment, then Settings' key file), None
    without one. A key saved in Settings changes it, which ``LinearEnviron.source()`` would not;
    the digest is only compared, never logged."""

    def digest() -> str | None:
        key = linear_environ.get(LINEAR_API_KEY_VARIABLE)
        if not key:
            return None
        return hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()

    return digest


def workflow_source_of(hub_path: str) -> ListedWorkflowSource:
    """The workflows of the hub at ``hub_path``: its ``workflows/``, then the built-ins."""
    return DiscoveredWorkflowSource(Path(hub_path))


def default_brain_changes() -> BrainChangeRequests:
    """The ``hub_git`` adapter with this process's environment (``AGENT_HUB_IN_CONTAINER=1``
    makes every hub read-only)."""
    return GitBrainChangeRequests(GitRunner())


def claude_adapters(environ: Mapping[str, str]) -> tuple[SessionDriver, CloudLauncher]:
    """The Claude driver and cloud launcher over ``environ`` (the children's environment), or
    their unavailable stand-ins when the ``sessions`` extra is not installed (P2)."""
    try:
        from agent_hub.claude_sessions.cloud_launcher import ClaudeCloudLauncher  # noqa: PLC0415
        from agent_hub.claude_sessions.sdk_driver import ClaudeSdkSessionDriver  # noqa: PLC0415
    except ImportError:
        return UnavailableSessionDriver(), UnavailableCloudLauncher()
    return ClaudeSdkSessionDriver(environ=environ), ClaudeCloudLauncher(environ=environ)


def claude_session_title() -> Callable[[str, str], str | None] | None:
    """What reads the title Claude Code gave a session (its ``ai-title`` or ``/rename``), or
    None when the ``sessions`` extra is not installed (P2)."""
    try:
        from agent_hub.claude_sessions.resumable import session_title  # noqa: PLC0415
    except ImportError:
        return None
    return session_title


def web_url(settings: ApiSettings) -> str:
    """The URL the children reach ``hub web`` at (``AGENT_HUB_WEB_URL``): the bound address
    and port, an IPv6 one in brackets; a bind on every address (the container's) is reached at
    127.0.0.1."""
    host = settings.bound_host
    if ipaddress.ip_address(host).is_unspecified:
        host = "127.0.0.1"
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{settings.port}"


@dataclass(frozen=True)
class AgentSessionWiring:
    """The agent-session use cases of one app, the links into the session views, and the
    runtime that sweeps and stops them with the app."""

    control: AgentSessionControl
    cloud: CloudSessions
    links: AgentSessionLinks
    runtime: SessionRuntime
    credentials: HubCredentials | None = None
    investigations: ScenarioInvestigations | None = None


def wire_agent_sessions(  # noqa: PLR0913 -- the use cases' ports, all injected
    settings: ApiSettings,
    *,
    store: AgentSessionStore,
    workdirs: WorkdirSource,
    driver: SessionDriver,
    launcher: CloudLauncher,
    url: str,
    observed_sessions: ObservedSessionLookup | None = None,
    session_title: Callable[[str, str], str | None] | None = None,
    repo_changes: RepoChangesReader | None = None,
    credentials: HubCredentials | None = None,
    hub_files: HubFileReader | None = None,
) -> AgentSessionWiring:
    """``AgentSessionControl``, ``CloudSessions`` and ``AgentSessionLinks`` over ``driver``,
    ``launcher`` and ``store``; the children get ``AGENT_HUB_WEB_URL=url`` (never the token).
    ``observed_sessions`` fills each agent session's ``observed_session_id``; ``session_title``
    names a driven session after the title Claude Code gave it; ``repo_changes`` reads the
    session's repositories against their base branch (``hub_git``); ``credentials`` names what
    each project's hub declares, which no session keeps (AM-13), and holds the investigation
    sessions of paused scenario runs (their restriction rebuilt on a reopen, E-13);
    ``hub_files`` reads the hub's settings files, whose allow rules an unrestricted session
    gets (ADR 0070; none when not given)."""
    restrictions = None if credentials is None else InvestigationRestrictions(credentials)
    control = AgentSessionControl(
        driver,
        store,
        workdirs=workdirs,
        clock=settings.clock,
        limits=settings.limits,
        environment_extra={"AGENT_HUB_WEB_URL": url},
        observed_sessions=observed_sessions,
        session_title=session_title,
        repo_changes=repo_changes,
        hidden_environment=None if credentials is None else credentials.names,
        restriction_of=None if restrictions is None else restrictions.restriction_of,
        temp_dir=os.path.realpath(tempfile.gettempdir()),
        hub_settings=None if hub_files is None else hub_files.read_skill_file,
    )
    cloud = CloudSessions(
        launcher=launcher,
        store=store,
        capabilities=driver.capabilities,
        clock=settings.clock,
        limits=settings.limits,
    )
    return AgentSessionWiring(
        control=control,
        cloud=cloud,
        links=AgentSessionLinks(control.live_link, store),
        runtime=SessionRuntime(control, store, clock=settings.clock),
        credentials=credentials,
        investigations=None
        if restrictions is None
        else ScenarioInvestigations(control=control, restrictions=restrictions),
    )


def _event_read_models(
    store: SqliteEventStore,
    settings: ApiSettings,
    *,
    hub_paths: _HubPaths,
    label_rules_of: Callable[[str], LabelRules | None],
    sessions: AgentSessionWiring | None,
) -> FoldedEventReadModels:
    return FoldedEventReadModels(
        store,
        now=settings.clock,
        hub_path_of=hub_paths,
        prices=PRICES,
        label_rules_of=label_rules_of,
        agent_session_links_of=None if sessions is None else sessions.links.links_of,
    )


def hub_read_models(  # noqa: PLR0913 - the hub reads' ports, all keyword-only
    settings: ApiSettings,
    *,
    registry: HubRegistry,
    reader: HubFileReader,
    activity: ProjectActivitySource,
    usage: SkillUsageSource,
    ticket_snapshots: TicketSnapshots | None,
    capture: CaptureItemVersions | None = None,
    read_git: Callable[[str], GitReader] = _files_only,
) -> HubFilesReadModels:
    """The hub read models of ``hub web``: ``activity`` and ``usage`` are the event read models
    (the project cards' numbers, the Skills tab's 30-day counts); ``capture`` records the units
    the Toolkit reads show (AGH-295)."""
    return HubFilesReadModels(
        registry=registry,
        reader=reader,
        activity=activity,
        running_version=settings.running_version,
        settings=SettingsView(
            db_path=str(settings.db_path),
            registry_path=str(settings.registry_path),
            port=settings.port,
            running_version=settings.running_version,
            redaction_kinds=REDACTION_KINDS,
            prices_as_of=PRICES_AS_OF if PRICES else None,
        ),
        clock=settings.clock,
        ticket_snapshots=ticket_snapshots,
        usage=usage,
        capture=capture,
        read_git=read_git,
    )


def build_app(
    settings: ApiSettings,
    *,
    projects_root: Path | None = None,
    read_git: GitReaderFactory | None = None,
    web_dist: Path = WEB_DIST,
    brain_changes: BrainChangeRequests | None = None,
    environ: Mapping[str, str] | None = None,
    linear_post: Post | None = None,
    tracker_reader: TrackerReader | None = None,
    session_driver: SessionDriver | None = None,
    cloud_launcher: CloudLauncher | None = None,
    item_writer: HubItemWriter | None = None,
    event_source: EventSource | None = None,
    hub_reader: HubFileReader | None = None,
    refresh_ticker: Ticker | None = None,
    warm_ticker: Ticker | None = None,
    spool_folder: Path | None = None,
) -> FastAPI:
    """The app of ``hub web``: every route wired to the real adapters.

    ``projects_root`` is Claude Code's transcripts folder (default ``~/.claude/projects``):
    the live tail reads only under it. ``spool_folder`` holds the hook sensor's spool, which
    the app imports through the hook route's ``IngestHook`` when it starts (``SpoolImport``);
    None (the default) imports nothing. ``brain_changes`` opens the learning decisions' hub pull
    requests (default: ``git`` and ``gh`` through ``hub_git``). The tickets route reads Linear
    with ``LINEAR_API_KEY`` from ``environ`` (default this process's environment, read at call
    time) through ``linear_post`` (default ``urllib``), or ``tracker_reader`` when given (tests).
    The agent sessions run on ``session_driver`` and ``cloud_launcher`` (default
    ``claude_adapters`` over ``environ``); none is built when ``settings.sessions_off``.
    A Restore or a Publish writes through ``item_writer`` (default ``FileSystemHubItemWriter``).
    The scheduled and event starts (ADR 0048) poll GitHub through ``event_source`` (default
    ``GhEventSource`` over ``environ``); like the run launcher, none is built when
    ``settings.sessions_off``.
    The hubs' files are read through ``hub_reader`` (default ``HubFileSystem``). The doctor runs
    only in the background part (``DoctorRefresher``, AGH-608), with the sessions on and off,
    ticked by ``refresh_ticker`` (default a ``DaemonTicker`` every ``POLL_SECONDS``). The ticket
    warmer (``TicketWarmer``, AGH-613), also with the sessions on and off, keeps the tickets'
    cache warm while a tab holds the global stream open (``ConnectedBrowsers``, whose first
    open wakes it), ticked by ``warm_ticker`` (default a ``DaemonTicker`` every
    ``WARM_SECONDS``).
    The lifespan starts the parts in order, the spool's import first, and stops them last
    started first: the ticket warmer, the background doctor, the scheduled starts, the agent
    sessions' shutdown, then the stores close. Neither background part's stop waits for a read
    in progress, so the stores can close under it: they read hub files (registry, ``hub.json``,
    ``hub.lock``, the doctor's reads, feature folders, git) and Linear only, never a store.
    ``DatabaseAccessError`` when the store cannot be opened.
    """
    store = open_event_store(settings.db_path)
    counters = IngestionCounters(clock=settings.clock)
    tail = TranscriptTail(projects_root or default_projects_root())
    ingest = IngestHook(store, ClaudeHookMapper(), tail, status=counters)
    hub_paths = _HubPaths()
    reader = hub_reader or (
        HubFileSystem() if read_git is None else HubFileSystem(read_git=read_git)
    )
    versions = open_item_version_store(settings.db_path)
    capture = CaptureItemVersions(versions, reader, settings.clock)
    registry = JsonHubRegistry(settings.registry_path)
    facts = RegisteredHubFacts(
        registry=registry,
        reader=reader,
        running_version=settings.running_version,
        read_git=_files_only if read_git is None else read_git,
    )
    observed = _ObservedSessions()
    agent_store = None if settings.sessions_off else open_agent_session_store(settings.db_path)
    sessions = _agent_sessions(
        settings,
        store=agent_store,
        registry=registry,
        reader=reader,
        environ=environ,
        session_driver=session_driver,
        cloud_launcher=cloud_launcher,
        observed_sessions=observed,
    )
    events = _event_read_models(
        store,
        settings,
        hub_paths=hub_paths,
        label_rules_of=facts.label_rules_of,
        sessions=sessions,
    )
    observed.events = events
    key_file = LinearKeyFile(settings.registry_path.parent / KEY_FILE_NAME)
    linear_environ = LinearEnviron(os.environ if environ is None else environ, key_file)
    snapshots = ticket_snapshots(
        facts,
        environ=linear_environ,
        linear_post=linear_post,
        tracker_reader=tracker_reader,
        clock=settings.clock,
    )
    hubs = hub_read_models(
        settings,
        registry=registry,
        reader=reader,
        activity=events,
        usage=events,
        ticket_snapshots=snapshots,
        capture=capture,
        read_git=_files_only if read_git is None else read_git,
    )
    hub_paths.hubs = hubs
    changes = default_brain_changes() if brain_changes is None else brain_changes
    learning_reads = ReadLearnings(
        events, reader, hub_of=facts.hub_of, availability=CachedAvailability(changes.availability)
    )
    workflows = ReadWorkflows(hubs, workflow_source_of, capture=capture)
    # A gate the definition lacks is classified by the run's own record (AM-14, P-6).
    gates = WorkflowGates(events, hubs, workflows, kinds=RecordedGateKinds())
    guard = None
    run_starts = None
    scheduler = None
    scenario_reads = ScenarioCatalog(
        credentials=HubCredentials(
            registry=registry, reader=reader, running_version=settings.running_version
        ),
        runs=events,
    )
    scenario_commands = None
    if not settings.sessions_off:
        env: Mapping[str, str] = os.environ if environ is None else environ
        launcher = ProcessRunLauncher(db_path=settings.db_path, environ=env)
        # One guard for both, so a start and a resume of one issue never race.
        guard = RunGuard(events, launcher)
        run_starts = StartWorkflowRun(workflows, guard)
        scheduler = ScheduledStartsRuntime(
            StartScheduledRuns(
                hubs=hubs,
                plans=workflows,
                ledger=FileStartLedger(),
                events=GhEventSource(environ=env) if event_source is None else event_source,
                start=run_starts,
            ),
            clock=settings.clock,
        )
        scenario_commands = ScenarioCommands(
            catalog=scenario_reads,
            launcher=launcher,
            lock=guard.lock,
            tracker_of=tracker_client_of(env, linear_environ),
            today=lambda: settings.clock().astimezone().date(),
        )
    knowledge = _LazyKnowledgeIndex(settings.db_path)
    warm = (
        DaemonTicker(WARM_SECONDS, name="hub-ticket-warmer") if warm_ticker is None else warm_ticker
    )
    # The first tab to open gets the warmer's tick at once, not up to 30 s later.
    browsers = ConnectedBrowsers(on_first_open=warm.wake)
    ports = ApiPorts(
        event_read_models=events,
        hub_read_models=hubs,
        ingest_hook=ingest,
        event_reader=store,
        change_feed=ChangeFeed(store, timer=SystemTimer(settings.clock)),
        counters=counters,
        learning_reads=learning_reads,
        learning_decisions=DecideLearning(
            learning_reads,
            IngestEvents(store),
            changes,
            hub_of=facts.hub_of,
            today=settings.clock,
        ),
        agent_sessions=None if sessions is None else sessions.control,
        cloud_sessions=None if sessions is None else sessions.cloud,
        agent_session_links=None if sessions is None else sessions.links,
        workflow_reads=workflows,
        run_starts=run_starts,
        run_control=None if guard is None else ControlWorkflowRun(hubs, guard),
        workflow_gates=gates,
        gate_decisions=None if guard is None else DecideWorkflowGate(gates, guard),
        item_version_reads=ReadItemVersions(
            versions, reader=reader, toolkit_units=hubs, workflow_units=workflows, capture=capture
        ),
        item_version_writes=_item_writes(
            versions,
            reader=reader,
            writer=FileSystemHubItemWriter() if item_writer is None else item_writer,
            author_of=item_author_of(facts.hub_of),
            clock=settings.clock,
            capture=capture,
            hubs=hubs,
            workflows=workflows,
        ),
        owner_signoff=SignOffOwnerSteps(
            ProjectHubPaths(hubs), reader, HubEvalWriter(), clock=settings.clock
        ),
        owner_status=SetOwnerStatus(ProjectHubPaths(hubs), HubStatusWriter(), clock=settings.clock),
        change_request_decisions=None
        if guard is None
        else DecideChangeRequest(
            ProjectHubPaths(hubs),
            reader,
            writer=HubDecisionWriter(),
            guard=guard,
            decider=decider_of(facts.hub_of),
            clock=settings.clock,
        ),
        feature_names=FeatureNames(settings.registry_path.parent / FEATURE_NAMES_FILE),
        ac_checks=AcCheckRunner(hubs),
        environment_discoveries=None
        if sessions is None
        else EnvironmentDiscoveries(
            sessions.control, hubs, HubDiscoveryFiles(), clock=settings.clock
        ),
        scenario_investigations=None if sessions is None else sessions.investigations,
        knowledge_reads=_knowledge_reads(hubs, environ=environ, index=knowledge),
        scenario_reads=scenario_reads,
        scenario_commands=scenario_commands,
        linear=LinearConnection(
            linear_environ,
            key_file,
            clock=settings.clock,
            post=linear_post,
        ),
        browsers=browsers,
        screen_reads=ScreenReads(
            events,
            hubs,
            None if sessions is None else sessions.control,
            clock=settings.clock,
        ),
    )
    closers = [store.close, versions.close, knowledge.close]
    if agent_store is not None:
        closers.append(agent_store.close)
    refresher = DoctorRefresher(
        hubs,
        ticker=DaemonTicker(POLL_SECONDS, name="hub-doctor-refresh")
        if refresh_ticker is None
        else refresh_ticker,
    )
    warmer = TicketWarmer(
        hubs.ticket_requests,
        snapshots,
        browsers,
        ticker=warm,
        key_digest=key_digest(linear_environ),
        clock=settings.clock,
    )
    return create_app(
        settings,
        ports=ports,
        problems=COMPOSED_PROBLEMS,
        web_dist=web_dist,
        # First, so it stops last: the stores close after the sessions' shutdown writes and the
        # scheduler have ended. The background parts stop first, without waiting for a read.
        lifecycle=_lifecycle(
            _CloseOnStop(*closers),
            None if spool_folder is None else SpoolImport(HookSpool(spool_folder), ingest),
            None if sessions is None else sessions.runtime,
            scheduler,
            refresher,
            warmer,
        ),
    )


def _lifecycle(*parts: AppLifecycle | None) -> AppLifecycle | None:
    """The parts given, as one lifecycle; None when there is none."""
    present = [part for part in parts if part is not None]
    return CombinedLifecycle(*present) if present else None


class _CloseOnStop:
    """An ``AppLifecycle`` part that only stops: it calls each closer, in order."""

    def __init__(self, *closers: Callable[[], None]) -> None:
        self._closers = closers

    async def start(self) -> None:
        """Nothing to start."""

    def begin_exit(self) -> None:
        """Nothing to begin; the closers run at ``stop``."""

    async def stop(self) -> None:
        """Call each closer, in order."""
        for close in self._closers:
            close()


# Why a knowledge read fails when the server's PATH has no git (AGH-391's line, no prefix).
NO_GIT: Final = "git is not on PATH; install git"


class _LazyKnowledgeIndex:
    """The knowledge index in the web's database, opened by the first knowledge read and kept
    (P-10): ``build_app`` starts on a Python without FTS5, and an open that fails (no FTS5, the
    database busy) is tried again by the next read. ``close`` closes it and forgets it."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._index: SqliteKnowledgeIndex | None = None

    def __call__(self) -> KnowledgeIndex:
        with self._lock:
            if self._index is None:
                self._index = open_knowledge_index(self._db_path)
            return self._index

    def close(self) -> None:
        """Close the index when it was opened, and forget it: a later read opens it again."""
        with self._lock:
            if self._index is not None:
                self._index.close()
                self._index = None


def _knowledge_reads(
    hubs: HubReadModels, *, environ: Mapping[str, str] | None, index: _LazyKnowledgeIndex
) -> ReadKnowledge:
    """The knowledge search and backlinks over the registered hubs (AGH-393): each read lists the
    hub with ``git`` found on ``environ``'s ``PATH`` at that call, keyed by the registered hub's
    path (AM-6), in the lazily opened ``index``."""

    def sources(hub_path: str, repo_dirs: tuple[str, ...]) -> KnowledgeSources:
        env: Mapping[str, str] = os.environ if environ is None else environ
        found = shutil.which("git", path=env.get("PATH", os.defpath))
        if found is None:
            raise KnowledgeCheckoutError(NO_GIT)
        return GitKnowledgeCheckout(
            Path(hub_path), repo_dirs, git=os.path.abspath(found), environ=env
        )

    return ReadKnowledge(hubs, sources=sources, index=index)


def _agent_sessions(  # noqa: PLR0913 -- build_app's session options, passed on
    settings: ApiSettings,
    *,
    store: AgentSessionStore | None,
    registry: HubRegistry,
    reader: HubFileReader,
    environ: Mapping[str, str] | None,
    session_driver: SessionDriver | None,
    cloud_launcher: CloudLauncher | None,
    observed_sessions: ObservedSessionLookup,
) -> AgentSessionWiring | None:
    # build_app opens no store when the sessions are off (settings.sessions_off).
    if store is None:
        return None
    env: Mapping[str, str] = os.environ if environ is None else environ
    # The title is read from the CLI's own files, so only with the CLI's own driver.
    session_title = claude_session_title() if session_driver is None else None
    if session_driver is None or cloud_launcher is None:
        driver, launcher = claude_adapters(env)
        session_driver = session_driver or driver
        cloud_launcher = cloud_launcher or launcher
    return wire_agent_sessions(
        settings,
        store=store,
        workdirs=RegisteredWorkdirs(
            registry=registry, reader=reader, running_version=settings.running_version
        ),
        driver=session_driver,
        launcher=cloud_launcher,
        url=web_url(settings),
        observed_sessions=observed_sessions,
        session_title=session_title,
        repo_changes=GitRepoChanges(),
        credentials=HubCredentials(
            registry=registry, reader=reader, running_version=settings.running_version
        ),
        hub_files=reader,
    )
