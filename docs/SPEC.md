# Initial spec — Hubs and agents platform

2026-09-27 · José Henrique Roquette. This repo file (`docs/SPEC.md`) is the source of truth; the claude.ai document is history.

## Vision and problem

The platform turns what a hub built by hand does for one project into a product that builds, runs and observes AI agent hubs for N projects. It also manages itself.

Today a hub built by hand can already bring together the right pieces: versioned memory (`brain/`), cross-repo rules (`AGENTS.md`), a multi-repo launcher (`agent`), a workflow plugin with delivery agents, a runner that takes a Linear issue to a PR (`agent_runner.py`), transcript mining, retro and benchmark. The problem is that everything is coupled to one project:

- **It is not reusable.** Repo names, the Linear team, the rules and the paths are hard-coded. A new project starts from scratch.
- **It is not visible.** What the agents do, decide and learn is scattered across JSONL transcripts, logs in `.agent-runs/`, `brain/_inbox/` and PRs. There is no single place to see it together, live or over time.
- **It is not governed.** The workflow (plan → approval → code → CI → PR) is implicit in text rules, hooks and scripts. It cannot be defined, versioned or compared across projects.

## Goals and non-goals

Success for v1 is recreating a hub built by hand through the platform without losing capability, and seeing on one screen what each agent did in a session.

**Goals**

1. **Create generic hubs.** One command builds the hub of any project (1 to N repos) with brain, rules, launcher, plugin and scripts.
2. **Define workflows as data.** Steps, gates, approvers and limits (turns, cost) are versioned in the hub, not scattered across text and scripts.
3. **Observe agents.** Show, live and in history, what each session did: task, repo, tools used, files touched, decisions and cost.
4. **Make knowledge visible.** Show what context the agent receives (rules, brain, memory), what it learned (learnings, inbox) and where each item came from.
5. **Audit the reasoning.** Reconstruct why a decision was made from the transcript: messages, reasoning summaries and tool calls.

**Non-goals (v1)**

- It is not a new agent or an LLM runtime. The platform orchestrates and observes Claude Code (and others later); it does not replace it.
  `hub web` can start and drive sessions of the user's own, installed Claude Code ([Defined directions](#defined-directions-2026-09-27) 4),
  as `hub run` already runs it; it implements no agent loop and calls no model itself.
- It is not a hosted multi-tenant service. v1 is local-first: a hub serves a team of developers who share one hub repo, each
  running the CLI and the hooks on their own machine or cloud session ([Team use and per-repo config](#team-use-and-per-repo-config)).
- It does not edit the brain on its own. It keeps the current hub's rule: agents propose in `_inbox/`, and the human decides.
- It does not promise to read the model's "mind". It shows what the transcript records, nothing more.
- It ships no infra client and no built-in action. A project drives its own system only through its own scripts
  (actions), under the access policy ([Scenarios and actions](#scenarios-and-actions-agh-350)).

## Core concepts

The model has nine entities. All of them already exist implicitly in a hub built by hand, and the platform only gives them a name and a schema.

| Concept | What it is | Today's equivalent in a hub built by hand |
| --- | --- | --- |
| Project | A product with 1 to N repos and a task tracker | `acme-market` (team `MKT` in Linear) |
| Hub | The project's control repo: rules, brain, workflows, plugin, scripts | `acme-market-hub` |
| Repo | A code repository managed by the hub, with its own `AGENTS.md` | `marketService`, `acme-market-ui` |
| Workflow | A sequence of steps with gates, approvers and limits | The states of `agent_runner.py` and the plugin's `/feature` |
| Agent | A role with instructions, tools and a model | Agents in `plugin/acme-workflow/agents/` |
| Session | One concrete execution of an agent, with transcript, cost and outcome | JSONL transcripts and `.agent-runs/*.jsonl` |
| WorkflowRun | One execution of a workflow; it contains the Sessions it starts ("run" is never a synonym for Session). A WorkflowRun of a scenario is always called a scenario run | One `agent_runner.py` pass from issue to PR |
| Brain | Curated, versioned knowledge, with provenance | `brain/` (index, now, decisions, learnings…) |
| Learning | Something learned in a session, proposed and then accepted or rejected | `brain/_inbox/` → `brain/learnings/` (team); `brain/auto/workspace/` (personal auto memory, gitignored, never committed) |

## Layer 1: hub generator (CLI)

A CLI creates and maintains hubs from a project configuration file. Everything that is project-specific today becomes a parameter or an optional module. The Phase 1 design (config contract, generation and sync, hooks, commands, releases, `hub doctor`) is indexed in [design/README.md](design/README.md).

The hub's logic lives in the `hub` CLI, versioned and tested in this repo; the generated hub holds files, `hub.json` and thin shims. A shim runs the CLI release pinned in `hub.json` (a semver git tag of this repo, no PyPI; the annotated tag is created by this repo's `release.yml` when the `/release` skill dispatches it after the owner's gate, [ADR 0013](adr/0013-release-by-git-tags.md), [ADR 0047](adr/0047-release-tag-by-workflow-dispatch.md)) through `uvx`, so no global install is needed and each hub on a machine can pin its own version. When `hub.lock` records the release commit (`platform_commit`) for the pinned version and repository, the shim runs that commit in one `uvx` call it `exec`s; any other lock, or none, keeps the tag and its two calls (a resolve step, then the real call); SessionStart's background refresh and cloud setup's cache warm-up choose the source the same way ([ADR 0054](adr/0054-pin-the-platform-release-by-commit.md)). Hooks are the exception: they stay Python 3.9 stdlib scripts that read `hub.json` through the stdlib reader rendered with them, never need the CLI, and fail open. SessionStart never waits for the CLI ([ADR 0055](adr/0055-session-start-brief-from-a-cache.md)): it injects the brief cache `.hub-cache/brief.json` when it is under 12 h old, headed with its age (`brief from 3 min ago`), else a mini brief naming why (`no brief cache`, `brief cache stale`, `brief cache unreadable`, or the last failed refresh's cause). When the cache is missing, unreadable or at least 5 min old, it starts one refresh in the background: the pinned `hub brief --write-cache`, in its own session with none of the hook's stdio, one at a time per hub (a non-blocking `flock` on `.hub-cache/refresh.lock`), within 60 s; a failed refresh writes `.hub-cache/refresh.json`. The folder ignores itself (its own `.gitignore`, `*`), so the hub stays clean in `git status`.

The generator renders a hub in memory as a `RenderedHub`: its files (`RenderedFile`) and its symlinks (`RenderedLink`, one per base or project plugin agent and skill under `.claude/agents/` and `.claude/skills/`), contract types in `agent_hub.core.hub_files`. Besides the base rules (with a short rule for text that people read) and the brain skeleton, it ships the managed base plugin `plugin/hub-workflow/` (agents, skills such as `plain-language`, hooks and their reader), the managed `.claude/settings.json` that runs those hooks (a base skill that only reads, or writes what stays local, is model-invocable; one that pushes, opens a PR, posts on one or writes the tracker is user-only, `disable-model-invocation: true`; and the `UserPromptSubmit` hook `prompt_skills.py` makes a skill the user names anywhere in a prompt run as if typed first, [ADR 0062](adr/0062-model-invocable-read-only-skills-and-skills-named-mid-message.md)), the seeded project plugin `plugin/<project>/` with its guard extension stub, the transcript mining, recall and retro metrics scripts, and the managed git hooks in `.githooks/` ([ADR 0061](adr/0061-hub-git-hooks-check-the-staged-commit.md); `hub sync` points `core.hooksPath` at them): `pre-commit` runs `hub doctor --staged`, which checks only what the commit stages, read from git's index (each staged file's hygiene, the staged features, a staged `hub.json`), with no download, so it runs inside the sandbox; `commit-msg` runs the base plugin's `hooks/commit_msg.py`, which refuses a message with AI attribution and, when `hub.json` names `project.author_email`, another author or committer (rule 1 outside a guarded session). The managed `.github/workflows/ci.yml` checks the same rule on each pull request (title, body and commits, again when edited), as the platform's own CI does, then clones each repo of `hub.json` at its default branch into `../<dir>` (read-only, with the repos read token when set: a GitHub App's, else `HUB_REPOS_READ_TOKEN`, never `AGENT_HUB_READ_TOKEN`; without one, a repo it cannot clone is skipped with a notice), so the doctor that `make check` runs after the golden step checks the repo rules such as `brain.leak` ([design/hub-adopt.md](design/hub-adopt.md#in-the-hubs-ci)).

`hub init` writes the rendered hub, a seeded `hub.json` and, last, `hub.lock` (v1), which records each managed file's SHA-256 and executable bit, each managed link's target and each seeded path. The init planner and the lock model are pure core code; the file adapter in `agent_hub.generator` reads the target tree and writes through temporary files in the same folder, never through a symlinked folder. `hub sync` reads the lock back, plans every path in core and applies the plan through the same adapter, `hub.lock` last ([design/hub-sync.md](design/hub-sync.md)). The lock can also record the commit the pinned release tag names (`platform_commit`) and the repository it was read from (`platform_repository`): `hub sync` looks it up once per pin change, and `hub doctor` checks it against the tag ([ADR 0054](adr/0054-pin-the-platform-release-by-commit.md)).

An agent that uses agent-hub for another project (rather than changing agent-hub) follows [USING.md](USING.md) (`docs/USING.md`), a runbook from finding the release to a verified, pushed hub and its first session; a doc-check in `make check` runs its commands against the CLI.

```
hub init <project> --repos org/backend,org/frontend --tracker linear:MKT --branch-prefix jdoe/   # several teams: linear:APP,OPS
hub init --config hub.json   # generates from an existing project config
hub sync [--check]   # reapplies templates without overwriting what the project customized (--check: plan only)
hub sync --adopt [--accept PATH]…   # joins a hand-made hub: identical files become managed, differences are listed
hub doctor [--only RULE]… [--json]   # checks rules, links, dead references and instruction size
hub doctor --staged [--json]         # the commit's check: only what it stages, read from git's index
hub validate-output review|eval|preflight FILE   # checks one agent JSON output: a review round, an eval or a ticket's preflight record
hub setup [--yes]   # onboards this machine: clones or fetches the repos, writes hub.local.json after confirmation, lists what is missing
hub env list|show|add|set|remove|service … [--local] [--json]   # the declared environments and services: list, show, or change hub.json (--local: hub.local.json), no prompt
hub repo list [--json] | add DIR … | set DIR … | remove DIR   # the hub's repos: list, or change hub.json, checked before the write, no prompt
hub worktree NAME [--only REPO]... [--remove] [--no-fetch] [--base BRANCH | --stack-on PR_URL]   # isolated worktrees for one task (--only once per repo to touch; --remove removes them; --no-fetch starts from the already-fetched base; --base starts every repo from origin/BRANCH; --stack-on starts the open pull request's repo from its head branch, read with gh, and the other repos from their default branch: a blocker still in review)
hub start ISSUE [--repo DIR]… [--no-agent]   # issue to worktrees, In Progress and a claude session (resumes)
hub brief [--no-network] [--write-cache]   # session brief: now, journal, repo/PR/CI state (--write-cache: also write it to .hub-cache/brief.json for SessionStart; plain hub brief writes nothing)
hub agent [ARGS…]   # claude with every repo attached (./agent)
hub next   # the tracker's ready issues, one line each
hub scenario list|plan|run|propose|findings …   # the hub's scenarios: listed, planned in an environment, run; an investigation's proposal and findings (ADR 0041)
hub scenario run NAME --env ENV [--break ADDR]… | break RUN [ADDR…] [--off|--set] | step RUN | continue RUN   # debug a version-2 scenario run: breakpoints on block addresses, one block at a time, to the next breakpoint (ADR 0049; refused on production)
hub scenario migrate [NAME…] [--check]   # writes graph scenarios (version 1) again in place as blocks (version 2), or nothing, naming each node it cannot map (--check: writes nothing)
hub run ISSUE --repo REPO [--live] [--budget USD] [--from implement|verify] …   # one issue with a complete brief to a PR through the tracker port
hub ship [ISSUE] [--draft] [--dry-run]   # each changed repo's check, push and PR, PRs linked, the issue to review
hub step worktree|verdict|commits|pr|report …   # one hub run stage as JSON, for the issue-to-pr workflow's nodes
hub step ticket-brief|preflight|change-request|decide|amend-plan --feature SLUG …   # a ticket record written into the hub, never committed
hub step config [--branch NAME --slug SLUG|--run-slug]   # the hub.json values a pack script needs, as JSON (read-only)
hub bench [--validate] [--runs N] [--cases IDS] [--budget USD] …   # configuration benchmark (module bench)
hub collect [FILE|-] [--db PATH]   # ingests canonical events from JSON Lines (stdin when FILE is omitted or -)
hub collect --transcript FILE [--project NAME]   # a Claude Code transcript, as metadata-only events
hub collect --runs PATH [--project NAME]   # hub run records (.agent-runs/ file or folder) as executor events
hub collect --spool   # the hook sensor's spool (envelopes hub web did not take), then empties it
hub web [--host ADDR] [--port N] [--db PATH]   # the control plane: /api/v1 and the web app on 127.0.0.1 (port 7420)
hub search QUERY [--kind KIND]… [--hub NAME] [--json] [--db PATH]   # full-text search of the brain and the repos' docs, each result with its path and snippet (ADR 0044)
hub skill-usage [--days 7|30|90] [--db PATH]   # the hub's skills and agents with their runs over 7, 30 and 90 days, never-used first (AGH-482)
hub pr-watch GITHUB NUMBER --since TIME [--every SECONDS] [--for MINUTES]   # reads one pull request through GitHub's REST API (GET only) until it changes, the window ends or 24 hours have passed since TIME, then prints one JSON line (ADR 0063)
hub claim take|release TICKET --session ID   # takes or releases the session's claim on a ticket in .agent-runs/claims/, then prints one JSON line: claimed, refreshed, live or took_over; released or not_held (ADR 0064)
hub claim wait TICKET --session ID --question TEXT [--title TEXT]   # records the owner question the session stopped on in its claim, then prints one JSON line: waiting or not_held
hub digest --input PATH   # what waits on the owner (sessions waiting, tickets no one is on, PRs ready to merge, or one line) from the session's JSON file and the local claims; writes .hub-cache/digest.json for hub brief, no network call
hub brain reindex [--hub NAME] [--db PATH]   # drops and rebuilds the local knowledge index from the checkout (ADR 0044)
hub mcp   # the hub's knowledge as a local MCP server over stdio: search, read, propose (ADR 0044; declared in .mcp.json)
```

A project starts with a minimal `hub init` (what is known: name, repos, tracker, branch prefix), then onboards in a session in that hub with the managed `/onboard` skill, which never runs `hub init` and also works on a hub joined with `hub sync --adopt`. It reads each repo read-only and proposes `hub.json` values, gates and the `AGENTS.project.md` rules with `path:line` evidence; it applies them only after approval. A run that cannot ask the user (headless, or `/onboard propose`) only writes the proposal to `brain/_inbox/onboard-proposal.md` with the `hub.json` hash it was made against, and a later interactive `/onboard apply` applies it once a human has approved it. A repo without a gate gets one composed from the tools it already declares, in its own task runner and through its own PR; `hub.json` names a gate command only after it has run green from the hub and, for a composed one, after that PR merges.

`hub collect` (Phase 0) writes to `$XDG_DATA_HOME/agent-hub/agent-hub.db` (only when `XDG_DATA_HOME` is absolute), else
`~/.local/share/agent-hub/agent-hub.db`, where `~` is `HOME` when it is non-empty and absolute, else the account's home
from the password database; with neither, `hub collect` exits 1 asking for `--db` or `AGENT_HUB_DB`. The environment
variable `AGENT_HUB_DB` overrides that default and `--db PATH` overrides both. It brings the database to the latest
schema before writing. A batch is all or nothing: an invalid line, a conflict, an input or storage error, or no usable
home directory writes nothing and exits 1, with one line per error (naming the input line when there is one); usage
errors exit 2. On success it prints `appended N, duplicates M`.

`hub collect --transcript FILE` (a regular file, at most 256 MiB, lines at most 1 MiB) and `hub collect --runs PATH` (a
`.agent-runs/*.jsonl` file or a folder of them, depth 1, at most 1,000 files of 64 MiB) map their input to canonical
events with the same all-or-nothing rule; their events name no project of their own, so `--project` names it, else the
`hub.json` of the hub folder they run in. FILE, `--transcript` and `--runs` exclude each other (exit 2).
`hub collect --spool` imports the hook spool ("Hooks as sensors", [Proposed architecture](#proposed-architecture)) without
`hub web`, with the same all-or-nothing rule and exit 2 beside another input: under the spool's lock it moves
`hook-spool.jsonl` aside to `hook-spool.taken.jsonl` (appended to it when an earlier import left one, unless the two
would pass 64 MiB: the spool then waits for the import after that file is removed), maps every envelope as the hook
route does and reads each transcript their Stop, SubagentStop and SessionEnd hooks name once, to its last complete
line within the first 256 MiB read, the `--transcript` cap (only under `AGENT_HUB_CLAUDE_PROJECTS`, else
`~/.claude/projects/`), stores it all as one batch, then removes the taken file. A bad line (`"<taken file>": line N: <reason>`, then a line saying to fix or delete it), a conflict or a
spool that is a link, not this user's or over 64 MiB writes nothing and exits 1, and the lines stay in the taken file
for the next import; a first line `{"dropped": n}` adds a stderr warning naming n. A replayed spool only finds
duplicates: each event's key comes from the envelope (the tool use id, else the hook's `sent_at` and a hash of its
input). `hub run`
also appends its executor events to the same store as it writes each record; an unwritable store prints one
`hub run: event store unavailable: <reason>` line and the run carries on.

`hub validate-output review|eval|preflight FILE` checks one agent JSON output against its versioned schema
(`agent-hub/review/1`, `agent-hub/eval/1`, `agent-hub/preflight/1`) and its cross-field rules, reporting every
violation in one run. A `review` file is a reviewer's round, `reviews/<ticket>/<reviewer>-r<N>.json`; an `eval` file is
`evals/<delivery>.json`, checked against its sibling `evals/<delivery>.md` (a missing sibling is a problem) and, when
the folder above `evals/` holds one, the feature record `features.json`, whose live ACs scope the results (without it,
only the document is checked); a `preflight` file is a ticket's `tickets/<ticket>/preflight.json`, checked on its own.
Each input is read as a regular file, at most its bound, and links are never followed. Exit 0 prints `<file>: valid`;
exit 1 prints one line per problem, `<file>: <json path>: <message>`, the first 200 then `<file>: … and <N> more
problems (<T> in total)`, or one line naming an input that could not be read; a usage error (a kind other than
`review`, `eval` or `preflight`, no file) exits 2 before any read. It needs no `hub.json`, writes nothing and makes no network call.

`hub web` serves the control plane from one local process ([Layer 2](#layer-2-control-plane-and-observability)): the
`/api/v1` REST and SSE API ([API.md](API.md)) and the committed build of the web app, from the database `hub collect`
uses. The API serves the resource routes and, under `/api/v1/screens/`, one read per screen whose first view would
otherwise need more than 5 calls, composed of the same reads
([ADR 0056](adr/0056-screen-shaped-reads.md)). The build is split by route: a first visit loads the shell, the shared libraries and the code of the page it
opens, and each other page's code loads the first time that page opens. The build fails when the entry chunk, the
one `index.html` loads, reaches 400,000 B. While a page's code loads, the previous page stays and a page skeleton
shows after 300 ms; a page whose code cannot load says so inside the app's frame and offers to reload. The build's
content-hashed files under `/assets/` are cached a year (`Cache-Control: public, max-age=31536000,
immutable`), and their scripts, styles and SVGs of 1 KB or more are sent Brotli-compressed to a client that accepts
`br`; `index.html` is `no-cache`, so the next load picks up a new release. It binds `127.0.0.1` (`--host` may name
another loopback address or `localhost`), prints `agent-hub at
http://127.0.0.1:<port>/?token=<token>` (a fresh session token each start, held in memory only; `--open` opens that
address; [ADR 0031](adr/0031-driving-claude-code-sessions-from-the-app.md)), and exits 1 with one line naming the port
when it is taken. Any other address exits 2
(`binding outside loopback needs AGENT_HUB_IN_CONTAINER=1`) unless `AGENT_HUB_IN_CONTAINER` is `1`, which only the
agent-hub image sets; there it binds `0.0.0.0` and Compose publishes the port on the host's `127.0.0.1` only
([ADR 0022](adr/0022-container-packaging.md)), prints the plain URL (no token) and session control is off. The `Host` and `Origin` checks stay loopback-only, plus the exact
`host[:port]` names of `AGENT_HUB_ALLOWED_HOSTS` (never a wildcard). `AGENT_HUB_CLAUDE_PROJECTS` (absolute) replaces
`~/.claude/projects` as the only folder the transcript tail reads. Hubs are registered from the app (Settings › Hubs)
into `$XDG_CONFIG_HOME/agent-hub/hubs.json` (absolute only), else `~/.config/agent-hub/hubs.json` (mode 0600).
The repo's `make run` (local), `make up`/`down`/`logs`/`ps` (Docker Compose), `make dev` (API plus the Vite dev
server), `make live` and `make playground` (the live loop for agent-hub's own web app, below), `make demo` (synthetic
data) and `make connect HUB=<path>` (register a hub, check its sensor) run it.

`hub next` reads `list_ready` once per team, in `hub.json` order, and prints `<id>  <repo>  <title>  <url>` per issue,
oldest first within each team. With several teams a failing team gets one `team <KEY>: <reason>` line on stderr while
the others are still listed, and the command exits 1. `hub run` reads
the issue once and refuses it, dry or live and with `--from verify` too, when its description lacks a section of the
input brief (`Problem`, `Why`, `Why now`, `Outcome`, `Invariants`, `Acceptance criteria`, as Markdown headings,
[ADR 0026](adr/0026-input-brief-contract.md)): exit 1 with one line naming the missing sections, nothing created, and
a live run's `failed` record at stage `PICKED`; otherwise (dry run by default: it prints every command and tracker
write) it makes the worktree, runs the implementing `claude -p` session (no tracker tool: the issue's text is in its prompt)
under the hub's hooks (a hooks-only `--settings` file built from the hub's `.claude/settings.json`; when that file or
a hook script it names is missing or unusable, the run exits 1 before the issue is read, dry or live, AGH-278), its own gate, the push and
the PR, opened through GitHub's REST API (`gh api --method POST repos/<owner>/<repo>/pulls`, the body on stdin; never
`gh pr`, whose GraphQL a cloud session's proxy refuses, AGH-699), and reports through the port (on success, like `hub ship`, it moves the issue to
`tracker.states.review`, default `In Review`); records go to the hub's `.agent-runs/` and `brain/_inbox/runs/`. A live
run is the `issue-to-pr` workflow run through the engine ([ADR 0032](adr/0032-workflow-engine.md), AGH-224): the hub's
own `workflows/<pack>/issue-to-pr.yaml` when present (it must load, else exit 1, and declare the inputs the run fills,
else exit 2), else the built-in, read from a copy taken at the start; `--from verify` is its `start` input, and
`--model`, `--effort`, `--max-turns` and `--budget`, when typed, win over its `implement` node's model and limits. A failed stage's `failed` record and `step.end` event carry its `failure_kind`
(AGH-179); the dry run loads no workflow. The report follows the run's outcome ([ADR 0030](adr/0030-run-outcomes-in-the-tracker.md)): a run that ended with no commit
gets a comment and no label and exits 0; a run whose session stopped for a human gets the blocked label
(`tracker.blocked_label`, else `tracker.failed_label`) and a comment with its question and exits 3; a failed run gets
the failed label and a diagnosis and exits 1, as does any run whose tracker write fails. A run that did not fail
removes the failed and blocked labels the issue carries. Secret
scope: no child gets `LINEAR_API_KEY`. What may run the session's code (the session, the gate, git's reads of the
worktree, `worktree add` and the repo's setup script) gets no GitHub token either. The fetch, the push and `gh` are
the only calls that hold the tokens, each with git's hooks and fsmonitor off (and the push with signing off). Before
the fetch and before the push, a guard refuses the call when the repo's git config (local or worktree scope) holds a
key such a call would act on, or when `origin` is not the repo's GitHub url from `hub.json`. Residual risk: the
session and the gate run as the user, so they can read the user's stored credentials or change the global git config,
and a process they leave running could change the config between the guard's check and the call; only a sandbox
closes that (AGH-42).

`hub ship` ships an issue that may span repos (`ISSUE` defaults to the issue of the task worktree the cwd is in). Its
set is each `hub.json` repo whose task worktree for the issue (`<repo>/.claude/worktrees/<team>-<n>[-<desc>]`, at
most one per repo, on the task branch) has commits ahead of `origin/<default branch>` as last fetched: `hub ship`
never fetches. It reads the issue once, prints `ship: <repo>  <branch>` per repo in the set and `skipped: <repo> (no
commits ahead of origin/<base>)` per repo left out, then runs four phases, each in `hub.json` order. (1) With no
uncommitted tracked change in any worktree, every repo's `check` runs, before any push; each writes its output tails
to the owner-only `<hub>/.agent-runs/ship/<ISSUE>-<repo>.log` and prints `check passed: <repo>` when it passes; a
worktree left dirty, or a HEAD or task branch that moved, during the checks stops the ship before any push. (2) Per
repo, the push (behind `hub run`'s guard), then the PR opened through GitHub's REST API (`gh api`, as every PR call of
`hub ship` and `hub run`; a draft when `--draft` is given; the title is the newest commit's
subject following the repo's conventions), or the PR already open for the branch: `opened: <repo>  <url>` or
`found: <repo>  <url>`. A PR just opened whose body GitHub holds with more than was sent (a cloud session's
environment appends an attribution footer) gets its body again through `gh`, one REST edit, as in `hub run` and
`hub step pr`; when the footer stays (in today's cloud sessions an edit through `gh` gets a footer again), one
`warning:` line on stderr names the PR. The skills that open a PR set its body again through the session's GitHub
tools, which removes the footer, and the skills that start a run whose `pr` step warns do the same after it; outside
a cloud session nothing changes (AGH-834). (3) With two
PRs or more, each PR's Related PRs section is made to list the others, its body
edited through a file and only when that changes it. (4) The tracker writes: the move to the review state, the failed
label removed when the issue carries it, then one comment listing the PRs. Once the usage checks pass, every failure
line starts with `hub ship: `; a failure in a repo names the repo and what failed, and lists the PRs already open; the
first tracker write that fails is shown as not confirmed (it may have landed) and the later ones as not done, none
retried. Run again after a success, `hub ship` finds the open PRs, edits no PR body and posts one more comment.
`--dry-run` reads the issue and prints the set, then per repo the check, push and PR creation it would run (the body
it would send on stdin shown after the command as `<<< <body>`), then
each tracker write it would make, with placeholder PR urls (no link edit: the live one depends on the bodies); it runs
only git reads, writes no file and does not write to the tracker. Usage errors exit 2 before any tracker call, with no
child run but `git` reads (the hub's main checkout, the git identity a branch prefix may come from); every other
failure exits 1. No child gets `LINEAR_API_KEY`, and only the push and `gh` get a GitHub token.

`hub step` runs one stage of `hub run` for the issue-to-pr workflow (ADR 0032) and prints one JSON object: `worktree
--issue --repo` makes or keeps the worktree as `hub run` does and prints its path, the prompt's texts and the repo's
`target` (branch, base, GitHub repo, gate, conventions) read from `hub.json` before the session; `verdict` reads
the session's reply on stdin as `hub run` does (done, or blocked, with its question); `commits --target` and `pr --issue
--target [--summary] [--feature SLUG]` take that target back (a path outside the workspace exits 2) and read
`hub.json` again only for `--feature` (`project.hub_repo` and `project.default_branch`; a slug that is not a folder
name exits 2); `report` computes the delivery (`delivered`, `no_changes`, `blocked`, `failed`) from the other steps'
outputs. A failure is one `hub step <name>: <reason>` stderr line and exit 1. No step reads or writes the tracker; only
the fetch, the push and `gh` get a GitHub token.

The PR bodies `hub run` and `hub step pr` write stay short: the issue, the feature record's link
(`https://github.com/<project.hub_repo>/blob/<project.default_branch>/brain/features/<slug>/`, only with
`--feature`, which the `implement` workflow passes) and the summary; `hub run` names the gate that passed in its
tracker comment, not in the body. `hub run` and
`issue-to-pr` know the issue, not a feature, so they link no record and ask the session for a summary that says what
changed for the user and cites no AC, decision or plan step id. The skills that write a PR body (`/implement`,
`/feature`, `/change`) follow the `plain-language` skill's PR bodies rules: the ticket link and what the PR depends on,
what changed for the user, and links to the records that explain it; no placeholders, process notes, or "Checks" and
"Before merge" sections (CI shows the checks; the commands run, owner steps and follow-ups go in a comment on the
tracker issue); every cited AC, decision or plan step linked to its record in the hub. So the records land first: once its spec, plan and tickets are
approved, `/feature` opens a hub PR with `brain/features/<slug>/` (its Records PR), and Build starts after the owner
merges it; a later amendment or plan change goes the same way. Before a code PR, `/implement` checks each cited record
on the hub's default branch and, when one is missing, asks the owner, who may let the PR open as a draft.

The `implement` run's hub writes are `hub step` writers too (two-level-flows P7): `ticket-brief --feature --ticket`,
`preflight --feature --ticket --run JSON`, `change-request --feature --ticket --run-id --evidence --proposal
[--affected]…`, `decide --feature --request N --decision approved|declined --by WHO [--note]` and `amend-plan --feature
--request N --summary`. Each writes one record under the hub's `brain/features/<slug>/`, checked as its reader reads it,
prints the hub-relative `path` it wrote, follows no link and never commits; a refusal writes nothing. The records and
their rules are in [feature-records.md](design/feature-records.md).

`/implement <ticket>` writes the same records without a workflow run (AGH-579, [ADR 0050](adr/0050-implement-conducted-in-its-own-session.md)): the
session hub web's Start opens conducts the ticket itself, each agent stage (preflight, ticket plan, the spec and
quality lenses, the ticket eval) a subagent it dispatches with the Agent tool, so the owner reopens that one session
to see every stage and talk to it. `hub step prompt --stage STAGE --with NAME=VALUE…` prints the stage's prompt as the
`implement` workflow renders it, from the workflows the hub would run (its `workflows/` over the built-ins), and needs
exactly the node's `with` names; `hub step output --stage STAGE` reads the subagent's reply on stdin, takes its last
JSON line as the workflow's agent runner does and checks it against the node's `output_format`, printing it or
exiting 1 with the problems. The records name `session-<ticket>` as their run (`AGENT_HUB_RUN_ID`), so hub web
decides an open request at once; `change-request` takes its evidence, proposal and affected tickets from `--findings`
when not given. The session runs `hub worktree`, the push and `gh` as bare calls, which the sandbox excludes. The
`implement` workflow itself is unchanged, for hub web's Workflow runs and the CLI.

A ticket can own several repos (AGH-585, [ADR 0051](adr/0051-a-ticket-owns-one-or-more-repos.md)): its
`features.json` entry names `repos`, each repo with the plan slices that are its part, in contract order, instead of
one `repo`. The ticket keeps one brief, one preflight (over every checkout), one ticket plan and one eval (a base and
a commit per repo); each repo gets its own worktree, gates, review rounds (`reviews/<ticket>/<repo>/`) and pull
request, opened and merged in the list's order and recorded as `prs`. A ticket with one repo keeps every record,
schema and command it has today. The `implement` workflow refuses a ticket with several repos and names
`/implement`, which conducts it (full engine support is AGH-594). Delivered in slices AGH-586 to AGH-595.

`hub step config` prints the `hub.json` values the built-in packs' scripts need, read through the CLI's own loader with
the developer's `hub.local.json` first (AGH-480): the project's `default_branch`, the `branch_prefix` (null when no
source gives one; `--branch` then exits 2), the author, the
`ready_label` and team keys, the hub's and each repo's GitHub name, effective default branch and gates, and a `target`
skeleton (titles not configured) that `hub step commits|pr` read back; `--branch NAME --slug SLUG` (or `--run-slug`,
the run's id) adds `branch` (`<prefix><name lower>-<slug>`) and `branch_name`. No token, no tracker key, at most 64
KiB; a pack's `config` node passes it to its scripts, which never open `hub.json` or `hub.local.json` themselves.

`hub start ISSUE` reads the issue once, then looks for its task worktrees in every repo: a name found there resumes the
task, else the task is named `<issue lower>-<title slug>`. It checks the branches, creates the missing worktrees of the
touched repos (`--repo`, default all) and, last, moves the issue to `tracker.states.started` (a resume moves it only
from an unstarted state). Then it execs `claude` from the hub with the worktrees attached and the issue as the first
prompt; `--no-agent` prints that command instead. A failure keeps the worktrees and prints the lines that remove them.
Setup scripts get no `LINEAR_API_KEY`. Contracts: [design/hub-start.md](design/hub-start.md) and, for `hub setup`,
[design/hub-setup.md](design/hub-setup.md).

**What to extract from a hub built by hand**

| Current piece | Becomes on the platform | Generic or module |
| --- | --- | --- |
| `brain/` (index, now, decisions, learnings, playbooks, journal, `_inbox/`, `auto/` (`auto/workspace/`: each developer's personal memory, gitignored)) | Brain skeleton with frontmatter and provenance, seeded once; the content stays the project's | Generic |
| `AGENTS.md`/`CLAUDE.md` with cross-repo rules | Managed base rules (authorship, worktree, no push to `main`) plus a seeded `AGENTS.project.md` for project rules | Generic + project rules |
| `agent` (launcher with `--add-dir` and appended AGENTS.md files) | Shim for `hub agent`, which reads the repo list | Generic |
| `scripts/worktree.sh` | `hub worktree`: isolated per-task worktrees, with their own ports and `.env` | Generic, with per-stack hooks |
| `scripts/brief.py` | `hub brief`: session brief (now, journal, git/PR/CI state) | Generic |
| `scripts/agent_runner.py` | `hub next` (the ready issues) and `hub run` (one issue to a PR, dry run by default) through the tracker port; later the workflow executor reading the workflow as data | Generic |
| `mine_transcripts.py`, `recall_transcripts.py`, `retro_metrics.py` | Stay hub files until Layer 2 ingestion and analysis replace them (Phase 2) | Generic |
| `bench.py` | `hub bench`: agent configuration benchmark on closed issues | Module |
| `agent_config_lint.py`, `features_check.py` | `hub doctor` rules, including feature validation | Generic |
| `plugin/acme-workflow/` (agents, skills, hooks) and marketplace | Managed base plugin `plugin/hub-workflow/` (its hooks stay stdlib scripts) + seeded project plugin `plugin/<project>/`; the marketplace is an optional module | Generic + project |
| `contract-sync.sh` (OpenAPI backend → frontend) | Cross-repo contract recipe | Module |
| Domain rules (e.g. money as `Decimal`) | The project's own rules, in its `AGENTS.project.md` | Stays in the project |

Design rule: the generated hub is versioned files in a private GitHub repo, accessible only to the owners, plus the `hub` CLI pinned per hub; its hooks work without the CLI. That way it works in the terminal, in cloud sessions and without layer 2 running.

### Team use and per-repo config

One hub repo serves every developer of a project, so a value that belongs to one developer comes first from that
developer's gitignored `hub.local.json`, which `hub setup` writes; the committed `hub.json` keeps it only for a
single-developer hub. Real
projects also mix repos that differ in branch, check time and tracker
team, so these keys are added. Each is optional and additive under `schema_version: 1` (a hub without it behaves as
today), and the CLI's model and the hooks' stdlib reader accept it in the same change.

| Key | Meaning | When absent | Issue |
| --- | --- | --- | --- |
| `repos[].default_branch` | The repo's default branch: worktree and PR base, push guard | `project.default_branch` | AGH-46 |
| `repos[].check_fast_timeout` | Seconds the Stop gate gives the command it runs for the repo (`check_stop`, else `check_fast`), within the gate's total budget; `check_fast` itself becomes optional | The gate's default | AGH-52 |
| `repos[].check_stop` | A command the Stop gate runs for the repo in place of `check_fast` (not blank, no control character; the hooks read a bad value as absent). That run alone gets `HUB_CHANGED_FILES`: the paths the session changed in the checkout, relative to its top, sorted, one per line with no final newline (a file that exists counts when its mtime or its ctime falls in the session, a symlink by its own dates; an untracked file also counts when a folder between the checkout's top and it has its ctime in the session, as a folder moved with `mv` keeps both dates of the files in it; a deleted file and both names of a rename count whenever git lists them, even a rename staged before the session; only a rename or copy line is split at its `->`, as git before 2.29 prints a space in an untracked name without quotes). The gate leaves the variable unset when git prints a path of the checkout in quotes, when git's output holds U+0085, U+2028 or U+2029 (raw in a name under `core.quotePath=false`, each would split that name's line), when the list is over 65,536 bytes, and when the command can only start without it (`E2BIG`); no check gets the variable from the gate's own environment. In agent-hub, `make check-changed` reads it | `check_fast` | AGH-619 |
| `tracker.teams` | Several tracker team keys, the first being the default; never set together with `tracker.team` | `[tracker.team]` | AGH-56 |
| `tracker.blocked_label` | The label `hub run` adds when its session stops for a human (ADR 0030); not settable in `hub.local.json`; the hooks do not read it | `tracker.failed_label` | AGH-178 |
| `models` | Model tiers (`small`, `medium`, `large`) mapped to model names, and per-agent tier overrides for the plugin's agents; `hub run` uses `medium` | Each agent's template tier, with `haiku`, `sonnet`, `opus` | AGH-180 |
| `platform.repository` | The platform's git source: the repository root as `git+https://<host>/<path>` (no credential, port, query, fragment, ref or trailing `/`; at most 200 characters). The shim, SessionStart and cloud setup read it at every run and run `<repository>@v<platform.version>#subdirectory=packages/agent-hub`, or `<repository>@<platform_commit>#…` when `hub.lock` records the commit for that version and repository (ADR 0054); the CI credential step reads it to map the read token; a bad value stops each of them and is never echoed; not settable in `hub.local.json`. Tokens stay on `github.com`: the CI step maps `AGENT_HUB_READ_TOKEN` only when the repository is on exactly `https://github.com/` (another host gets no token), and cloud setup's `GH_TOKEN` helper answers for `github.com` only, so a mirror on another host needs the repository attached or its own credential (follow-up) | `git+https://github.com/jroquette/agent-hub` | AGH-49 |
| `project.conventions`, `repos[].conventions` | Patterns for the task branch (`{prefix}`, `{ISSUE}`, `{issue_lower}`, `{slug}`; needs the issue) and the commit and PR titles (`{ISSUE}`, `{type}`, `{scope}`, `{summary}`; needs `{summary}`); a repo's keys override the project's, key by key; `hub worktree`, `hub run`, its prompt and `AGENTS.md` follow them; not settable in `hub.local.json` | Today's shapes: `{prefix}{issue_lower}-{slug}`, `{type}({scope}): {summary} ({ISSUE})`; a `pr_title` that no layer sets follows the effective `commit_title` | AGH-57 |
| `guard.infra.allow`, `guard.infra.prod_markers` | Regexes over infra commands (`aws`, `cdk`, `terraform`, `pulumi`, `kubectl`, `helm`, `sam`, `serverless`), checked by the guard per part of the command: a prod marker anywhere denies, an environment on the part itself that `allow` matches passes (deploy, destroy and delete verbs ask), a local-only form passes, anything else is denied; `guard.infra` present, even `{}`, turns it on (rule below), and the generated `.claude/settings.json` then drops its `Bash(terraform *)` and `Bash(aws *)` denies so the guard decides (run `./hub sync` after adding or removing it; a project re-adds them in `settings.project.json`); not settable in `hub.local.json` | The fixed infra rule: `terraform apply\|destroy\|import`, any `aws` subcommand, `pulumi up\|destroy`, `kubectl apply\|delete` and `cdk deploy\|destroy` (the verb right after `cdk`) are denied | AGH-45 |
| `guard.readable_env_files`, `guard.secret_env_files` | Env file names (`.env.<suffix>`, never `.env` itself, a path or a key file) the guard stops treating as secret, on top of its fixed list (`.env.example`, …), or always treats as secret, even when that list or `readable_env_files` names one; a name in both is a schema error. A `hub.json` named by `$HUB_CONFIG` can add secret names but never release one; `hub doctor`'s `secrets.config` shows both lists as infos | The guard's fixed list | AGH-210 |
| `environments` | The project's environments, keyed by a name it chooses: `access` (required: `read`, `write`, or `ask` the user before any write; `write` covers data, never a deploy), `production` (a flag, not a policy), `description` and `credentials` (an AWS profile name and variable names, never values); secret-looking values are rejected. `AGENTS.md` lists them (from `hub.json` only; run `./hub sync`), the SessionStart brief shows both files', and `hub env` and the Environments screens of `hub web` list and edit them (uncommitted, AGH-416, AGH-417; the Hub config screen summarises them), and a read-only Claude session can propose them from the repos for the person to apply row by row (AGH-418, [ADR 0046](adr/0046-read-only-discovery-sessions.md)); `hub sync`, `hub setup` and `hub env` name each production environment whatever doctor's settings, and doctor's `environments.production` (an ordinary rule, which can be disabled or retuned) warns for `write` or `ask` and informs for `read`. An undeclared environment is out of bounds for the agent by instruction; like `access`, that is rendered for the agent, not enforced by the guard (Blocked words, below; [design/environments.md](design/environments.md), [ADR 0038](adr/0038-declared-environments-and-blocked-words.md)) | No section in `AGENTS.md` or the brief; the hub renders as before | AGH-277 |
| `repos[].services` | The services a repo runs, keyed by name: `kind` (informational), `description` and `endpoints` per declared environment, each a `url` (no user info, query or fragment) or a `resource`, with a `note` and credential references; `AGENTS.md` lists the service names, the brief and `hub env show` the endpoints; `hub web` adds, changes, renames and removes them | No services | AGH-277 |
| `guard.blocked_words` | Words the guard denies in a Bash command, a file-tool path, a WebFetch URL, a listed file's contents, a scanned session variable or the input of MCP tools (`mcp__*`), WebSearch, Task, Agent and SendMessage (Blocked words, below): at most 200, `^[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*$`, 2 to 64 characters, matched literally; `hub.local.json` and a `hub.json` named by `$HUB_CONFIG` only add to them | No blocked-word rule | AGH-277 |
| `guard.blocked_words_files` | Globs of files whose contents the guard checks for a blocked word, besides every `.env*` file: at most 100, each at most 200 printable ASCII characters, no leading `/`, `..` segment or space; a glob without `/` matches the last path component, one with `/` a trailing run of segments; `hub.local.json` and a `hub.json` named by `$HUB_CONFIG` only add to them | `.env*` files only | AGH-277 |
| `guard.blocked_words_env` | Variable names whose values in the session the guard also checks, besides its fixed list and every `credentials.env` name: at most 50, `^[A-Z_][A-Z0-9_]{0,63}$`, a trailing `*` matching a prefix; `hub.local.json` and a `hub.json` named by `$HUB_CONFIG` only add to them | The fixed list and the `credentials.env` names | AGH-277 |
| `tracker.states.started`, `tracker.states.review` | The workflow state names: `hub start` moves an issue to `started` on a fresh start, or on a resume while it is unstarted; `hub run` and `hub ship` move an issue to `review` once its PR is open; not settable in `hub.local.json` | `In Progress`, `In Review` | AGH-62 |
| `schedules` | Workflows `hub web` starts by itself at a time: `workflow`, a 5-field `cron` read in UTC, `inputs` and an optional declared `environment`; each slot starts at most once, and a slot missed while `hub web` was down runs once when it comes back; never in the container, where `AGENT_HUB_IN_CONTAINER=1` turns the agent sessions off ([project-config.md](design/project-config.md), [ADR 0048](adr/0048-scheduled-and-event-starts-in-hub-web.md)) | No scheduled starts | AGH-481 |
| `events` | Workflows `hub web` starts when something happens in a repo: `workflow`, `on` (`merge`, `ci_red`, `pr_opened`), `repo` (a `repos[].dir`) and `inputs`; GitHub is polled through `gh` every 5 minutes, the first poll is a baseline, and each event starts at most once; never in the container ([project-config.md](design/project-config.md), [ADR 0048](adr/0048-scheduled-and-event-starts-in-hub-web.md)) | No event starts | AGH-481 |
| Developer identity: `project.author_name`, `author_email`, `branch_prefix` | Become optional. Effective value: the gitignored `hub.local.json`, else `hub.json`, else the hub repo's `git config user.name`/`user.email`; the prefix, when no file sets it, is the effective email's local part plus `/` (ADR 0016) | Set per developer, by `hub setup` in `hub.local.json`; `hub worktree`, `hub run` and `hub start` refuse without a prefix | AGH-65 |

`hub.local.json` may hold only those identity keys, `tracker.transport`, the developer's own `environments` and their
endpoints on `hub.json`'s repos (`repos: [{dir, services}]`), a stricter `access` and their own `values` on a committed
environment (`write` → `ask` → `read`; values win per key) and the three `guard.blocked_words*` lists; any other key is an error, and nothing in it can relax a
guard: it adds blocked words, never removes them, and only tightens access. Commits are authored by the developer running the session, and cloud setup writes `HUB_AUTHOR_NAME`/`HUB_AUTHOR_EMAIL`
repo-local, never global, only when `hub.json` holds no author.

**The infra guard.** With `guard.infra`, the guard hook checks a Bash command only when it names a covered tool: the
tool's word (case-sensitive) followed by an argument, by a redirection glued to it (`aws>/dev/null s3 ls`), by a
`$`, `,` or `}` (`aws$x`, `{aws,s3}`), or by nothing up to the end of its part or call (`… | xargs aws`, `(aws)`;
these never make a local-only form), wherever it sits, so wrappers, quotes and
nested calls do not hide it (`env aws …`, `bash -c "aws …"`, `$(aws …)`, `'aws' …`, even `grep aws notes.txt`). Only
the backslash-newlines bash joins are joined (after an odd run of backslashes, outside a comment and single quotes).
The command is split into parts at `;`, `&&`, `||`, `|` and newlines, then:

1. An unusable `guard.infra` (a wrong type, an unusable item, an unknown key under it) or a pattern the hooks' Python
   cannot compile (newer syntax on the system 3.9, e.g. `(?>…)`) denies, naming its location: it fails closed.
2. A `prod_markers` match anywhere in the whole command denies (`echo` of a marker alone names no tool and passes).
3. Each part, then each call inside it that names a tool (the part split again at a single `&`, `(`, `)`, a
   backtick, `$(`, `<(`, `{` and `}`), must match an `allow` pattern or hold only local-only forms, else the command
   is denied naming that part's or call's first tool; an allowed call never covers another one beside it. Text after an unquoted ` #` (a comment) is not
   evidence, for `allow` or for a local form.
4. Local-only forms, at the tool's first argument: `version`, `--version`, `help`, `--help` for any tool (`kubectl`'s
   `version` only with `--client` in the same call); `cdk synth|ls|list|init|doctor|context`; `terraform fmt|validate`, and
   `init` only with `-backend=false`, each voided by a later `--client=` other than `true` or `-backend=` other than
   `false` (the last flag wins); `helm template|lint`; `sam build|validate`. A glued redirection is never one.
5. In a part that something matched `allow` in, the first ask verb after each tool asks, as a word anywhere after
   the tool, quoted or not: `aws` `delete-*|remove-*|terminate-*|deregister-*`, `s3 … rm|rb` and
   `cloudformation … deploy|delete-stack`; `cdk deploy|destroy`; `terraform apply|destroy|import`;
   `pulumi up|destroy`; `kubectl apply|create|delete|replace|patch|scale`;
   `helm install|upgrade|uninstall|rollback`; `sam deploy|delete`; `serverless deploy|remove`.
6. Safe characters or ask: what would pass (an allowed part or a local-only form) passes only when every character
   of the whole command is an ASCII letter or digit, a space, a tab or one of `_ - . / : = @ , + %`, with the parts
   joined only by `;`, `&&`, `||`, `|` or a newline. Any other character (`$`, a quote, a brace, `<`, `>`, a
   backtick, `\`, `#`, `(`, `)`, `*`, `?`, `[`, `]`, `~`, `!`, a single `&`, other whitespace such as a carriage
   return, a vertical tab or a no-break space, anything non-ASCII) makes it ask, naming the first one. Then it asks on
   the first word that can run a command, or change its environment, out of the guard's sight: `sh`, `bash`, `zsh`,
   `dash`, `ksh`, `fish`, `python*`, `perl`, `node`, `ruby`, `php`, `xargs`, `eval`, `exec`, `source`, `sudo`, `su`,
   `doas` (anywhere, by the word's last path component, so `cdk init app --language python`, a local-only form, asks
   too), `.` as a
   command, `env`'s `-i` or `-u` in any spelling before its command (`-`, `-0i`, `-uNAME`, `--unset=…`,
   `--ignore-environment`) and a lone `--`; also `parallel`, and a `sed` whose script holds an `e` (its `e` command or
   the `s` command's `e` flag) or is read from a file (`-f`). Last, it asks when a part sets the environment twice (a
   second `AWS_PROFILE=`, `AWS_DEFAULT_PROFILE=`, `KUBECONFIG=` or `KUBE_CONTEXT=` word, `+=` too, or a second
   `--profile`, `--context`, `--kube-context`, `-chdir`, `--stack`, `--workspace`, `--stage` or `-var-file` flag, or
   one setting under two spellings: `AWS_PROFILE=`, `AWS_DEFAULT_PROFILE=` and `--profile`; `-s` with `--stack` or
   `--stage`), naming it. Then it asks when an environment selector lies outside every `allow` match on its part,
   naming it as written: any word anywhere in any part that holds, as an identifier, one of `AWS_PROFILE`, `AWS_DEFAULT_PROFILE`,
   `KUBECONFIG`, `KUBE_CONTEXT`, `HELM_KUBECONTEXT`, `TF_WORKSPACE`, `TF_DATA_DIR`, `TF_CLI_ARGS` and
   `TF_CLI_ARGS_*`, `PULUMI_BACKEND_URL`, `AWS_CONFIG_FILE`, `AWS_SHARED_CREDENTIALS_FILE`, `AWS_ROLE_ARN`,
   `CDK_DEFAULT_ACCOUNT` (the whole word: `NAME=v`, `NAME+=v`, and also `export NAME`, `read NAME`, `printf -v NAME`,
   `for NAME in`, `declare -n P=NAME`, `env --split-string=NAME=v` or `env -SNAME=v`); and, in a part that names a covered tool, the flags `--profile`, `--aws-profile`,
   `--context`, `--kube-context`, `--cluster`, `--server`, `--user`, `--kubeconfig`, `--kube-apiserver`,
   `-chdir`/`--chdir`, `--cwd`, `--stack`, `-s` (beside any covered tool: pulumi's stack, serverless's stage, kubectl's server), `--stage`,
   `--workspace`, `-var-file`/`--var-file`, `-backend-config`/`--backend-config` and, beside `pulumi`, `-C`, each as
   `--x v` (with the next word) or `--x=v`. So an `allow` pattern must match a whole setting (`--profile demo-dev`,
   `AWS_PROFILE=demo-dev`), not its value alone. Last, it asks on a command that changes a tool's own configuration:
   `aws configure set|import`, `kubectl config set-context|use-context|set-cluster|set-credentials|use|set|rename-context|delete-context`,
   `terraform workspace select|new`, `pulumi stack select`. An ask verb (5) keeps its reason and comes first; a deny stays a deny,
   and a command that names no covered tool is not affected. An `allow` match that overlaps a quoted region (`'…'`,
   `"…"`, `$'…'`) is text, not evidence: it neither allows nor denies, and the quote makes the command ask.

The strictest part wins, and an infra allow or ask does not end the check: a later deny (a secret file) still wins.
There is no carry-over: the environment must be on the part itself (`--profile <env>`, an `AWS_PROFILE=<env> `
prefix); one set by an earlier part, exported or inherited never counts. Nothing relaxes it: `hub.local.json` cannot
set `guard.infra`, and a `hub.json` named by `$HUB_CONFIG` cannot turn it on or widen `allow` (the mode and `allow` are
the hook root's; that file's `prod_markers` and unusable values are added). Values in the reasons are escaped and capped
at 100 characters. Patterns are searched with no flags, in Python 3.9 `re` syntax, on every Bash call that names a
covered tool, with no cost cap: avoid nested quantifiers. Bound an environment pattern by a space or tab, as a
whole word (`(?<![^ \t])--profile[= ]demo-dev(?![^ \t])`), and an `AWS_PROFILE` prefix by the start of the part
(`^[ \t]*AWS_PROFILE=demo-dev(?=[ \t])`): `\b` also matches inside a longer word (`demo-dev.x`, `demo-dev,staging`,
a redirection target `>--profile=demo-dev`), and `\s` also matches a carriage return, a vertical tab or a no-break
space, which the shell does not split words on. Without `guard.infra`, the fixed rule also denies a
redirection glued to `terraform`, `aws`, `pulumi`, `kubectl` or `cdk`. Settings (D11): with `guard.infra`, the
generated `.claude/settings.json` leaves out its `Bash(terraform *)` and `Bash(aws *)` denies, so the guard decides
those commands; every other deny, the hooks and the sandbox stay as they are, and without `guard.infra` the file is
unchanged. `./hub sync` applies it after `guard.infra` is added or removed; a project that wants the blanket denies
back lists them in `.claude/settings.project.json`. The sandbox still limits the network: a project adds its cloud API
hosts to `sandbox.network.allowedDomains` in `.claude/settings.project.json`, then runs `./hub sync`; listing the tools
in `sandbox.excludedCommands` instead runs them outside the sandbox with the host's credentials and network. Accepted limits:
tool names are matched case-sensitively (`AWS` is not seen); quoting or glob tricks inside a tool's word (`a""ws`,
`a?s`, `aws*`) hide it (AGH-127); the fixed rule (without `guard.infra`) misses options before the verb
(`terraform -chdir=x apply`) and a tool word with nothing after it (`xargs aws`), which only infra mode catches
(AGH-126); abbreviated long options (e.g. `--prof`) and short options glued to their value or clustered
(`-sdemo/prod`, `-ys demo/prod`) are not recognised as environment flags; which option takes the next word as its
value is not modelled, so an allowed environment can be another option's value (`aws s3 ls --query
--profile=demo-dev`, `kubectl get pods --field-manager --context=kind-demo`); only the names above count as setting
the environment twice (`--chdir` and `--var-file` count with `-chdir` and `-var-file`); only the selectors above are
checked, not others a tool reads (`--endpoint-url`, `--region`, `TF_VAR_*`, a tool's own config files); a command a
wrapper runs elsewhere (`ssh host aws …`) is checked as text only. The selector flags are not scoped per tool, so
`aws ecs … --cluster x` asks too.

**Blocked words** (AGH-277, [ADR 0038](adr/0038-declared-environments-and-blocked-words.md), contract in
[design/environments.md](design/environments.md)). With `guard.blocked_words`, the guard denies a call that names a
blocked word. A word matches case-insensitively (ASCII) wherever no ASCII letter touches it: every other character is
a boundary, digits included, so `prod` matches `my-prod-db`, `prod.example.com`, `AWS_PROFILE=prod`, `/envs/prod/`,
`PROD` and `prod2`, not `product`, `reproduce` or `demoProd`. The guard checks the Bash command text in three views
(raw; backslash-newlines joined; every `'`, `"` and `\` removed), which covers inline assignments and selector flags
(`STAGE=prod cmd`, `--profile prod`); the session environment, the values (never the names) of the infra selector
names above, of `STAGE`, `SLS_STAGE`, `ENV`, `ENVIRONMENT`, `APP_ENV`, `NODE_ENV`, `RAILS_ENV`, `RACK_ENV`,
`FLASK_ENV`, `DATABASE_URL`, `PGHOST`, `PGSERVICE`, `PGDATABASE`, `MYSQL_HOST`, `REDIS_URL`, `MONGODB_URI`,
`AWS_ENDPOINT_URL`, of every declared `credentials.env` name and of every `guard.blocked_words_env` name, where a match
denies every Bash call of the session; the path fields of every file tool (`file_path`, `notebook_path`, `path`,
Grep's `glob`, Glob's `pattern`, WebFetch's `url`); every key and string value of the input of MCP tools (`mcp__*`),
WebSearch, Task, Agent and SendMessage (the tool name is not scanned; only this rule runs on them); and the contents
of `.env*` files and of files a `guard.blocked_words_files` glob matches, read through Read, Grep (a directory is
walked) and every Bash token that names one (glob tokens expanded; not `ls`, `test`, `[` or `stat`). The rule runs
first on every surface, with one exception: a Bash call that the launcher-folder rule refuses is denied before it
([ADR 0067](adr/0067-refused-launcher-run-is-denied-first.md)). Its deny is final and wins over any declared
`access` and any `guard.infra.allow` match, and
`prod_markers` still applies beside it. It never opens a file the secret-file rule treats as secret; that file keeps
the secret-file reason unless its path or the command text holds a word. Scans are bounded (1 MiB per command or file,
64 files and 4 MiB per call, 1 MiB and 50,000 values per tool input, 300 ms); over a bound, on a file that is not
regular, on an unusable list in any layer, while an existing `hub.local.json` is unusable and on a hook event it
cannot read as a JSON object, the guard asks. The lists are the union of `hub.json`, `hub.local.json` and a `hub.json`
named by `$HUB_CONFIG` (the hooks only); no layer removes an entry. A reason names the word, its first layer and the
surface, never the command, a value or a line, and the recorded event carries `rule: blocked_word`.
**`access` is not enforced by the guard in v1**: the guard cannot tell a read from a write in `psql`, `curl`, `aws` or
an SDK script, so `access` is an instruction rendered for the agent, and the only hard blocks are blocked words and the
existing `guard.infra`, `deny_hosts` and `deny_paths`. Blocked words are a best-effort text tripwire, not a security
boundary: the boundary is which credentials the agent's machine holds. The guard runs only on Bash, Read, Grep, Glob,
Edit, Write, MultiEdit, NotebookEdit, WebFetch, WebSearch, Task, Agent and SendMessage and MCP tools (matcher
`^(Bash|Read|Grep|Glob|Edit|Write|MultiEdit|NotebookEdit|WebFetch|WebSearch|Task|Agent|SendMessage)$|^mcp__`).
Accepted limits: false positives; the other guard rules do not reach the input tools (a `deny_hosts` host in their
input passes); Skill, TodoWrite, ExitPlanMode and AskUserQuestion and tool names are not checked; nor are files a
program opens without the command naming them (`python sync.py` reading `config/app.json`, `find … -exec cat`), tool
output, obfuscation past the three views, Grep's search regex and edit contents; a recorded guard event carries the
input tools' input whole; variables a SessionStart hook exports through `$CLAUDE_ENV_FILE` are not seen.

### Scenarios and actions (AGH-350)

A project can drive its own system, step by step, through the workflow engine, so that a walk developers now do by
hand (send a message, wait, read a table, fix data, retry) is written down, runs the same way twice and is audited.
The contract is [design/scenarios.md](design/scenarios.md); the decision is
[ADR 0041](adr/0041-scenarios-actions-and-enforced-access.md), which partially supersedes ADR 0038's "`access` is an
instruction" for actions and for the deterministic nodes of a workflow that declares an environment.

- **Actions** are the project's own scripts in the hub's `actions/<pack>/`, each declaring its `effect` (`read`,
  `write` or `destroy`), typed inputs (a `service` input resolves to that service's endpoint in the bound environment)
  and an output schema. A script reads one JSON object on stdin and prints one JSON value; in `plan` mode it changes
  nothing. An action runs only when it is committed in the hub; a new or changed one is a draft. agent-hub ships no
  built-in action and no infra client.
- **Scenarios** are workflow documents with `kind: scenario` in the hub's `scenarios/<pack>/`, built only from
  `action`, `expect` (poll a read action until a condition holds or a timeout), `approval`, `wait`, `loop_group` and
  `include` nodes, passing values on with `capture` and `$CTX`.
- **The access policy** lives in core and decides every action before it runs, from the environment's effective
  access (`hub.local.json` only tightens), the effect and who proposed the step: an undeclared environment and a
  production write or destroy are denied; access `read` allows reads only, `ask` asks before writes and destroys,
  `write` asks before destroys; a write or destroy an agent proposed is never allowed without asking, and a deny stays
  a deny; a draft is denied. No key or flag turns an ask into an allow. `hub scenario plan` shows each step, where it goes, its effect and the decision before anything runs;
  a deny refuses the start and an ask is an approval gate.
- **Credentials:** an environment (or an endpoint) may name a git-ignored dotenv file, `credentials.env_file`. Only
  the action runner reads it, when an action starts, and injects its variables into that action's process alone;
  values of 4 characters or more are redacted from the action's output (shorter ones cannot be told apart from
  ordinary output), and no value appears in an event, record or plan. Declared credential names are
  removed from every agent session, and the guard denies agents any read of a declared env file.
- **Environment values:** an environment may declare `values` (at most 32 input names, `[a-z][a-z0-9_]*`, to short
  texts that are never secrets), in `hub.json` or, per key over the team's, in `hub.local.json`. A scenario planned or
  started there fills each declared input it is not given with the value of that name, typed as the input declares,
  before the input's default: given input > environment value > default ([design/scenarios.md](design/scenarios.md)).
- **Modes:** `hub scenario run --mode regression` starts no agent and fails on the first divergence; `interactive`
  (the default) pauses, and hub web starts one read-only investigation session that may read the hub, run read
  actions, write draft actions and propose findings and workaround options, each with its plan. The developer picks
  an option, retries or stops; nothing runs before the pick. Findings become tracker issues or inbox notes.
- **Process workflows** may declare `environment`: their `action`, `shell` and `script` nodes get the same policy
  (`shell` and `script` take `effect`, default `write`). Their agent nodes get only a **best-effort** guard check
  (an ask when a command or URL names an endpoint of a read-only or production environment), and the docs and the run
  view say so. Scenario runs are local only in v1, and a scenario run is a WorkflowRun that is always called a
  scenario run.
- **Seed:** `hub init` writes one example, the read action `demo-get-status` (with its Python script) and the
  scenario `demo-service-up` that uses it (written as blocks, `version: 2`, so a fresh hub has no
  `scenarios.graph_format` warning; hub web's builder edits it as its stage of blocks), each file only where absent.
  They are the project's files: `hub sync` never adds them and `hub.lock` does not list them, so a hub without
  `scenarios/`, `actions/` and `environments` renders and syncs as before.
- **Blocks and debugging** ([ADR 0049](adr/0049-scenario-blocks-and-run-control.md), AGH-507, accepted; built, with
  hub web's builder still editing a `version: 1` file as AGH-521 shipped it, beside a Migrate action, see the ADR's
  delivery notes): a scenario may be written as `version: 2`, named stages of ordered blocks (Do, Wait until, You,
  Wait, Include; Repeat, If/else, At the same time), which core translates to the node graph at load, so the policy,
  gates and records are unchanged; hub web's builder edits that file block for block, and Save of an unchanged file
  writes nothing. A scenario run may pause at breakpoints (block addresses kept with the run, never in the file), run
  one block at a time (Step) or to the next breakpoint (Continue), and show its inputs, captures and each finished
  block's inputs and output while paused. A pause never answers an ask, edits a value or rewinds; debugging is refused
  on a production environment. `hub scenario migrate` converts graph scenarios; `hub doctor` warns on the graph format
  until it is removed.
- **In `hub web`** (Scenarios, in the sidebar's Work group after Tickets): the list with each scenario's last
  scenario run, a scenario's steps and its plan for a chosen environment, and a scenario run's page with its timeline
  and, while paused, the investigation chat, the options with their plans and the pick; a policy ask is answered on
  that page; a run written as blocks also shows the blocks it pinned, with their breakpoints, Step and Continue in a
  debug pause, and its values while paused ([screen spec 23](design/control-plane/specs/23-scenarios.md), Layer 2 §
  Scenarios). A scenario can be deleted from the list or its page: its file and Claude's proposal for it leave the hub
  folder, never through a link and never while a scenario run of it is in progress; its recorded scenario runs stay,
  and git restores the file (AGH-596).

## Layer 2: control plane and observability

A web app reads the hubs and the agents' events and answers five questions, one per view.

| View | Question it answers | Content |
| --- | --- | --- |
| Portfolio | How are my projects doing? | Hubs, repos, tasks in progress, open PRs, CI, cost of the week, skill and agent use |
| Workflows | How should work flow? | Editor and visualization of steps and gates; which step each task is at; where it gets stuck |
| Sessions | What are the agents doing right now, and which one needs me? | Every session, observed or driven, in status sections (waiting first) as tiles or a table: last action, accumulated turns and cost, pending approvals |
| Session timeline | Why did the agent do that? | Messages, reasoning summaries, tool calls, files and diffs, marked decisions and the final outcome |
| Knowledge | What does it know and what did it learn? | Context loaded in the session (rules, brain, memory), search over the brain and docs, links between notes (each note's "Linked from", AGH-393), proposed learnings, inbox triage, evolution over time |

**Decisions as objects.** A decision is a stretch of the session with a choice, discarded alternatives and a rationale. In v1 it is extracted from the transcript. Later, agents can record it explicitly through a skill or hook (`/decide`).

**Learning with provenance.** Every brain item and every learning keeps its source session, its author (human or agent) and its status. The knowledge view shows the trail session → proposal → decision (its pull request) → note in the learning detail, each step a link to its record, and on each note where it came from: its provenance and sources, the accepted learnings that put it there and their sessions (AGH-393). It does not measure whether a note or a rule changed later behaviour: no effect metric and no causal claim (design Q16).

**Search and team memory (AGH-388, [ADR 0044](adr/0044-team-memory-git-source-local-index-and-hub-mcp.md), accepted).**
Git stays the source of truth. Each developer's database holds a derived full-text index (SQLite FTS5) of the hub's
`brain/` (except `brain/auto/`) and each repo's `docs/`, synced with the checkout on every search and rebuilt by
`hub brain reindex`. `hub search` and the MCP server `hub mcp` (tools `search`, `read`, `propose`) query it; every
result names its path and a snippet. Results come curated knowledge first (ADRs, decisions, learnings, playbooks,
domain and system notes), then the docs, the journal, feature records and inbox notes, whatever their text match;
inside each of these two tiers a note whose `status` starts with approved or active comes first and one whose `status`
starts with draft or proposed last; then the best text match (`bm25`, the title above the body), then the path
(AGH-699). A text a rule of the redaction set `r1` matches is indexed, and served by `read`,
with each match replaced by its `[redacted: <kind>]` marker, as ingestion does (AGH-696,
[ADR 0058](adr/0058-knowledge-index-keeps-redacted-text.md)): no secret enters the index,
and a placeholder such as `?token=<token>` costs one marker instead of the whole file. A file over 256 KiB or not
UTF-8 is skipped and named. A query is its runs of letters and digits, all required, never FTS5 syntax: one
with no word (`!!!`, `(`) exits 2, and one that starts with `-` goes after `--` (`hub search -- -foo`). `propose`
writes a new `brain/_inbox/` note on a branch `<prefix>learning-propose-<slug>` and opens a hub pull request through
`hub_git`, never the default branch; its `kind` names the brain folder the note would join (`learning`, `playbook`,
`decision`, `domain` or `system`).
`hub web` (AGH-393) searches the same index through one route, `GET /api/v1/projects/{project}/knowledge/search`,
from the project's Brain screen and the ⌘K palette's "Brain notes" group; it syncs before it searches, as `hub search`
does, on the same rows when the hub is registered at its main checkout. The index also stores each document's
Markdown links into `brain/` (read with the doctor's `links.dead` scan), so each note shows "Linked from"
(`GET /api/v1/projects/{project}/brain/backlinks`, synced on read), and `GET /api/v1/learnings?brain_path=` gives the
learnings behind a note for the provenance above. Transcripts are never indexed or shared; embeddings and hosting are
out of scope.

**Actions, not just reading (after v1).** Start a workflow on an issue, approve a gate, pause or cancel a session, accept a learning (built early, through a hub PR: AGH-201 below).

**Phase 2 (built).** `hub web` serves the views above that Phase 2 covers: Portfolio, Project overview,
Approvals (read-only, since retired: AGH-273 answers an approval in its run or its session), Live sessions, Sessions and Session detail (Timeline, Files, Cost, Raw events), Workflow runs and
Run detail, Features and Feature detail, Health (the doctor rules run in a background part of `hub web`, per hub, when
a watched file changes, at most every 10 s except right after a write through the app (then at the next 2 s tick), and
at least every 15 min; the app shows when they ran), Knowledge ›
Learnings, Knowledge › Brain and Knowledge › Skills, Workflows (AGH-226, below), Settings and Welcome. Session, WorkflowRun, Learning and Approval are pure folds in core,
recomputed on read and memoized in process by the store's high-water mark ([event-derivations.md](design/event-derivations.md)).
Cost is estimated from transcript usage times a dated price table and always labelled so; OpenTelemetry and GitHub
are not connected in this version and their cells say so, and Linear is read only for a feature's tickets (AGH-136
below). Actions (approving, starting, retrying, snoozing a learning) appear only as disabled, phase-tagged buttons;
accepting and rejecting a learning are the exception below.
The server is local only: loopback bind, `Host` and `Origin` checks, a path holding a control character refused
before any other check, 1 MiB request bodies (160 MiB for
`POST /agent-sessions` and `POST /agent-sessions/{id}/messages`, which may carry up to ten images and ten PDF or
text files attached in the chat), no CORS, and a CSP that keeps the app on its own origin (a UX mockup's own page
keeps a narrower one: inline styles and `data:` only, no script, no request; AGH-687). The writes only the owner's
page makes, the owner writes (`OWNER_WRITES`, AGH-699: the Hub config writes, a hub's platform sync and doctor fix,
the learning decisions, the Linear key, a feature's nickname), need the launch cookie on top of
this server's exact `Origin`, a same-origin fetch and a JSON body, as the run and item writes do: an `Origin` alone is
something any local process can send. In the container, which mints no token, they answer 404 `owner-writes-off`
([API.md](API.md#local-security)). A checked-in table names every write route's class, and a test fails for a write
route the table lacks and probes each one for its class's answers.
It reaches the network in two documented cases only: the learning decisions' explicit
pull request ([ADR 0024](adr/0024-learning-actions-from-the-app.md)), and a read-only, server-side read of Linear's
GraphQL API for a feature's tickets, only when `LINEAR_API_KEY` is set where `hub web` runs
([ADR 0025](adr/0025-reading-the-tracker-from-the-app.md)). The browser never contacts Linear. Agent sessions (AGH-165,
below) add no outbound call of the server: the `claude` processes it starts reach Anthropic as when the user runs
them. The approved UI design and the departures from it are in
[design/control-plane/](design/control-plane/README.md); the decisions are ADRs 0017 to 0025, 0031 and 0033 to 0037.

**Control-plane clarity (AGH-201, built).** What the owner could not use in the first `hub web` is now derived on read:

- **Session identity.** Each session carries a `label` (issue, workflow, repo, branch): the issue from its git branch,
  else its task worktree name, matched against the hub's tracker teams and branch prefix (`ACME-1511`; no match gives
  `null`, never a guess); the workflow is its first slash command or skill that is not a routine one (`/kickoff`,
  `/handoff`, …). Its `actors` are the main agent and each subagent by type, linked to the Agent call that started it.
  The stored `agent` value `main` is kept, never shown as a label, and deprecated in the API. The label's `title` is
  the session's name: the user's `/rename`, else the short title Claude Code wrote in the transcript
  ([ADR 0035](adr/0035-session-titles.md)); lists and tiles show it over issue, workflow, repo and branch.
- **Problems.** A failed tool, a non-zero Bash exit, a guard denial, an open or declined guard ask, an interrupt, a
  failed gate and a failed hook are typed problems, each with its tool, `where`, message, time and actor, resolved as
  `recovered` or `agent_continued` ("Handled by the agent"), `open` ("Agent is on it", while the session is live and
  the agent has not ended its turn since), `needs_you` or `by_you`. Live tiles turn red only for a needs-you problem;
  the session's "What went wrong" panel lists up to 5 summary lines, each linked to its event. The message is the
  short `error_message` of [ADR 0023](adr/0023-short-error-message.md) (below).
- **Learnings.** A learning shows its inbox note, read on request from the registered hub's `brain/_inbox/` and never
  stored (`note_unavailable` with the reason when it cannot be read), and is accepted or rejected from the app. Each
  decision opens a pull request in the hub repo through `hub_git` and records one `learning.accepted` or
  `learning.rejected` event from the `control_plane` source ([ADR 0024](adr/0024-learning-actions-from-the-app.md)):
  accept moves the note to the brain folder the owner picks (never `_inbox/`, `auto/` or `decisions/`) with `status:
  accepted`; reject archives it under `brain/_inbox/_archive/` with the reason. Nothing is written to a default
  branch, nothing is forced, and the user's checkout is never touched. This is the server's first network exception:
  on that explicit action, `git` and `gh` reach the hub's `origin` and GitHub with the user's own credentials. In the
  container image every hub is read-only and the actions are disabled with that reason. Since AGH-687 `hub web` can
  also decide up to 50 learnings of one project in one hub pull request (`POST /api/v1/learnings/decisions`): one
  commit on `<prefix>learning-triage-<stamp>`, one event per learning naming that pull request, and the batch refused
  as a whole when any decision is.
- **Features and Brain.** Feature detail renders the feature's records (spec, research, plan, eval) and its UX
  designs, each with its HTML mockup when it has one (`ux-*.html`, read-only, AGH-687), and its ACs with
  verification and evidence, and its tracker issues from `features.json` → `linear` (the source of truth, which `/feature`
  fills once it creates the issues) and the spec's frontmatter `linear:`; a per-project Brain browser lists the hub's `brain/` notes (never `brain/auto/`) and
  renders any one, with links between notes inside the app. Notes are read on request, at most 256 KiB, through one
  path rule (no `..`, no absolute path, no link, regular `.md` files under `<hub>/brain` only) and rendered with raw
  HTML off and a URL allow-list. A mockup is read alone, on request, through its own rule
  (`GET /api/v1/features/{project}/{slug}/mockups/{name}`): a name `ux-*.html` in the feature folder's top level, a
  slug that is one folder name, no link followed, a regular file of at most 1 MiB; anything else is a 404 (a name
  that is not `ux-*.html`, a 400). It is shown in a sandboxed frame, without scripts or network.

**Ticket planning (AGH-136, built).** A feature's phases now match what was delivered, and its tickets show their
Linear status ([ADR 0025](adr/0025-reading-the-tracker-from-the-app.md), records in
[design/feature-records.md](design/feature-records.md)):

- **Tickets from Linear.** `GET /api/v1/features/{project}/{slug}/tickets` serves each ticket of the feature (the
  plan's `tickets` in `features.json` plus the record's `linear` ids) with title, status (name and type), assignee,
  priority, estimate, a Linear link and its "blocked by" edges. `hub web` reads them through a read-only core port,
  `TrackerReader`, whose GraphQL adapter is the app's only Linear access: metadata only (never a description,
  comment or attachment), the key from `LINEAR_API_KEY` at call time, an in-memory cache (60 s, single flight, the
  last snapshot served as stale for up to 15 minutes after a failed read), nothing stored. Only this route and,
  while a browser tab is open, `hub web`'s ticket warmer call Linear (the warmer reads a feature's snapshot again when
  it is 14 minutes old, at most 224 features a tick; AGH-613); the Features list and detail use a warm cache entry,
  else the plan. Without a key or when Linear fails, the route still answers with the plan, a notice and a
  `tracker_problem` naming the cause; a hub with `tracker.transport: "mcp"` is read through GraphQL too when a key is
  there, so the app never spends tokens ([ADR 0060](adr/0060-hub-web-reads-linear-whatever-the-transport.md)).
  Titles and names are redacted; a link outside `https://linear.app/` is dropped.
- **Planning.** A pure core fold over the plan's `blocked_by` and Linear's relations: what can start now, parallel
  groups (dependency layers), a recommended order (topological, then priority, then plan order), waiting tickets with
  their blockers, cycles, blockers outside the feature and the critical path. It is a recommendation; the runner still
  decides (ADR 0014). A canceled ticket no longer blocks and is left out of every count.
- **Golden path.** Computed once in core and served on the list and the detail: the feature's own steps Spec, UX
  design, Research, Plan, Tickets, Build, Acceptance, Shipped (a ticket's implement, review and eval are the ticket's,
  not the feature's), each `done`, `current`, `partial`, `pending`, `skipped`, `blocked`, `unknown` or `unrecorded`,
  with progress and a reason. A step is done only when the whole feature satisfies it (the spec written, a brief alone
  leaving Spec current; every `ux-*.md` approved, or none when a later record exists (skipped); every ticket created;
  every ticket merged, Done in Linear; the latest whole-feature eval (`acs: all`) a SHIP, or a SHIP-WITH-OWNER-STEPS
  whose owner steps the owner signed off; Build and Acceptance done), and never while an earlier step is not. Ticket
  evals never make Acceptance done: with none whole-feature it reads "Not recorded" with the ACs they cover. Plan's
  meta is the plan's version. Without Linear, Build and Shipped are `unknown`, never done
  ([ADR 0043](adr/0043-two-level-feature-and-ticket-flows.md), proposed).
- **Ticket flow.** Each ticket has its own seven steps, Context, Preflight, Implement, Review, Eval, PR and Merged,
  folded from its review rounds, review record, evals and Linear and served on the tickets route; a step with no
  record before a later one with evidence reads "Not recorded". Feature detail shows them on each ticket's step bar and
  in its ticket panel.
- **Tickets outside features (AGH-426).** The Tickets list (`/tickets`) groups the newest sessions by tracker issue
  and shows the single-ticket work no feature plans (`/change`, `/refactor`, `/upgrade`, `/incident`, `/triage`,
  `/deliver`, `/review`, hub runs) by Needs you, In progress and Ended; Start ticket opens the New session dialog on
  the hub folder with `/change`. It is derived on the client from `GET /api/v1/sessions`, no new route
  ([design/control-plane/specs/20-tickets.md](design/control-plane/specs/20-tickets.md)).
- **Evals per delivery.** Each evaluation is its own file, `brain/features/<slug>/evals/<delivery>.md`, with its
  scope in frontmatter (tickets, ACs, PRs, commit); none is overwritten. For each AC the latest eval naming it
  decides. A legacy `eval.md` is read as one delivery, `legacy`. The Eval tab lists every delivery.
  Beside each `.md` the evaluator writes `evals/<delivery>.json` (`agent-hub/eval/1`), and `/feature` saves each
  reviewer's JSON block to `reviews/<ticket>/<reviewer>-r<N>.json` (`agent-hub/review/1`); `/feature` gates review
  and ship only on files `hub validate-output` accepts, re-asking a reviewer or re-dispatching the evaluator once
  (ADR 0028).
- **Spec amendments.** An approved spec is never rewritten: changes go in its `## Amendments` section, new ACs take
  the next free number, a withdrawn AC stays listed (`withdrawn: true` in `features.json`) and no id is renumbered.
  The planner, evaluator and requirements-analyst templates and `/feature` say so, and `hub doctor`'s
  `features.tracker` rule checks the new records.

**Agent sessions (AGH-165, built).** `hub web` opens and drives Claude Code sessions, as the desktop app does
([ADR 0031](adr/0031-driving-claude-code-sessions-from-the-app.md), routes in [API.md](API.md#agent-sessions), design
in [design/agent-sessions.md](design/agent-sessions.md)):

- **Engine.** "New session" on the Sessions screen starts the user's own `claude` (found on `PATH`) through the
  Claude Agent SDK, in the registered hub, one of its repos or one of their existing worktrees, picked by an opaque id
  (never a path from the browser), with the CLI's default setting sources: the workdir's CLAUDE.md, the hub's hooks
  (the guard still applies, before any prompt; in `auto` its ask becomes an owner card, and the session gets the
  workspace folders and the hub's allow rules, [ADR 0070](adr/0070-hub-web-sessions-guard-asks-and-permissions.md)),
  skills and agents. A session with every tool and no restriction may read the hub, its repos and `hub web`'s temp
  folder, and gets the `permissions.allow` rules of the hub's `.claude/settings.json` and
  `.claude/settings.project.json`, so these reads run without a card, as in a trusted terminal (AGH-905). In
  `acceptEdits`, these folders also take edits with no card, as the session's own folder does: such a session can edit
  the hub, each repo's main checkout and the temp folder. The guard's paths (`guard.ask_before_edit`, a test's
  assertions) still ask. Restricting writes in the main checkout is AGH-909. The guard and the deny rules still win, `hub web` never writes trust to `~/.claude.json`, and the chat's "Session started" line
  lists what it passed. A guard card shows the guard's reason and the call, with Allow once and Deny only. The SDK is
  the optional extra
  `agent-hub[sessions]`, which a hub's `./hub web` installs on its own (AGH-863; every other `./hub` command runs
  without it); without it, or without `claude`, the screen says why and every write answers 503.
- **Control.** Send messages (also while a turn runs), interrupt, answer permission prompts (allow once, deny with a
  message, always allow one suggested rule; `AskUserQuestion` and plan approval too; unanswered in a day is a deny,
  [ADR 0059](adr/0059-auto-mode-offered-in-every-app.md); a subagent's request stays open after its turn ends, and
  each request ends with exactly one decision, AGH-906), change mode (`default`, `acceptEdits`, `plan`, and `auto`,
  which every app offers and only the dev app preselects, [ADR 0059](adr/0059-auto-mode-offered-in-every-app.md);
  never `bypassPermissions` or `dontAsk`), model (an alias,
  `default`, `opus`, `fable`, `sonnet` or `haiku`, or a model id), effort (`low` to `max`, or the CLI's own pick) and
  Ultracode, each also chosen at start and kept when the session reopens (AGH-681), close,
  resume or fork a past session of that workdir, delete an ended one. A message to an ended local session (not
  `log_full`) whose Claude conversation is still listed reopens it in place, same id and log (AGH-262). At most 4 live
  sessions; at the limit a new one ends the one idle the longest (a message reopens it in place), so only sessions
  busy or waiting for you refuse one, and the refusal lists them (AGH-263, AGH-906); an idle one with nothing open
  ends after 30 minutes; every limit is a `hub web` option with an
  `AGENT_HUB_*` variable. Each `claude` child ends with `hub web` (within 5 s). When `hub web` starts again, after a
  clean stop or a crash, a local session that was busy or waiting for the owner when it went down reopens in place on
  its own, with a message from `hub web` that says when it went down and what was lost (the running command, or the
  question to ask again); every request left open is denied `by: server`. At most `--sessions-max` reopen, waiting
  ones first; an idle session stays ended (a message reopens it), and one that cannot reopen stays ended with an error
  that says why ([ADR 0071](adr/0071-sessions-reopen-after-hub-web-restart.md)).
- **Log and stream.** Each session's log (gap-free `seq`) is streamed over SSE with `Last-Event-ID` replay; text
  deltas live only in memory. A session `hub web` drives links to the hook-observed Session by Claude's session id
  ("Open chat"), and its live tile shows `waiting` while a permission request is open.
- **Access.** The `/api/v1/agent-sessions/**` routes need the cookie the printed `/?token=` address sets (per launch,
  `HttpOnly`, `SameSite=Strict`); writes also need the server's own `Origin` and a JSON body; no WebSocket is served.
  Every other route is unchanged; a screen read ([ADR 0056](adr/0056-screen-shaped-reads.md)) carries agent-session
  data only for a request that passes the same cookie and `Origin` checks, else those parts are null. In the container,
  session control is off (404) and no token is minted.
- **Data.** Only these sessions' conversations are stored, in the `hub web` database, redacted before storage, kept
  30 days after the session ends (or deleted at once); the owner's live view is not redacted, a reload shows the
  stored copy. No server log line holds conversation text. Cloud sessions are link-out guidance through the CLI
  (`claude --cloud`, `--teleport`); the platform never calls claude.ai itself. The log also keeps what a restart
  needs ([ADR 0071](adr/0071-sessions-reopen-after-hub-web-restart.md)): the `close` body's `before` (`waiting`,
  `busy` or `idle`), the `permission.decision` that denies a request left open `by: server`, and the
  `user.message` `by: server` that reopens a session.

**Sessions and chat (AGH-234, [ADR 0033](adr/0033-sessions-and-chat-interaction-model.md)).** One Sessions screen
replaces Live sessions and the separate list of driven sessions (design in
[14-sessions-list.md](design/control-plane/specs/14-sessions-list.md)):

- **One tab.** The sidebar has one Sessions entry with the live badge; `/live` and its deep links redirect to
  `/sessions?view=grid` (`group=` becomes `within=`), and `g l` opens the grid. A grid (tiles) and a table view share
  the same filters, saved views and period.
- **Status sections.** Both views group sessions as Waiting, Live, Idle, Ended or failed (failed in red text), each
  section its own paginated `GET /sessions?status=` query with its own count; the period filters the Ended section
  only. `Session` carries the tile fields `LiveTile` has, derived on read; no new route or migration, and the event payload allow-list does not change.
- **Driven sessions in the same list.** A session `hub web` drives shows once: as its observed twin with a "Chat"
  badge, or, with no twin (`AgentSession.observed_session_id` null), in its own status section. Every tile and row
  has a visible Open (or Open chat, Answer) and a real link. New session is a short dialog: where, and the prompt
  written in the chat's message card with its images and files
  ([agent-sessions.md](design/agent-sessions.md#new-session-the-first-prompt-in-the-chats-card-agh-421)).
- **Chat.** The chat stays a full page and behaves as a chat client: it opens at the latest entry, follows the stream
  only at the bottom, keeps header, composer and Stop on screen, and has message time and Copy, code labels, clear
  tool states, a saved draft, a `/` menu and keyboard paths for permissions
  ([agent-sessions.md](design/agent-sessions.md#chat-behaviour)). Transport, access and storage stay as ADR 0031 set.
- **Syntax highlighting ([ADR 0034](adr/0034-syntax-highlighting-in-the-chat.md)).** A completed fenced block in one
  of about a dozen languages is coloured by `lowlight` (MIT; highlight.js grammars, BSD-3-Clause) from a lazy chunk,
  rendered as React nodes by our own walker (no `innerHTML`), with design-token colours in both themes. A block still
  streaming, an unknown language and a block over 2,000 lines or 64 KiB stay plain.
  [ADR 0052](adr/0052-syntax-highlighting-across-the-app.md) (AGH-596, proposed) colours every other code and file the
  app shows the same way, through one `HighlightedCode` component, a file's language by its extension.
- **Credit.** Open WebUI (github.com/open-webui/open-webui, Open WebUI License, a BSD-3 variant with a branding
  clause) was read as design study material at commit `6a18585` (v0.12.2) for chat and list interaction patterns.
  We write our own React code. Nothing was copied, no asset or branding is used, and `NOTICE` and `LICENSES/` do not
  change. Open WebUI is not affiliated with, and has not endorsed, this project.

**Live playground, Discuss and Studio (AGH-262, [ADR 0036](adr/0036-live-playground-and-auto-mode.md)).** Ways to
work on a hub's artifacts, and on agent-hub's own web app, with Claude from `hub web`:

- **Playground.** `make playground` runs a conductor `hub web` (7420, from a copy of the checkout taken at each
  start) that drives the sessions, with no limit on live ones (`--sessions-max 0`,
  [ADR 0042](adr/0042-no-live-session-limit-in-the-playground.md)), and `make live`: the checkout's API on 7421, restarted on each Python change, and
  the web app on 5173, whose proxy sends the agent-session routes to the conductor, so a change never ends a session.
  One address (`/__playground/session?token=`) signs the browser in. The dev app's shake and New session start in
  the served checkout's project and folder, preselecting Claude Code's `auto` mode; built apps offer it without
  preselecting it ([ADR 0059](adr/0059-auto-mode-offered-in-every-app.md)).
- **Export.** `make playground-export` turns the playground's validated commits into a delivery's input, in the
  ignored `.playground/exports/<stamp>/`: the changes grouped by screen or package, the owner's requests, the
  reference patch and each touched screen captured on synthetic data, the delivery's visual baseline (AGH-263,
  [design/playground-export.md](design/playground-export.md)).
- **Discuss.** A right-hand panel holds one driven session per feature, workflow, skill, agent, hook or note on
  screen, started in the hub folder with that artifact as context; a feature opens it on arrival, and an acceptance
  criterion or a selected passage can be pointed at. A screen with no artifact is itself the subject: the first
  message carries its text and a screenshot (AGH-273).
- **Studio.** Create a skill, an agent or a hook with Claude: the session writes a draft under `.hub-drafts/<id>/`
  in the hub and the preview renders it as the catalog card it will be. The Skills catalog has a tab per kind.
  An existing item opens the same way from its detail (Edit with Claude, AGH-271): Claude edits a copy in the draft
  folder, the preview shows the change as a diff against the current version, and Publish writes it over the item.
  The server writes on Publish (AGH-298, `POST .../skills/drafts/{draft_id}/publish`): Claude only edits the
  draft, and the route lands it on the item (or a new item) through the restore's write step, recording the item's
  version first and a `publish` version after, then removes the draft.
- **Session names.** A session's name is the title Claude Code writes in its transcript, or the user's `/rename`,
  stored as `session.title` ([ADR 0035](adr/0035-session-titles.md), below).

**Skills tab (AGH-164, built; named Toolkit since AGH-271).** Knowledge › Toolkit shows what a hub's agents can do, read from its files on request;
only the version history below is stored, and only its restore and the Studio's Publish write into the hub:

- **Catalog.** `GET /api/v1/projects/{project}/skills` lists the hub's skills, agents and hooks: the base plugin
  `plugin/hub-workflow/`, the project and other plugins under `plugin/`, real entries in `.claude/skills/` and
  `.claude/agents/`, and the hooks of `.claude/settings.json`, `.claude/settings.project.json` and each plugin's
  `hooks/hooks.json` (never `settings.local.json`). Each item has an origin (`managed` per `hub.lock`,
  `project-owned`, `local`), an invocation mode (`user-only`, `model-only`, `both`, or `neither`, shown as "Hidden"),
  its invocation line and its use in the last 30 days (a fold over the stored events: a typed `/name` and a `Skill`
  call, an `Agent` call by type; signals of one invocation within 5 s count once; the same fold gives runs over 7,
  30 and 90 days and the last use, for the Portfolio and `hub skill-usage`, AGH-482; it also counts the calls of the
  hub's knowledge tools `mcp__hub__search`, `mcp__hub__read` and `mcp__hub__propose` by the main sessions and by their
  subagents, which `hub skill-usage` prints after its table and the Toolkit shows in a fold, AGH-699). Third-party
  plugins named by the marketplace or `enabledPlugins` are listed with their pin and "not in this hub": nothing is
  fetched. Search and facets (kind, origin, mode, has diagnostics) live in the URL query.
- **Detail.** An item is addressed by `kind/source/name`, `source` being the folder it comes from (`claude` for
  `.claude/`, `settings` / `settings-project` for those files' hooks); every source of a duplicate name is listed.
  The detail shows the frontmatter (unknown keys flagged "not understood by Claude Code"), the body rendered (raw HTML
  off, a URL allow-list, `!` dynamic context shown as text) or raw, its table of contents, a structure derived from
  the text and labelled so (numbered steps, agents, skills, commands, gates), uses and used-by links, bundled files by
  role (text served inert by a server-issued id), an approximate context cost (characters / 4), and diagnostics
  (`name_invalid`, `description_missing`, `reference_not_found`, `not_linked`, `modified_since_sync`, …). A hook shows
  its event, matcher, command, source file and active / not-synced state. Nothing is run.
  A step that states its type (a leading `` `agent` ``, `` `script` ``, `` `gate` `` or `` `human` ``) carries it as
  `declared_type`, which wins over the word guesses (only declared gates show as gates when a step declares one), and
  `summary`, the plain rest of its first line (AGH-271).
- **Bounds.** The tree is listed stat-only through `HubFileReader.skill_sources` and read through
  `read_skill_file`, never through a link (a link that leaves the hub is `link_outside_hub`); at most 500 items per
  kind, 200 bundled files per skill, 2,000 hooks, 256 KiB per file and 16 MiB per catalog. Past a bound the catalog
  says `truncated` with a notice; an over-cap file is listed with `too_large` and no text. The catalog is memoized per
  hub by its listing's fingerprint.
- **Version history (AGH-295: capture, history, diff, restore and the server publish; [ADR 0039](adr/0039-item-versions-and-server-writes-to-the-hub.md)).**
  The catalog and the detail, and the Workflows list and detail, record a version of each unit they show in
  agent-hub's database (table `item_versions`): a skill's whole folder, an agent's file, a hook's whole file (every
  hook of a file shares it), a hub workflow's file. A
  unit seen for the first time gets an `external` baseline marked `first`; one whose content hash differs from its
  last version gets an `external` version (two edits between reads are one). The stat mark of each unit is memoized,
  so a warm read reads no unit and no database row, and an edit that keeps size and mtime is noticed at the
  next real change. Nothing is stored for a unit with a secret match (r1), past the bounds (256 KiB per file,
  `SKILL.md` and 200 bundled files) or that cannot be read; a link is versioned at its target, never
  `settings.local.json`. A catalog read stops reading new units once 16 MiB have been read (the read that crosses it
  still finishes); the rest wait for a later read. A capture that cannot write within the database's busy timeout
  answers 503, and the next read captures again. The hub's files stay untouched.
  `GET .../skills/{kind}/{source}/{name}/versions` and `GET /api/v1/workflows/{project}/{name}/versions` list a
  unit's versions newest first (1 to 200 a page, default 50, with a cursor), after capturing that unit, with its
  `state` now (`ok`, `too_large`, `secret`, `unreadable`), whether `hub.lock` manages it and how many items share it
  (the hooks of one file list the same versions); `.../versions/{version_id}` serves one version's files (texts and
  executable bits), only within the item's own unit. An item with no unit (a link, a built-in) has no history (404).
  `POST .../versions/{version_id}/restore` (Toolkit and Workflows) writes a version back into the hub's tree, the
  first route that does: a file through a temporary file and a rename, a skill folder staged beside it and swapped in
  (its files and executable bits equal to the version, its hidden entries kept), a hook's whole file. One write runs
  at a time. In order: the hub must be writable and have an effective identity, no component of the path may be a
  link and the unit must be readable whole (else 409 `hub_read_only`, `no_author`, `link_in_path`,
  `unit_unreadable`); a version equal to the disk writes and records nothing (`changed: false`); the disk's content
  is recorded first as `external` when it changed, so a hand edit stays restorable; a unit with a secret match on
  disk is refused (409 `secret_unversioned`), and one `hub.lock` manages needs `confirm_managed: true` (else 409
  `managed_confirmation_required`); then the write, and a `restore` version naming its source (`restored_from`) by
  the hub's effective identity. A failed write records nothing more and answers 500 without a path. Restore is a
  strict write that needs `hub web`'s launch cookie; in the container it answers 409 `hub_read_only`. It never runs
  git: the change shows in the hub's working tree.
  `POST /api/v1/projects/{project}/skills/drafts/{draft_id}/publish` (AGH-298) is the Studio's Publish, through the
  same step and gates: body `target` (`{kind, source, name}` of the item the draft edits, or `null` for a new item in
  `plugin/<project>/`) and `confirm_managed`. It reads `.hub-drafts/<draft_id>/` whole within the bounds (else 413),
  never through a link (409 `link_in_path`), as a valid item of the draft's kind (else 422 `draft_invalid`); a new
  item, or a rename, onto a name its kind has is 409 `item_exists`. A skill edit writes the draft's files over the
  folder and keeps the rest (a rename moves it, hidden entries and all), an agent's file is replaced, a hook's draft
  replaces that one hook in its file, and a new hook merges into `plugin/<project>/hooks/hooks.json` with its
  scripts. It records a `publish` version naming the draft (`draft_id`), then removes the draft, also when the draft
  equals the item (`changed: false`); a draft already named by a `publish` is spent (409 `draft_already_published`,
  the draft kept), and a draft that could not be removed answers 500 `draft_not_removed` with the item published.

**Workflows (AGH-225 API, AGH-226 screen).** `GET /api/v1/workflows` lists each project's workflows (the
hub's `workflows/`, then the built-ins; [workflow schema](design/workflow-schema.md)) with their source (`hub` or
`builtin`), revision and counts, and every file that does not load as a problem (file, line, key, message);
`GET /api/v1/workflows/{project}/{name}` gives one workflow's document as written and its layers (each node's id, type
and `depends_on`). Both read the files on request through the generator's discovery; each hub workflow they show
(the file the discovery loaded, `.yaml` or `.json`) is captured into the version history above, marked by its own
entry of the discovery's listing fingerprint (so an edit re-reads only that file; one list shares one 16 MiB read
budget across its hubs), while a built-in, a file that does not load and a pack's other files (`prompts/`,
`scripts/`, `fixtures/`) are never versioned. Workflow runs
read any engine run: node ids as recorded, `skipped` steps with their cause, failure kinds, the run's `status`,
`outcome`, `revision` and `content_hash` ([event derivations](design/event-derivations.md)). The Workflows page
(`/workflows`, sidebar group Improve) lists them with their source and the files that do not load; a workflow's page
draws its graph by layers (a column per layer, arrows for `depends_on`, a list view as its text alternative, a
keyboard-reachable node panel) and shows its document read-only. Run detail draws an engine run as that graph, each
node with its state, attempt, skip cause and failure kind (issue-to-pr runs keep their stage pipeline), and the
Workflow runs list filters by workflow and failure kind.

**Scenarios (AGH-363 API, AGH-364 screens, built).** `GET /api/v1/scenarios` lists each project's scenarios and the
files that do not load, `GET /api/v1/scenarios/{project}/{name}` gives one with its steps, the project's environments
and its scenario runs, and `GET /api/v1/scenario-runs/{id}` a scenario run's record (steps, polls, captures,
decisions, findings, workarounds, investigations and the actions' draft state, read on each request). The writes are
strict local writes ([ADR 0040](adr/0040-hub-web-keeps-local-settings-writes-hub-files-and-runs-checks.md)) that go
through the CLI: `POST …/plan` (a `hub scenario plan --json` child), `POST …/runs` (plans first; a deny answers 409
and starts nothing), `POST /scenario-runs/{id}/investigation` (one read-only session per investigation gate),
`POST …/answer` (pick, retry or stop) and a finding's issue (created at most once) or inbox note; a run written as
blocks adds its breakpoints, Step and Continue (run writes through `hub scenario break|step|continue`), a paused
run's values (a read behind the launch cookie) and a scenario's migrate (an item write), see
[API.md § Scenarios](API.md#scenarios) (Debugging and migration). `GET /workflow-runs`
takes `kind=workflow|scenario`, and the Workflow runs screen asks for workflow runs only. The screens are Scenarios
(`/scenarios`), a scenario (`/scenarios/:project/:name`: steps, the plan for a chosen environment, Start) and a
scenario run (`/scenarios/:project/:name/runs/:runId`); `/runs/:id` of a scenario run redirects there
([screen spec 23](design/control-plane/specs/23-scenarios.md)). The tablet layout, the timeline keys and polish are
AGH-458.

**Playground delivery (AGH-314, built).** What the owner validated in the live playground of 2026-10-17/18
([ADR 0036](adr/0036-live-playground-and-auto-mode.md)), delivered as one change; the writes and runs it adds are
[ADR 0040](adr/0040-hub-web-keeps-local-settings-writes-hub-files-and-runs-checks.md):

- **Sessions** reads as an inbox: a summary strip of counts that filters the list, then Needs you, Working, Your turn
  and Finished (the latest five, more on request), each a table with a status badge, a Chat or Terminal tag, what the
  session does in plain words and one visible action. A driven chat carries its last prompt, last reply (redacted,
  280 characters) and changed files (`agent_sessions` columns, migration 0006). `GET /agent-sessions?wrote=<path>`
  lists the sessions whose tool calls wrote a file.
- **Chat**: a header with Review changes, an Events link and a Session actions menu; a one-line live activity bar and
  a Steps drawer (Ctrl/Cmd+Alt+.); Changed files opens on the net diff of every change; a turn's result ends every
  message folded into it. An ended terminal session can be continued in the chat from its detail.
- **Features** groups In progress (the features that need you first) and Shipped with search and filters; a feature
  can get a nickname kept on this machine (`GET`/`PUT /feature-names`). **Feature detail**: a calm golden path, one
  Waiting for you banner pointing to each owner wait (a plan change request first, which opens its ticket's panel;
  each acceptance prompt is on the Eval tab: the owner sign-off, `POST /features/{project}/{slug}/owner-signoff`, a
  SHIP eval with `provenance: owner`; since AGH-695 a strict write that needs `hub web`'s launch cookie, as a restore,
  so an agent session cannot sign off for the owner), a ticket panel per ticket (its preflight runs, local notes and discoveries from
  `GET …/tickets/{ticket}`, and a plan change request's Approve or Decline with a note: through its run's gate, or,
  when the run is gone, `POST …/change-requests/{n}/decision`, which creates the request's decision file once), an
  Eval tab with history per scope and who ran each eval, Approve at the end of the spec, research and plan
  with the spec's open questions, ticket sessions on each ticket, and Run on an AC's recorded check (with Claude by
  default, or `POST …/acs/{ac}/check-runs`, never recorded).
- **Workflows** lists one plain row per workflow (`step_types`, `inputs` and an outline in the API) and a detail as a
  step list; New workflow asks a Claude session to write and validate the YAML in the hub.
- **Settings** connects Linear with a key kept on this machine (`GET`/`PUT`/`DELETE /tracker/linear`; the environment
  still wins) and syncs a hub pinned to another release (`POST /hubs/{id}/platform-sync`); **Health** counts the
  findings `hub doctor --fix` fixes (it rewrites every `brain.leak` on the brain side) and runs it
  (`POST /hubs/{id}/doctor-fix`). Neither commits in the hub.
- **Hub config** (`/projects/{project}/config`, sidebar, `g c`) shows per repo the default branch, the branch, commit
  and PR title patterns, the checks, who commits, guard and blocked words, the tracker and the models, each with its
  layer (`GET /projects/{project}/config`), and edits the developer's `hub.local.json`
  (`PUT /projects/{project}/config/local`). Its Repositories section adds, changes and removes a repo in `hub.json`
  as `hub repo` does (`POST /projects/{project}/config/repos`, ops `add_repo`, `set_repo`, `remove_repo`; a refusal
  is a 422 "This change was not saved" with the CLI's lines; the change is left uncommitted, ADR 0040; AGH-578).
- The Portfolio, Brain note frontmatter and the shell's scrolling are calmer; every screen above has a visual test on
  the demo data ([TESTING.md](TESTING.md)).

**Playground delivery 2 (AGH-384, built).** What the owner validated in the playground after v0.17.0, as one
change; the live-session limit is [ADR 0042](adr/0042-no-live-session-limit-in-the-playground.md):

- **Features** leads In progress with the features that need you (a warning, or a live session waiting on you), and
  the sidebar badges Features with their count. **Feature detail**: per ticket an AC meter and a last PR column
  (`TicketRow.pr_url`, from its review record), AC links into Criteria with a hover preview, the evals folded by
  ticket as a tree with a Waiting for you callout, and the owner sign-off of one eval's owner steps (SHIP or NO-SHIP
  with a note). A ticket blocked only by one in review starts on the blocker's branch:
  `hub worktree --stack-on <PR url>` creates that repo's worktree from the pull request's head branch and the other repos' from their default
  branch (`--base BRANCH` starts every repo from one branch); a session belongs to the issue its first prompt names.
- **Session review**: the changed files split by kind (Code, Reviews & specs, Learnings, Scratch; only code is
  reviewed and counted), read from git per repository (`GET /agent-sessions/{id}/repo-changes`: the branch against
  the branch it was started from, files, commits, `…/repo-changes/commit` for one commit's diff of a file,
  `…/repo-changes/file` for a file as a commit has it, which a pull request's diff expands into around its hunks),
  with each repository's pull request and state; what a read found is recorded on the session (`review_targets`,
  migration 0007), so the review outlives its worktree. The code can show its tests apart, files that end as they
  began sit in a Discarded tab out of the review, and diffs are coloured in the file's language, as on GitHub.
- **Chat**: opens at the latest message or the pending card; open questions answered by options; links to URLs,
  pull requests, tickets and review files; the slash menu holds the hub's skills and agents anywhere in the message.
  Background agents and commands stay visible after a turn (task records, a Background drawer, a closing card,
  `POST /agent-sessions/{id}/tasks/{task_id}/stop`), and a session on a ticket is named by the ticket.
- **Toolkit** holds Workflows as a tab (`/workflows` redirects), with kind tabs, a filter toolbar and Your drafts;
  **Hub config** shows one view of the values agents use and who set each. Generated hubs' `/feature` has
  implementers change files with Edit or Write only.

**Playground delivery 3 (AGH-687, built).** What the owner validated in the playground (snapshot `20261106T092037Z`),
as one change:

- **Session review**: with code changed in more than one repository, the Code tab shows one repository at a time on
  request, each named by its folder (never by a logical or), with its own files, pull request, progress and code and
  tests split ([agent-sessions.md](design/agent-sessions.md), AC-687.1.x).
- **Scenario builder**: one editor at a time. A selected step opens in place with its essentials and the rest under
  More details; its full editor opens in the side panel only on request. A Wait until reads as a poll. Below 1920 px
  the builder's left column is a rail, and the app sidebar folds to its rail on that page only.
- **Learnings**: marks kept in the browser, sent as one hub pull request per project (above).
- **Feature detail**: a UX designs tab with each design's HTML mockup and comments pinned on it; the `ux-designer`
  agent writes the mockup beside each design. A done Context step links to the ticket's context brief.
- **Shell**: each browser tab is named after its screen, `<screen> · <project> · agent-hub` (the project only on a
  project's route, a repeated part dropped), and the app has a favicon.

**Playground delivery 4 (AGH-842, built).** What the owner validated in the playground after v0.35.1 (snapshot
`20261114T171258Z`), as one change:

- **The launch cookie, one rule for the whole app** ([ADR 0065](adr/0065-shared-launch-token-file-and-one-launch-cookie-rule.md)):
  `hub web --token-file` shares one launch token, and one cookie, between servers of one launch (the playground's
  conductor and live API). The API marks every operation that needs the cookie in its OpenAPI document; the shell
  read says whether the browser holds it. Without it, a banner says the page is read-only and how to unlock it, and
  every control of such an operation is disabled with the reason, before any request
  ([control-plane README](design/control-plane/README.md), AC-842.1.x).
- **The review drawer uses the whole window**: its view switch stays on one line; it can fill the window, wrap long
  lines and hide the file list ([agent-sessions.md](design/agent-sessions.md), AC-842.2.x).
- **The owner closes features** ([ADR 0066](adr/0066-owner-decides-a-features-status.md)): a Status menu on the
  feature page marks it shipped, closed, paused or reopened, recorded in the feature's `status.md`. The Features list
  groups features by what the owner can do: Needs you, Active, Ready to close, Quiet (no activity for 14 days),
  Paused, and Shipped and closed, with Project and Last activity on each row, a Project filter and a selection to mark
  several at once ([17-features.md](design/control-plane/specs/17-features.md), AC-842.3.x). Owner checks on finished
  code no longer count as needing the owner.

## Data sources and event model

Almost all of the data already exists. The platform normalizes five sources into a single event stream per session.

| Source | What it brings | Latency |
| --- | --- | --- |
| Claude Code hooks | Session start and end, each tool use, prompts, permission requests | Real time |
| Transcripts (`~/.claude/projects/*.jsonl`) | Full messages, recorded reasoning, tool calls and results | After each turn |
| Claude Code OpenTelemetry | Tokens, cost, duration, errors | Real time |
| Workflow executor logs (today `.agent-runs/`) | Step, gate, outcome, failure reason | Per step |
| GitHub and tracker (Linear) | Issues, PRs, commits, CI, review | Polling or webhook |

**Canonical event:** `{project, session, type, timestamp, source, source_id, payload, repo, agent, workflow, step}`.
`project`, `session`, `type`, `timestamp`, `source` and `source_id` are required; `payload` is a JSON object (empty by
default); `repo`, `agent`, `workflow` and `step` are optional. Unknown fields are rejected.

- `type` is a closed list: `session.start`, `session.end`, `tool.call`, `tool.result`, `message`, `reasoning`, `decision`,
  `gate.request`, `gate.result`, `learning.proposed`, `learning.accepted`, `learning.rejected`, `step.start`,
  `step.end`, `run.end`, `session.summary` (the last five added in Phase 2 for runs, rejected learnings and stored
  summaries), `session.title` ([ADR 0035](adr/0035-session-titles.md)), and a scenario run's `expect.poll`,
  `context.capture`, `action.start`, `action.end`, `policy.decision`, `finding`, `workaround.start` and
  `workaround.end` ([ADR 0041](adr/0041-scenarios-actions-and-enforced-access.md); a standalone `hub action run`
  emits its `policy.decision` and `action.*` events under the session `action:<uuid>`), and a debugging scenario
  run's `debug.pause`, `debug.command` and `debug.breakpoints` ([ADR 0049](adr/0049-scenario-blocks-and-run-control.md):
  `hub scenario run --break`, `break`, `step` and `continue` emit them, metadata only).
- `source` is a closed list: `claude_code`, `transcript`, `otel`, `executor`, `github`, `linear` and `control_plane`
  (an action the user took in `hub web`, added by AGH-201: a learning decision). Widening either list later is a
  compatible change.
- `timestamp` is an ISO 8601 string with an offset (numbers and naive times are rejected) and is stored in UTC.
- `project`, `session` and a payload's `run` are at most 200 characters; a longer one is refused at ingestion (the
  line's reason in `hub collect`, 422 on the hook route), so every id fits a detail path and a list cursor.
- **Identity and idempotency:** `(source, source_id)` identifies an event. Ingesting an identical event again is a
  duplicate and is skipped; a different event with the same key is a conflict and fails the batch. Nothing stored is
  ever overwritten. One exception keeps a widened allow-list from failing re-ingestion: two events with the same key
  that are equal once the keys a release added to their type (`ADDED_KEYS_V2`: `skill` and `to` on `tool.call`,
  `error_message` on `tool.result`, `git_branch` on every type but `session.start`, and the workflow engine's
  `revision` and `content_hash` on `step.start` and `run.end`, `failure_kind` and `skip_cause` on `step.end`) are
  removed from both are duplicates, and the stored row is kept ([ADR 0023](adr/0023-short-error-message.md)).
- The input format of `hub collect` is JSON Lines, UTF-8, one event per line (records split on `\n`); blank lines are
  skipped and duplicate JSON keys are rejected.
- The store adds two fields of its own at append: `event_id` (a UUIDv7, the SSE id and the API's event id) and
  `received_at` (UTC; NULL for rows stored before Phase 2). The identity stays `(source, source_id)`; session and run
  ids stay the sources' own.

**Privacy: metadata only, redacted.** Transcripts and hooks can contain secrets and personal data, so every entry point
(hooks, transcripts, run records and JSON Lines) goes through one core use case, `IngestEvents`, which applies two rules
before anything is appended, and the data stays on the machine in v1:

- **Redaction** (rule set `r1`, `agent_hub.core.redaction`): every string of the payload, at any depth, keys included,
  and the labels `repo`, `agent`, `workflow` and `step`. A known secret is replaced whole by `[redacted: <kind>]`; the
  kinds are `github token` (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`), `linear key` (`lin_api_`),
  `anthropic key` (`sk-ant-`), `openai key` (`sk-`, `sk-proj-`), `aws access key` (`AKIA`/`ASIA` + 16), `aws secret`
  (`aws_secret_access_key` assignments), `bearer token`, `private key` (a whole PEM block), `url credentials`
  (`scheme://user:pass@`) and `secret` (a `NAME=value` or `"name": "value"` whose name says secret, token, password,
  passwd, api_key, apikey, private_key or credential, with a value of 8+ characters). Redaction is idempotent and runs
  before any truncation; a rule change is a new rule set version and a release note.
- **Metadata only**: no prompt, message, reasoning, successful tool output, file content or diff text is stored. A
  session's short title ([ADR 0035](adr/0035-session-titles.md)) is kept like the other short texts. The
  one body excerpt is a failed tool's short error message ([ADR 0023](adr/0023-short-error-message.md), partially
  superseding [ADR 0019](adr/0019-metadata-only-events-and-redaction.md)): `tool.result` with `status: error` keeps
  `error_message`, the error text redacted with `r1`, whitespace collapsed, redacted again and cut at 300 characters
  (redact, then truncate); an interrupt keeps none. Each type keeps only the payload keys of one table in core
  (`agent_hub.core.events.payload_keys`, "Payload kept" below), plus `run`, `step`, `attempt`, `agent_id` and
  `git_branch` on any type. The source adapters build payloads from that table, and `IngestEvents` drops (never
  rejects) any other key after redaction. **Change to
  `hub collect FILE` (Phase 2):** a canonical JSON Lines payload is now trimmed to that table too, so a key outside it
  (a Phase 0 payload's `input`, `output`, `prompt`, `content`…) is not stored. Release note: re-collecting a file whose
  events were stored before this change, with keys the table drops, now reports a conflict for those events (the
  trimmed event differs from the stored one), as any changed re-ingest does.
- **Outside the events** (not an exception to the rules above, which are about what sessions and hooks send): the
  database also keeps the text of hub files in two derived stores, item versions ([ADR 0039](adr/0039-item-versions-and-server-writes-to-the-hub.md))
  and the knowledge index ([ADR 0044](adr/0044-team-memory-git-source-local-index-and-hub-mcp.md)), both read from
  files the developer already has. Item versions keep out a unit when a rule of the redaction set `r1` matches
  (`has_secret_match`); the knowledge index keeps a file's text redacted with `r1`, every field of its row (title,
  frontmatter values, body, links and hash) taken from the redacted text (AGH-696). No transcript or session content
  enters them.

**Payload kept** (every short text is redacted, then truncated; "chars" are characters):

| Type | Keys kept |
| --- | --- |
| any type | `run`, `step`, `attempt`; `agent_id` (the subagent that emitted it); `git_branch` (the transcript line's branch, 200 chars) |
| `session.start` | `trigger`, `cwd`, `git_branch`, `permission_mode`, `model`, `transcript_path` |
| `session.end` | `end_reason`, `outcome` |
| `message` | `role`, `chars`, `turn`, `slash_command` (name only, 80 chars), token usage (`message_id`, `model`, input, output, cache read and cache write tokens) |
| `reasoning` | `chars`, `turn` |
| `decision` | `text`, `turn` |
| `tool.call` | `tool`, `tool_use_id`, `turn`, repo-relative `path`, `lines_added`, `lines_removed`, `new_file`, `command` (Bash, 500 chars), `pattern` (Grep/Glob, 200), `url` (WebFetch, no query), `mcp_server`, `mcp_tool`, `arg_keys`, `subagent_type` and `description` (80), `skill` (the Skill tool's skill, 80), `to` (SendMessage's recipient, 80) |
| `tool.result` | `tool`, `tool_use_id`, `turn`, `status`, `exit_code`, `duration_ms`, `output_bytes`, `error_line` (first line, 200), `error_message` (failed tools only, 300), `rule`, `hook` |
| `gate.request`, `gate.result` | `gate_id`, `kind`, `name`, `command`, `path`, `rule`, `feature`, `result`, `exit_code`, `duration_ms`, `approver`, `where`, `issue`, `repo`, `mode`, `reason` (`investigation` for a scenario run's divergence) |
| `learning.proposed`, `.accepted`, `.rejected` | `text` (title, 120), `target`, `author`, `proposal`, `brain_path`, `commit`, `reason`, `provenance`; an app decision adds `pr_url`, `branch` and `state` |
| `step.start`, `step.end`, `run.end` | `issue`, `repo`, `status`, `stage`, `reason`, `caps` (`budget`, `max_turns`, `model`, `transport`), `pr_url`, `cost_usd`, `mode`, `outcome` (`run.end`: `delivered`, `no_changes`, `blocked` or `failed`, AGH-140) |
| `step.end` from the workflow engine ([ADR 0032](adr/0032-workflow-engine.md)) | `failure_kind` (`transient`, `timeout`, `rate_limited`, `overloaded`, `exec_failed`, `output_contract`, `max_iterations`, `unknown`, `config`, `auth`, `cancelled`, `fatal`), `skip_cause` (`upstream_failed`, `upstream_skipped`, `condition`, `condition_parse_error`, `prior_success`) |
| `run.end` from the workflow engine | `outcome` (the `returns` node's `outcome_field` value, stored as JSON: a boolean or an enum string; issue-to-pr keeps the four above); `reason` holds only engine-made metadata (a kind, an origin node id), never rendered or human text |
| `step.start`, `run.end` from the workflow engine | `revision` (the document's integer), `content_hash` (`sha256:` + 64 hex) |
| `step.start`, `step.end`, `run.end` from the workflow engine | `issue` (the run's `issue` input, when it is a tracker key such as `DEM-7`), so hub web keeps one live run per issue (AGH-232) |
| `session.summary` | `text`, `lines` |
| `session.title` | `text` (the transcript's `ai-title` or `custom-title`, 80 chars), `origin` (`ai` or `custom`; ADR 0035) |
| `expect.poll`, `context.capture` (a scenario run) | `poll` (count) and `held` (boolean); `name` (the captured name, never its value) |
| `action.start`, `action.end` | `action`, `content_hash`, `environment`, `service` (the `<repo>/<service>` names), `effect`, `origin`, `decision`, `approver`, `status`, `failure_kind`; never an arg, an output or a credential |
| `policy.decision` | `action` or `node`, `environment`, `effect`, `origin`, `decision`, `reason_kind` |
| `finding` | `finding_id`, `step` (its title, text and evidence stay in the run's record) |
| `workaround.start`, `workaround.end` | `workaround_id`, `option` (its id), `steps` (count), `status` |
| `debug.pause`, `debug.command`, `debug.breakpoints` | `node`, `block`, `reason` (`breakpoint` or `step`); `command` (`step` or `continue`), `approver`; `count` (no value of the run) |

Note, spec, plan and brain text is read from the hub on request and never stored or logged; a learning's summary
(its note's first paragraph) is computed on read.

## Proposed architecture

v1 runs entirely on the owner's machine: a collector, an event store and a web app, plus the CLI that generates the hubs.

```mermaid
flowchart LR
  exec[Workflow executor<br/>issue → PR, with gates] -->|opens sessions| sess[Claude Code sessions<br/>hooks, transcripts, OTel]
  sess --> col[Collector<br/>normalizes and redacts events]
  gh[GitHub and Linear<br/>issues, PRs, CI] --> col
  col --> store[Event store<br/>SQLite in v1]
  store --> api[API<br/>queries and actions]
  api --> app[Web app<br/>portfolio, sessions, brain]
  app -->|actions: start workflow, approve gate| exec
  cli[Hub CLI<br/>init, sync, doctor] -->|generates and syncs| hubs[Hub git repos<br/>brain, rules, workflows]
```

The sessions and GitHub/Linear feed the collector, and the web app reads everything through the API. The app's actions go back to the workflow executor. The API also reads the hub repos to show brain, rules and workflows.

- **Stack (decided, ADRs 0001–0004, 0008, 0011, 0014, 0015, 0017, 0020, 0024 and 0044):** Python 3.14 in a uv workspace with one package per component (`core`, `storage`, `collector`, `generator`, `tracker_linear`, `hub_git`, `cli`, `api` and `mcp_server`, ADR 0044's third composition root behind `hub mcp`) under a lean hexagonal architecture: entities, use cases and ports in `core`, adapters in the other packages. Persistence is SQLAlchemy Core + Alembic on SQLite, moving to Postgres via config when there are multiple users. The API is FastAPI + Pydantic in `packages/api`, a second composition root that `hub web` serves; the front end is React 18 + TypeScript in `apps/web`, whose production build is committed to `packages/api` so a `uvx` install needs no Node.
- **Hooks as sensors** ([ADR 0021](adr/0021-hook-event-sensor.md)): the generated hub registers a stdlib Python 3.9 sensor, `plugin/hub-workflow/hooks/event_sensor.py`, for eleven Claude Code hooks (SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure, Notification, Stop, SubagentStart, SubagentStop, PreCompact, SessionEnd). Ten run it as a hook of its own; PreToolUse runs it inside `plugin/hub-workflow/hooks/pre_tool_use.py`, the one PreToolUse hook, once the guard's verdict is printed (AGH-621). It wraps the hook input in a versioned envelope (`v: 1`, project, repo, the `hub run` run, step and attempt) and posts it to `POST /api/v1/events/hooks` with a 0.5 s timeout; it prints nothing and exits 0 on any failure, so without `hub web` the session carries on normally. `AGENT_HUB_WEB_URL` may only name a loopback URL. The guard and the Stop gate send their own decisions (a denial, an ask, a blocked Stop) the same way, after deciding, without changing their output or exit codes; on PreToolUse the guard's decision and the event's envelope share one 0.5 s deadline. On Stop, SubagentStop and SessionEnd the server reads the session's transcript from its last offset, only under `~/.claude/projects/` and never through a link. An envelope the server does not take (nothing listens, no answer within the deadline, no time left, or a 5xx answer) is kept in the **hook spool** (AGH-699): the sensor appends the exact POST body as one line to `$XDG_STATE_HOME/agent-hub/hook-spool.jsonl` (only when `XDG_STATE_HOME` is absolute), else `$HOME/.local/state/agent-hub/hook-spool.jsonl` (with no absolute `HOME`, nothing is kept). It lives outside every hub and repo, because its command text is redacted only when it is imported. The folder is made with mode 0700 and the files are 0600 and this user's; no file or the folder is opened through a link. Every writer holds an `flock` on `hook-spool.lock` (the sensor waits at most 0.2 s, else drops the envelope, uncounted). Past 8 MiB the oldest lines are dropped down to 6 MiB, and a first line `{"dropped": n}` counts every line a trim dropped so far. A send of a disabled sensor (a URL that is not loopback) or of an envelope over 1 MiB keeps nothing. `hub web` imports the spool when it starts, before the first request: it takes it as `hub collect --spool` does, logs how many envelopes and bad lines it holds, and sends the envelopes through the hook route's own path (the same redaction and transcript tail) in batches of at most 500, one transaction each, each transcript a batch names read once from the tail's offset to its last complete line within 256 MiB read (the next read of it goes on from there). A batch that fails other than in the store (an envelope whose events conflict with stored ones, or one the hook path fails on) is sent again one envelope at a time, each transcript still read to its end; the import skips and counts a bad line and each such envelope, then removes the taken file. A spool it cannot read, or a store that fails, is logged and left for the next start, and the server starts either way. `hub collect --spool` imports it without `hub web`, all or nothing. The Docker control plane (`make up`, its own `HOME`) does not see the host's spool, so it imports nothing: a local `hub web` or `hub collect --spool` imports it into the local database.
- **Read-only agents** (AGH-141): an agent whose definition's frontmatter says `mutates_checkout: false` is held if it
  changes a checkout. The base plugin's researcher, spec-reviewer and quality-reviewer declare it; any hub or project
  agent may opt in, and an agent without the key is untouched. A second stdlib Python 3.9 hook,
  `plugin/hub-workflow/hooks/readonly_gate.py`, runs on SubagentStart and SubagentStop after the sensor: at the start it
  snapshots every watched checkout (each repo of `hub.json` and the hub, with their task worktrees under
  `.claude/worktrees/`; never the hub's `brain/`, gitignored files or `$TMPDIR`), at the stop it compares. A changed
  path the agent's own Write, Edit, MultiEdit or NotebookEdit named, or any change when nothing else ran meanwhile,
  holds the stop once, naming the paths and the agent's Bash commands and asking it to revert or explain. A change
  something else may have made (another subagent, a main-session tool call, another read-only agent) is reported to the
  main session, never blocked; so is every case the gate cannot attribute. A second stop is never held. Each outcome is
  one line of a local record, `$TMPDIR/hub-readonly-<session>.jsonl` (paths only, no content); nothing is sent to the
  control plane yet (AGH-159). It is detection after the fact, not a sandbox: it fails open (a `not checked` note, never
  a block, when it cannot check), keeps to a 5 s budget at the start and 15 s at the stop, and cannot see another Claude
  session or the user editing the same checkout, or a main-session background command started before the agent
  ([design/hub-generator.md](design/hub-generator.md)).
- **Secrets in a prompt** (AGH-814): a third stdlib Python 3.9 hook, `plugin/hub-workflow/hooks/prompt_secret.py`,
  runs on UserPromptSubmit before the sensor. When a prompt holds a secret-shaped value (the stdlib reader's shapes,
  which the guard also uses: keys, tokens, a private key header, a `*_SECRET=`-style assignment of a literal) or two or
  more `NAME=value` lines, it prints one warning that suggests a git-ignored env file (such as one in `hub.json`'s
  `guard.readable_env_files`), never quotes the secret, and never blocks; it fails open (silent, exit 0). A prompt that
  only names a file (`.env.local`, a key file) gets no warning. Rule 4 of
  the managed `AGENTS.md` also keeps secrets out of replies, commits, PRs, tracker comments and brain notes.
- **Session reminder** (AGH-812): a stdlib Python 3.9 hook, `plugin/hub-workflow/hooks/session_reminder.py`, runs on
  UserPromptSubmit right after `prompt_secret.py`. Each session has a small record,
  `<hub>/.agent-runs/sessions/<session id>.json` (gitignored), with when it started, how many times it was compacted
  and whether it was reminded; the hook creates it on the session's first prompt and `pre_compact.py` adds 1 to the
  count on each compaction. When the session has been compacted twice or more or has been open for 2 days, and was not
  reminded yet, the hook prints one warning to the owner (run `/handoff`, then start a new session for the next work)
  and marks the record, so it never says it again in that session. It never blocks a prompt and fails open: a
  missing, unreadable or malformed record counts as a fresh one, and any error prints nothing.
- **Packaging ([ADR 0022](adr/0022-container-packaging.md)):** besides `uvx`/`uv tool install`, the control plane
  ships as a container image built from the repo (`Dockerfile`, `compose.yaml`): multi-stage (the web app built from
  its lockfile, the workspace installed from `uv.lock`), base images pinned by digest, a non-root user (uid 10001), a
  read-only root file system, every capability dropped, a `/data` volume for the database and registry, and the hubs
  and transcripts mounted read-only at their host paths. It is local-only like `hub web`: published on `127.0.0.1`.
- **Adapters:** Claude Code is the first. Other agents (Codex, Cursor) come in as adapters that emit the same canonical event.

## Non-functional requirements

### Latency budgets

[ADR 0053](adr/0053-interactive-path-latency-budgets.md) names the interactive paths (a `hub` command, a hook per
tool call, a session ready, an API route, a page, a `hub web` restart, the Stop gate) and sets each one's budget as a
ceiling. The live values are in [`scripts/perf/budgets.json`](../scripts/perf/budgets.json): they may be tighter
than the ADR, never looser, and a `check-fast` test enforces it. `make perf` measures them on the reference machine
(Linux, 4 vCPU, Python 3.14, warm uv cache); CI enforces them through AGH-602. Not allowed on an interactive path: a
network call with no cache, a new database connection per query, a full scan of the event log, the doctor rules, or a
full test suite. The Stop gate's 30 s is the time of the command it runs for a changed repo, `check_stop` when the repo
sets one, else `check_fast`: a repo whose `check_fast` runs a whole suite sets a narrower `check_stop`.

## MVP and phases

The MVP goes up to Phase 2: generate a hub that replaces one built by hand, and see the agents' sessions on one screen. Each phase starts only when the previous one's gate passes.

| Phase | Content | Gate to the next |
| --- | --- | --- |
| 0 · Foundation (MVP) | New GitHub repo, approved spec, the foundation (stack and standards in [ADRs 0001–0008](adr/), uv workspace, `make check-fast`/`make check` gates, CI), CLI and collector skeleton | Skeleton done: canonical event, `hub collect`, and `hub init`/`sync`/`doctor` as stubs |
| 1 · Hub generator (MVP) | First, `hub init` generating the platform's own hub; then extract brain, rules, launcher, worktrees, brief and plugin; `hub sync` (with `--adopt`) and `hub doctor` | A hub built by hand recreated, same `make check` and bench |
| 2 · Read-only observability (MVP) | Hooks and transcripts collector, session timeline, portfolio and live sessions | Sessions of both projects live and in history |
| 3 · Knowledge and decisions | Provenance in the brain, inbox triage in the UI (accept and reject moved to Phase 2 by AGH-201; snooze stays here), extracted decisions, learning metrics | One learning traced from the session to the rule |
| 4 · Workflows as data and actions | Generic executor reading the workflow ([ADR 0032](adr/0032-workflow-engine.md)), gates approved from the UI, adapters for other agents | — |

Status (2026-11-16, latest release v0.39.0; per-release changes in [CHANGELOG.md](../CHANGELOG.md)): Phase 0 done.
Phase 1 in progress: `init`, `sync` (`--adopt`), `doctor`, `worktree`, `brief`, `agent`, `next`, `run` and `bench`
shipped in v0.8.0, and `setup`, `start` and `ship` in v0.9.0. Phase 2's first slice is shipped too: the control plane
`hub web` (AGH-200) in v0.9.0 and its clarity pass (AGH-201: session labels, problems, learning accept and reject
through hub PRs, the Brain browser and feature records) in v0.11.0, and ticket planning (AGH-136: tickets read
from Linear, the golden path per feature, evals per delivery) in v0.13.0. Phase 4's session subset is delivered
early in v0.14.0: `hub web` starts and drives Claude Code sessions (AGH-165). The generic executor
([ADR 0032](adr/0032-workflow-engine.md): `hub workflow`, `hub run` on the engine) and gate approvals and run controls
from the UI ship in v0.15.0 (AGH-213). v0.16.1 adds to `hub web` the Sessions grid, the New session dialog, resume in
place, Discuss on every screen, the Studio and `make playground`, and v0.17.0 the Toolkit and Workflows version
history with Compare and Restore (AGH-296, AGH-297), the delivered playground screens (AGH-314) and declared
environments with blocked words in the guard (ADR 0038), and v0.18.0 `hub env` and environments in `hub setup` and
`hub brief`, the hub's hooks on `hub run` and workflow sessions (AGH-278), the guard reading MCP, WebSearch and
Agent inputs (AGH-293), the plan version and acceptance eval on the feature (AGH-323) and the second delivered
playground (AGH-384), and v0.19.0 the two-level feature and ticket flows on screen (AGH-321 slice 1: the eight
feature steps, ticket step bars, the ticket panel), the ticket records and their `hub step` writers (AGH-402,
AGH-403), scenarios with `hub scenario` and `hub action` (AGH-355 to AGH-360), the Studio's server publish
(AGH-298) and new review skills and agents (AGH-411 to AGH-414), and v0.20.0 the ticket flow (AGH-321 slice 2:
`/implement` runs the built-in `implement` workflow, plan change requests decided in `hub web`), `hub search` and
`hub mcp` over the hub's knowledge (ADR 0044), the read-only investigation session (AGH-361) and scenario findings
and routes (AGH-362, AGH-363), and v0.20.1 the third playground delivery (AGH-415) and the release tag created by
the dispatched release workflow (ADR 0047), and v0.21.0 the Scenarios screens (AGH-364), the merged ticket's
outcome and the dependents' preflight (AGH-473) and `repos[].ui_paths` with the `ux` and `overengineering` review
outputs (AGH-474), and v0.22.0 the knowledge view in `hub web`: search, note backlinks and the learning trail
(AGH-393), and v0.23.0 the AI Toolkit flows: every skill runs as a workflow pack, started on a schedule or a
GitHub event by `hub web` (AGH-480, ADR 0048), and the example scenario `hub init` writes (AGH-365), and v0.24.0
the scenario builder and the playground's screens (AGH-521), the flaky workflow pack (AGH-449) and the post-merge
signal in the brief's Outcome (AGH-451), and v0.25.0 scenarios written as blocks, with `hub scenario migrate` and
a run debugger in the CLI and `hub web` (AGH-507, ADR 0049), and v0.26.0 `/implement` running a ticket in its own
session, and v0.27.0 tickets that own several repos (AGH-585, ADR 0051), `hub repo` to change a hub's repos, and the
scenario page that builds and runs on one screen (AGH-596), and v0.32.0 a playground delivery: learnings decided
together in one hub pull request, a feature's UX designs tab with HTML mockups, and the scenario builder that edits
one step at a time (AGH-687), and v0.33.0 agents that search the hub's brain through `hub mcp` before they plan,
with the hub server enabled in a trusted hub (AGH-688, ADR 0057);
other agents' adapters stay in Phase 4. The Phase 1 gate (a hub built by hand recreated) is open;
pilot: AGH-54.

The order follows dogfooding: the first generated hub is the platform's own, and the second replaces one built by hand. Editable workflows come later because they depend on observation already showing where the current flow gets stuck.

## Open decisions

The recommendations are a starting point.

| Decision | Options | Recommendation |
| --- | --- | --- |
| Name and where it lives | **Decided:** `agent-hub`, public repo in the personal account `jroquette` (AGH-51, D-access); each hub repo stays private | — |
| Agent scope | Only Claude Code, or several from the start | Only Claude Code in v1, with the canonical event ready for adapters |
| Where it runs | Local-first or hosted service | Local-first in v1, shared by a team through the hub repo. Hosted only when there is a second organization |
| Stack | **Decided:** see [ADR 0001](adr/0001-uv-workspace-with-namespace-packages.md), [ADR 0002](adr/0002-lean-hexagonal-architecture.md), [ADR 0003](adr/0003-persistence-sqlalchemy-core-and-alembic.md), [ADR 0004](adr/0004-rest-api-standard.md) and [ADR 0008](adr/0008-cli-as-composition-root.md) | — |
| Task tracker | **Decided:** a generic core port (`TrackerClient`) with Linear as the first adapter, selected by `tracker.kind` in `hub.json` ([project-config.md](design/project-config.md)): the Linear GraphQL adapter in `tracker_linear`, keyed by the `LINEAR_API_KEY` environment variable, never by `hub.json` ([ADR 0014](adr/0014-tracker-port-linear-graphql.md)); `tracker.transport: "mcp"` selects the Linear MCP adapter instead, short headless `claude -p` calls to the user's Linear MCP server, each allowed the Linear tools it needs and denied every other Linear tool, with hooks off ([ADR 0015](adr/0015-linear-mcp-tracker-transport.md)); `hub web` reads ticket metadata through a separate read-only port, `TrackerReader`, over GraphQL only ([ADR 0025](adr/0025-reading-the-tracker-from-the-app.md)) | — |

## Defined directions (2026-09-27)

**1. Workflow: declarative YAML executed by a Python engine.**

- The workflow is a declarative document (YAML or JSON) validated by a Pydantic schema. It holds the nodes, the type of each one (`agent`, `shell`, `script`, `loop`, `loop_group`, `approval`, `wait`, `halt`, `include`, and since AGH-350 `action` and `expect`), their joins and conditions, inputs, outputs and what to execute.
- A deterministic Python engine reads the document and drives the steps. Orchestration spends no tokens: the LLM only runs inside `agent` steps and only receives that step's instruction, not the whole workflow.
- Deterministic work (tests, lint, contract sync, opening a PR) becomes a `script` step, with no LLM.
- The UI edits the same document. It is stored on the platform with a version and history, and each execution records the workflow version it used.
- The format and the engine: [ADR 0032](adr/0032-workflow-engine.md) (proposed; it supersedes [ADR 0027](adr/0027-workflow-format-and-minimum-engine.md) and keeps its invariants) and [docs/design/workflow-schema.md](design/workflow-schema.md).
- A run starts by hand, from hub web, or by itself: `hub web` starts the `schedules` and `events` declared in `hub.json` (cron in UTC, GitHub polled through `gh` every 5 minutes), recording `trigger` in the run's start record ([ADR 0048](adr/0048-scheduled-and-event-starts-in-hub-web.md), proposed). Scheduled and event starts never run in the container: `AGENT_HUB_IN_CONTAINER=1` turns the agent sessions off, so `hub web` builds no scheduler there.

**2. Brain: stays in the hub repo, which is private and ours only.**

- The hub remains versioned files in git plus the pinned CLI, as in Layer 1. The hub repo is private and only the owners have access.
- The generic templates (base workflow plugin, base rules, base hooks, brain skeleton) are the product: they live in agent-hub, which is public, and ship with the CLI. Only project-owned material (brain content, project rules, project workflows, project plugin) lives only in the hub. The code repos get the minimum: an `AGENTS.md` with basic commands and conventions.
- Our agent receives the brain because it is launched from the hub (launcher with the repos attached, as today). Another agent that opens only the code repos does not receive that knowledge.
- `hub doctor` checks that nothing from the brain was copied into the code repos. The one exception is an ADR draft:
  it is written to become an ADR, so its lines may reach a repo's `docs/adr/` folder; in any other repo file they are
  still a leak.
- Cloud sessions need access to the hub repo through the GitHub App, granted only on our account.
- A hosted brain service waits until the platform becomes a product with customers.

**3. Transcripts: temporary raw material, not working memory.**

The hub keeps working with derived data that is small and structured. The raw transcript only serves for auditing and for generating those derivatives.

| Layer | What it keeps | Proposed retention |
| --- | --- | --- |
| Structured events | Tool calls, files touched, steps, gates, cost, outcome | Long (as long as the project exists) |
| Session derivatives | Summary, decisions with rationale, proposed learnings | Long; accepted ones become brain |
| Raw transcript | Full conversation, with secrets redacted before writing | Short, compressed in cold storage; period to be defined |

Continuity between sessions comes from the brain and the summaries, not from rereading transcripts. A job after each session extracts the derivatives. After the period, the raw transcript is deleted.

**Impacts on the rest of the spec**

- No architecture change: v1 remains local-first, with the hub in git. The difference is that the hub repo is private and is the only place where the brain exists.

**4. `hub web` drives the user's installed Claude Code (2026-10-14, AGH-165, [ADR 0031](adr/0031-driving-claude-code-sessions-from-the-app.md)).**

- The app may start, talk to and stop sessions of the user's own `claude`, through the Claude Agent SDK pointed at
  that binary, as `hub run` runs it from the CLI. The non-goal stands: no agent loop, no model call, no token of the
  platform's own; credentials stay the user's `claude` login or `ANTHROPIC_API_KEY`, never read or forwarded.
- Those sessions' conversations are the one exception to metadata-only storage: local, redacted, 30 days after the
  session ends, deletable; the hook-fed events stay metadata-only.
- Remote use goes through the user's own tunnel to the loopback port (SSH, `tailscale serve`) with the token, or
  Claude's Remote Control; never a public bind, relay or hosted mode.

**5. Team memory: Git is the source, each developer keeps a derived index, agents search it through `hub mcp` (2026-10-21, AGH-388, [ADR 0044](adr/0044-team-memory-git-source-local-index-and-hub-mcp.md), accepted).**

- Knowledge is placed by kind: procedural rules become checks (`hub doctor`, hooks), skill lines or a repo's
  `AGENTS.md` and leave the brain; authoritative knowledge (decisions, domain, playbooks, learnings) stays in `brain/`,
  small and reviewed in pull requests; history (`features/`, journal) stays in Git but off the agent's read path,
  reached through search; personal notes stay in `brain/auto/workspace/`; transcripts stay on each machine.
- The team shares by `git pull`; there is no central store. Each developer's index (SQLite FTS5, in the database
  `hub web` uses) is derived from the checkout, synced on each search and disposable (`hub brain reindex`).
- Agents reach it through `hub mcp`, a stdio MCP server that `hub sync` declares in the hub's `.mcp.json`: `search`
  (always with path and snippet), `read` (brain and docs only, the text as indexed: redacted with `r1`,
  [ADR 0058](adr/0058-knowledge-index-keeps-redacted-text.md)) and `propose` (a hub pull request through `hub_git`
  on `<prefix>learning-propose-<slug>`, never the default branch). The app repos get no MCP configuration, so direction 2 holds.
- `hub mcp` sends server instructions on connect: search the brain for the task's topic in 2 to 4 key words before planning,
  `read` what matters, weigh `kind` and `status`, file learnings with `propose`, and fall back to `./hub search`
  without the tools. The hub's `AGENTS.md` and `/kickoff`, `/implement` and `/feature` say the same. The managed
  settings enable the `hub` server (`enabledMcpjsonServers`), which takes effect once the folder is trusted
  ([ADR 0057](adr/0057-managed-settings-enable-hub-mcp.md)).
- Out of scope: hosting, Postgres, accounts, sharing transcripts, embeddings. A move to hosted later replaces only where
  the index is stored.

**6. Scenarios: the project's own actions on the workflow engine, under an access policy core enforces (2026-10-19, AGH-350, [ADR 0041](adr/0041-scenarios-actions-and-enforced-access.md), proposed).**

- A scenario is a workflow document (`kind: scenario`) of `action` and `expect` steps; an action is a project script
  with a declared effect. agent-hub ships no built-in action and no infra client; the engine stays the one of
  direction 1 ([Scenarios and actions](#scenarios-and-actions-agh-350), [design/scenarios.md](design/scenarios.md)).
- `access` is enforced for actions (and for the deterministic nodes of a workflow that declares an environment):
  core decides allow, ask or deny before each one runs; a production write or destroy never runs, and no key or flag
  turns an ask into an allow. Agent nodes keep a best-effort guard check.
- Credentials come from a git-ignored env file per environment that only the action's process gets; agent sessions
  never see the declared names, and the guard denies them the file.
- When a scenario run diverges, an agent may investigate read-only and propose; a person picks every write. Local only
  in v1.
- Scenarios are authored as ordered stages of blocks (`version: 2`), translated to the graph at load; a scenario run
  can be debugged (breakpoints, Step, Continue, inspect) off production only (2026-10-23, AGH-507,
  [ADR 0049](adr/0049-scenario-blocks-and-run-control.md), accepted).

**7. Sessions drive their own PRs and claim their tickets (2026-11-11, AGH-805, [ADR 0063](adr/0063-session-follows-its-own-pr.md), [ADR 0064](adr/0064-session-claims-its-ticket.md), proposed).**

- The session that opens a pull request follows it until it merges: every skill that opens one then runs
  `/deliver`'s follow-up loop on it in the same session, without being asked. A cloud session is woken by the pull
  request's activity events; a local session runs the read-only `./hub pr-watch` in the background and arms it
  again after each exit. On every wake the session first re-reads the pull request through GitHub's REST API, then
  acts: it fixes red CI in the pull request's code, merges the default branch in on a conflict, answers review
  threads, and tells the owner once that the pull request is ready. The loop stops after 3 fix rounds or 24 hours.
  A session never merges, approves or tags.
- A session claims its ticket before any edit. The shared record is a tracker comment that starts with `In progress
  in session`, `Took over from session` or `Released by session`; on a developer's machine `hub claim` also keeps a
  claim file under `.agent-runs/claims/` with the Claude Code process id. A second session on a ticket with a live
  claim stops before any edit and names the first. A claim is stale when its session ended, not when it was only
  quiet: a cloud session that is archived, completed or failed, or idle for more than 24 hours while not waiting on
  the owner; a local one whose recorded process no longer runs. A claim that cannot be checked counts as live. A
  stale claim is taken over, and the takeover and the release are written on the ticket
  ([ADR 0064](adr/0064-session-claims-its-ticket.md)).
- A session closes when its ticket is Done (AGH-812). Once this session's own ticket is Done, `/deliver` runs
  `/handoff` (not when that `/deliver` runs inside `/handoff` on its own hub pull request); after its three steps,
  `/handoff` runs `./hub next`, names the next ready ticket (or says there is none), tells the owner to open a new
  session for it, and does not start it. When a session that already claimed a ticket is asked to start another,
  `/deliver`'s Claim block suggests once that a new session takes it (`/handoff` here first); if the owner insists,
  the session claims it and never suggests it again. A hook, not the agent, keeps time and counts compactions: it
  reminds the owner once per session to run `/handoff` and start a new session after 2 compactions or 2 days open,
  and never blocks a prompt (see **Session reminder**).
- A daily digest lists what waits on the owner (AGH-811). When a session stops for an owner answer on a ticket it
  holds, `/deliver`'s Claim block runs `./hub claim wait <ticket> --session <id> --question '<one line>'` (question and title in single quotes, with no backtick or `$`, since the command runs
  outside the sandbox), which writes
  the question, the time it was asked and the session title into this session's claim file and changes nothing when
  another session holds the claim; the session also posts `Waiting on the owner in session <id>: <question>` on the
  ticket, which is the only record for a cloud session. The next `./hub claim take` by the same session clears the
  question. Older claim files without these fields still read. The CLI cannot read the tracker's comments or reach
  GitHub, so the session reads them with its own tools and writes one bounded JSON file, which lists only the
  team's In Progress and In Review tickets (`hub digest` lists every ticket of the file it is given);
  `hub digest --input PATH` reads it with the hub's local claim files, makes no network call, writes the result to
  `.hub-cache/digest.json` and prints the digest. The digest has three sections, in this order: sessions waiting on
  the owner (oldest question first, with the session title, the ticket, the question and a link to the session;
  a local claim is listed only when its ticket is in the file, so a claim never released on a ticket that is now
  Done drops out),
  tickets In Progress or In Review that no live session holds, that are not waiting on the owner, and that no pull
  request naming them moved in the last 24 hours (the sandbox hides the process table, so a local claim counts as
  live only while its last activity is under 24 hours old, pid or not), and pull requests ready to merge (not a
  draft, mergeable, every check passed and no open review thread). When nothing
  waits, it is one line: `Owner digest <date>: nothing waits on you.` `hub brief` shows the same sections, a few items
  each, under `## Waiting on you`, from that file; without a readable file the brief is unchanged. The brief shows
  the last digest built, at any age, under its own `Owner digest <date>` line. Once a day, `/kickoff` builds a new
  digest when that date is not today (UTC), or when the brief has none, and posts it as one comment on the team's standing
  tracker issue titled `Owner digest`, unless that issue's newest comment is already today's; with no such issue it
  asks the owner once to create it and posts nothing. No `hub.json` key and no schedule yet.

**Open questions**

- [ ] What is the retention period for the raw transcript? (For sessions `hub web` drives: 30 days after they end,
  direction 4; for transcripts in general it is still open.)
- [ ] When the platform becomes a product, does the agent run on our infrastructure (protected brain) or in the customer's environment (mitigations only)?
- [ ] Should cloud sessions (claude.ai/code) emit events to the collector, and how?
