# Changelog

All notable changes to agent-hub are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) through annotated `vX.Y.Z` tags
([ADR 0013](docs/adr/0013-release-by-git-tags.md)). While the version is 0.x, a minor release may break a hub: the
**Changed** entries say what to do when you bump `platform.version`.

A PR that users will notice adds a line under `[Unreleased]`; the release PR turns that section into the new version.
Entries before 0.11.0 were written afterwards from the merged PR titles.

## [Unreleased]

## [0.40.0] - 2026-12-14

### Changed

- Sessions survive a `hub web` restart (AGH-907, ADR 0071): a local session that was busy or waiting for you when
  `hub web` stopped or crashed reopens on its own at the next start, with a message from `hub web` that says what was
  lost; an idle one stays ended, as before. Without `--token-file`, `hub web` now says at start that open tabs need
  the new address.
- The workflow skills ask the owner's decisions through `AskUserQuestion` (a card in `hub web`, a picker in a
  terminal) instead of chat text (AGH-908), so a session that waits on the owner shows a card and stays open. A hub
  gets them when it bumps `platform.version` and runs `hub sync`.
- When `hub web` is at its session limit and no session can be ended to make room, the refusal lists the open
  sessions (AGH-906). The new-session dialog says "4 sessions open, all busy or waiting for you" and links each
  session with its title and status, so you can pick one to close. A session that waits for your answer is never
  ended to make room, nor closed for being idle. The API's 429 `limit` problem has a new `sessions` member.
- In `hub web` sessions, reads of the hub, its repos and the temp folder run without a card, and the hub's own
  `permissions.allow` rules apply, as in a trusted terminal (AGH-905). The "Session started" line lists what was
  passed. In `acceptEdits`, these folders also take edits with no card, as the session's own folder does: such a
  session can edit the hub, each repo's main checkout and the temp folder. The guard's paths
  (`guard.ask_before_edit`, a test's assertions) still ask. Restricting writes in the main checkout is AGH-909. In
  `auto`, a guard ask now shows you a card with the guard's reason and the call (the file's content, the
  diff or the command), with Allow once and Deny, instead of being denied. Terminal sessions in `auto` still deny it.
  A hub gets the new guard when it bumps `platform.version` and runs `hub sync`. Permission requests carry a new
  `reason`, and the `init` record a new `workspace` member.

### Fixed

- In `hub web`, a permission request from a background agent no longer disappears when the main turn ends
  (AGH-906). The session keeps waiting for your answer, and the answer reaches the agent. Each request now ends
  with exactly one outcome: your answer, the deadline, an interrupt (also between turns), the session's end, or
  Claude Code cancelling it. Its card then shows that outcome, with no active buttons, also after a reload.

## [0.39.0] - 2026-11-16

### Changed

- `./hub web` can drive sessions with no extra step (AGH-863): the shim installs the pinned release with the
  `sessions` extra (Claude Agent SDK, about 240 MiB, downloaded once into uv's cache) when `web` is the command, so
  New session, messages and resume work out of the box with `claude` on `PATH`. Every other `./hub` command keeps the
  plain package. When you bump `platform.version`, run `hub sync` to get the new shim.

## [0.38.0] - 2026-11-16

### Changed

- The repository starts a new history: one commit with the code of 0.37.0. The tags v0.1.0 to v0.37.0 and their
  releases no longer exist, so a hub pinned to one of them stops working. Set `platform.version` to `0.38.0` and run
  `hub sync`.

## [0.37.0] - 2026-11-16

### Added

- `hub pr-watch <github> <number> --since <UTC time>` reads one pull request until it changes, and never writes to
  GitHub (AGH-824, ADR 0063). `<github>` is the repository, as `owner/name`. One read is three REST GET calls: the
  pull request, the check runs of its head commit and its reviews. It reads every 5 minutes; `--every` sets another
  interval, from 60 to 1800 seconds. It ends at once when the pull request is already merged or closed, and else at
  the first change. It also ends after `--for` minutes (100 by default, 110 at most), and 24 hours after `--since`.
  It prints one JSON line with `event`, `pr` and `elapsed_minutes`. The exit code is 0, 3 after three failed reads in
  a row, or 2 for a bad argument. A `--since` more than 5 minutes after the current time is a bad argument. It counts
  at most 100 check runs and 100 reviews (the first page of each): a change past them is not seen.
- `hub claim take <ticket> --session <id>` and `hub claim release <ticket> --session <id>` record which session works
  on a ticket (AGH-810, ADR 0064). `take` writes `.agent-runs/claims/<ticket>.json` in the hub: the ticket, the
  session, its Claude Code process id and start time, the hub folder, when it was claimed and its last activity. It
  prints one JSON line with `verdict` and `ticket`. The verdict of `take` is `claimed`, `refreshed` (this session
  already held it), `live` (another session holds it and still works; nothing is written) or `took_over` (the other
  session has ended; the line names it and says why). The verdict of `release` is `released`, or `not_held` when
  another session holds the claim. A claim with a process id is stale only when that process is gone or has another
  start time, never on time alone. A claim with no process id is stale after 24 hours with no activity. The exit code
  is 0 for every verdict, 1 when another `hub claim` holds the lock or a write fails, and 2 for a bad argument or a
  claim it cannot read.
- A session that starts work on a ticket claims it before any edit (AGH-810, ADR 0064). `/implement`, `/change`,
  `/refactor`, `/upgrade`, `/feature` on a tracker issue and `/deliver` run `./hub claim take <ticket> --session <id>`
  and post an `In progress in session <id>: <link>` comment on the ticket. When another session holds the claim and
  still works, the skill stops until the owner says to go on. When that session has ended, the skill takes the claim
  over and posts `Took over from session <old id>: <why it is stale>.` `/deliver` step 7 and `/handoff` release the
  claim with `./hub claim release` and post `Released by session <id>.` The session brief now ends with a
  `Session id: <id>` line.
- A session closes once its ticket is Done (AGH-812). It runs `/handoff`, which names the next ready ticket from
  `./hub next` and tells the owner to open a new session for it; the session does not start it. When the owner asks
  a session that already claimed a ticket to start a second one, the skill suggests a new session once; if the owner
  insists, it claims the ticket and goes on. A new UserPromptSubmit hook, `session_reminder.py`, reminds the owner
  once per session to run `/handoff` and start a new session, after 2 compactions or 2 days open. The PreCompact
  hook counts the compactions in `.agent-runs/sessions/<session id>.json` in the hub. Neither hook ever blocks a
  prompt. The hook arrives when you bump `platform.version` and run `hub sync`.
- A daily digest lists what waits on the owner (AGH-811). `hub claim wait <ticket> --session <id> --question <text>`
  records the question a session stopped on in its claim, and prints `waiting`, or `not_held` when another session
  holds the claim. `/deliver` runs it when it stops for an owner answer, and posts the question on the ticket. The
  next `hub claim take` by the same session clears it. `hub digest --input <file>` reads a JSON file the session
  writes from the tracker and GitHub, and the hub's claims, with no network call. It prints the digest and writes it
  to `.hub-cache/digest.json`. The digest lists sessions waiting on the owner, tickets In Progress or In Review that
  no session is on and no pull request moved in the last 24 hours, and pull requests ready to merge. A local claim
  counts as a session on its ticket only while its last activity is under 24 hours old. When nothing
  waits, it is one line. The exit code is 0, 1 when the cache cannot be written, or 2 for a bad argument or input.
  `hub brief` shows the digest under `## Waiting on you`. Once a day, `/kickoff` builds it and posts it on the
  team's tracker issue titled `Owner digest`.
- `make retro` (`scripts/retro_metrics.py`) now counts the agent PRs left red or in conflict for more than 1 hour
  (`pr_follow_up`) and the inbox notes older than 2 days (`memory.inbox_older_than_2d`) (AGH-833). The `retro`
  workflow's metrics show both.

### Changed

- `./hub pr-watch` runs outside the sandbox and with no permission prompt (AGH-824, ADR 0063). `hub sync` adds two
  sandbox exclusions (`./hub pr-watch *`, `hub pr-watch *`) and one allow rule (`Bash(./hub pr-watch *)`) to
  `.claude/settings.json`. The bare `hub pr-watch` spelling still asks. `CLAUDE.md` names the command in its sandbox
  notes. When you bump `platform.version`, run `hub sync`. Until then `hub doctor` reports a `sandbox.workflow` error
  that names the two exclusions.
- `hub claim` runs outside the sandbox, since it reads the host's process table (AGH-810, ADR 0064). `hub sync` adds
  two sandbox exclusions (`./hub claim *`, `hub claim *`) to `.claude/settings.json`, and no allow rule, so both
  spellings ask. The guard holds `./hub claim` to the hub folder, as it does `./hub pr-watch` and `./hub worktree`.
  When you bump `platform.version`, run `hub sync`. Until then `hub doctor` reports a `sandbox.workflow` error that
  names the two exclusions.
- `/deliver` follows its open PR on its own until the owner merges it (AGH-825, ADR 0063). It follows the PR with a
  subscription in the cloud and a re-armed `./hub pr-watch` locally, for at most 3 fix rounds and 24 hours. It tells
  the owner once that the PR is ready to merge. When a job fails for a reason that is not the PR's, it re-runs that
  job once.
- `/implement`, `/change`, `/refactor`, `/feature`, `/upgrade` and `/handoff` follow the PR they open to the merge
  in the same session with `/deliver`'s follow-up loop, without waiting to be asked (AGH-826, ADR 0063).

### Security

- The guard denies `./hub pr-watch` and `./hub worktree` unless the call is the bare command, runs from the hub folder
  and holds no `cd`, `pushd` or `popd` (AGH-824). A `NAME=value` word or a wrapper such as `timeout` before `./hub` is
  refused in every folder. Both commands run outside the sandbox, and `./hub` is the file of the folder a call runs
  in. So a `hub` file written into a repo could have run outside the sandbox, with no prompt for `./hub pr-watch`. A
  refused call is told to set the cwd to the hub folder in a call of its own, then to run the bare command. On a Bash
  call the guard asks this rule before the blocked-word rule (ADR 0067), so a call that both refuse shows this rule's
  reason. Still open at the hub root: a write that the guard's patterns miss can rewrite `hub`, `hub.json` or
  `hub.lock`, and `make worktree` reads the `Makefile` of the call's folder (AGH-841). The rule arrives when you bump
  `platform.version` and run `hub sync`.

## [0.36.0] - 2026-11-14

### Added

- A hub warns when a prompt looks like it holds a secret (a key, a token, a private key, a line such as
  `AUTH_SECRET=...` or a block of env lines), and suggests a git-ignored env file instead, such as one in
  `guard.readable_env_files`; it never blocks the prompt, and a prompt that only names a file gets no warning
  (AGH-814). After `./hub sync`, `AGENTS.md` also keeps secrets out of replies, commits, PRs, tracker
  comments and brain notes.
- The built-in `release` pack has a second workflow, `release-pin` (AGH-821). Its four inputs are `issue`, `repo`,
  `version` and `sha`, the version PR's merge commit. It checks that the `vX.Y.Z` tag on origin is annotated and on
  that commit, then opens the hub PR that raises `platform.version` and runs `./hub sync`. It has no approval: your
  decision is the merge of that PR. If the tag is missing, not annotated or on another commit, the run ends
  `untagged` and opens no PR. Start it with `./hub workflow run release-pin --input issue=<issue> --input repo=<dir>
  --input version=X.Y.Z --input sha=<merge commit> --live`.
- `hub doctor` has a new rule, `permissions.writing`. It warns when a `permissions.allow` rule of the hub's
  `.claude/settings.json` lets a known writing command run with no permission prompt. Two examples are
  `Bash(python3 scripts/*)` and `Bash(gh api *)`, added in `.claude/settings.project.json`. The warning names the
  allow rule and one command that it lets through. A warning does not change the exit code. The allow rules that
  agent-hub manages give no warning after `hub sync`. To fix a warning, narrow or remove the allow rule, then run
  `hub sync`. To keep an allow rule on purpose, turn the doctor rule off in `hub.json`: `doctor.rules` →
  `"permissions.writing": {"enabled": false}`. The doctor rule reads `Bash` allow rules only, against a fixed list
  of commands, so no warning is not proof that an allow rule only reads (AGH-809, AGH-823).
- `hub web` says up front when this browser cannot make your changes (AGH-842, ADR 0065). Without the launch cookie,
  a banner under the top bar says the page is read-only and how to unlock it (open the link `hub web` printed once in
  this browser), and every button that would need the cookie (sign-offs, owner changes, runs, gates, checks,
  scenarios, skills, restores, sessions) is disabled with the reason, instead of failing with a 401 after you typed a
  note. The OpenAPI document marks those operations with `x-agent-hub-launch-cookie`, and the shell read answers
  `launch_cookie`. `hub web --token-file <file>` reads the launch token from a private file (mode 0600), so servers
  given the same file share one browser cookie; the playground uses it for its conductor and live API.
- You can mark a feature shipped, close it without shipping, pause it or reopen it, from a Status menu on its page or
  for several features at once from the Features list (AGH-842, ADR 0066). The decision is written to the feature's
  `status.md` in the hub, uncommitted, for your next hub PR, as a sign-off is.
- The review drawer can fill the window (`f`), wrap long lines (`w`) and hide the file list; its view switch stays
  on one line (AGH-842).

### Changed

- The Features list groups features by what you can do with them: Needs you, Active, Ready to close, Quiet (no
  activity for 14 days), Paused, and Shipped and closed (AGH-842). Rows show the project and the last activity, a
  Project filter joins the toolbar, and you can select rows (checkbox or `x`) to mark several at once. Owner checks on
  finished code are now under Ready to close and no longer count in the Features badge.
- A hub's commit hooks now check only what the commit stages, and run inside the Claude Code sandbox (AGH-835,
  ADR 0061). `hub sync` replaces `.pre-commit-config.yaml` with `.githooks/pre-commit` and `.githooks/commit-msg`, and
  points the hub's `core.hooksPath` at them. The pre-commit hook runs the new `hub doctor --staged`: it reads git's
  index, not the working tree, checks each staged file (trailing whitespace, end of file, JSON, YAML), each feature
  folder with a staged file (`features.tracker`) and `hub.json` when it is staged. An edit the commit does not stage
  never blocks it, and nothing is downloaded at commit time. CI still runs the whole `hub doctor` through
  `make check`. When you bump `platform.version`: run `hub sync`, then check its `git hooks:` line. If it warns that
  `core.hooksPath` holds another value, run `git config core.hooksPath .githooks` yourself. You no longer need
  pre-commit for the hub; `pre-commit uninstall` removes its old hooks.
- `hub web` opens the chat when you start a new feature, as every other start does, instead of the Discuss panel and
  a "Sent to Claude" card (AGH-804).
- `hub web` reads a proposed learning whose note left `brain/_inbox/` (merged into another note or deleted by hand)
  as resolved elsewhere (AGH-804). The Learnings queue lists it under "Resolved elsewhere", not in All, Ready or
  Blocked, and accept, reject and batches refuse it with 409. Nothing is recorded as accepted or rejected. The API
  adds the `resolved_elsewhere` learning state.
- Proposals of the same inbox note now count once in the Learnings quick views, the Learnings tab and the sidebar
  badge (AGH-804).
- When the owner drops the direction a session was following, the session asks why once, files the answer with
  `/learn` and hands off, leaving the ticket with its status and a comment on what was done and dropped (AGH-815).
  The hub's `AGENTS.md` says so in one line, and its Workflow item 5 lost the sentence that repeated the Gotchas line
  on redirecting output.
- `/fix` is now `/change`, the short path for any small change in one repo: a bug, a tweak, docs, config or a small
  refactor. Its limits, steps and gates are the same. `/fix` stays for this release as an alias that runs `/change`
  and goes away in the next one. After `hub sync`, use `/change <issue>`. A project skill named `change` loses its
  `.claude/skills/change` link to the base one: rename it before you sync. `hub web` shows sessions started with
  `/fix` or `/change` as the kind Change, and Start ticket opens with `/change` (AGH-479).
- `/change`, `/refactor` and `/upgrade` show an in-scope and an out-of-scope list with their first plan, post them on
  the tracker issue, and before the PR remove or ask about each changed file outside the in-scope list (AGH-813).
- Read-only commands now run with no permission prompt in every hub. `hub sync` adds them to `permissions.allow` in
  `.claude/settings.json`: `gh pr view`, `gh pr checks`, `gh pr diff`, `gh run view`, `gh run list` and
  `gh api -X GET`, plus the read tools of the Linear and GitHub MCP servers, one rule per tool by its name. The four
  `git` reads (`status`, `diff`, `log`, `show`) stay. New denies refuse `git diff`, `git log` and `git show` with
  `--output`, and `gh api -X GET` with a second `-X` or `--method`. Every other `gh api` call keeps asking. A rule
  matches the text of a command, so no rule catches three forms. They are a redirect after an allowed read
  (`git status > f`), and a method flag bundled with another short flag (`-iX POST`) or in quotes (`'-X' POST`).
  The guard and the sandbox stay the first barriers, but `gh` runs outside the sandbox. When you bump
  `platform.version`, run `hub sync`. A GitHub MCP server with another name than `github` keeps asking until you add
  its read tools to `.claude/settings.project.json` (AGH-809, AGH-819).
- The built-in `release` workflow now ends when the version PR is open (AGH-829). Its one gate, `go`, asks you to
  confirm the version and the commit. The version PR merges with any merge method, and the tag goes on its merge
  commit. The `tagged` question, the `pin_go` gate and the pin steps are gone: `release-pin` opens the hub pin PR.
  Its outcomes are `nothing`, `blocked`, `declined` and `opened`. A hub with its own copy under `workflows/release/`
  keeps running the old workflow, and `hub doctor` warns `workflows.shadow`. Delete that folder to run the built-in.
- `/release` asks you three things (AGH-830): confirm the version and the commit, merge the version PR, and merge the
  pin PR. It asks a fourth only when the default branch moved. The session follows both PRs with `/deliver`'s
  follow-up loop and claims the release issue. It dispatches the tag on the version PR's merge commit, checks it,
  runs `release-pin` for the pin PR, closes the release issue after that PR merges and tells you to run `./hub sync`.
  `./hub workflow respond <run> --choice tagged` and the `pin_go` gate are gone.

### Fixed

- A feature's Criteria tab says why a criterion is not passing (AGH-804). A command whose tests passed but which
  exited non-zero reads "Command failed", and the evaluator's note shows openly with what you can do next.
- `hub web` shows a feature's tickets from Linear for a hub with `tracker.transport: "mcp"` when Linear is connected
  in Settings, instead of "Linear is not connected for hub web" (AGH-816, ADR 0060). It reads through GraphQL
  whenever a key is there; the transport still says only how the hub's agents reach Linear. The not-connected notice
  now points to Settings.
- A Claude Code cloud session adds an attribution footer to the body of each pull request it opens (AGH-834). That
  footer made the hub CI's authorship step fail the PR. The skills that open a PR now set its body again with the
  same text through the session's GitHub tools, right after they open it. That edit removes the footer. They then
  read the PR back; if the footer stays, the skill tells you once and names the PR. `hub step pr`, `hub ship` and
  `hub run` set the body again through `gh`. In today's cloud sessions an edit through `gh` gets a footer again, so
  they print one warning that names the PR. After that warning, `/learn promote`, `/release` and `/upgrade` set the
  body again through the session's GitHub tools. Outside a cloud session nothing changes. The skill texts arrive
  with `hub sync` after you bump `platform.version`.

## [0.35.1] - 2026-11-10

### Fixed

- `hub web` names a session started on a ticket by that ticket's title, not by Claude Code's chat title (AGH-800). It
  now finds the ticket in each feature's ticket plan too, not only in the feature's `issues`.
- Hub CI no longer fails every pull request of a hub whose repos are private when it has no token for them
  (AGH-801). The `Repos beside the hub` step skips a repo it cannot clone with one notice, and `hub doctor` reports it
  as not checked out. Do nothing to keep those repos' rules local-only. To run them in CI, give it a read token: in an
  organisation, preferably a GitHub App installed on the hub's repos (set the Actions variable
  `HUB_REPOS_APP_CLIENT_ID` and the secret `HUB_REPOS_APP_KEY`; CI mints a read-only token per job), else the secret
  `HUB_REPOS_READ_TOKEN` (a fine-grained token with read-only Contents on those repos). With a token, a repo it
  cannot clone still fails the step. Arrives after you bump `platform.version` and run `hub sync`.

### Security

- Hub CI clones the hub's repos with their own token, not `AGENT_HUB_READ_TOKEN` (AGH-801). That token lives only in
  the clone step's environment, never in `$GITHUB_ENV`, so the pinned release and the hooks `make check` runs can no
  longer read a token that reaches the hub's private repos. `AGENT_HUB_READ_TOKEN` is for the platform repository
  only: if you gave it access to your repos for 0.34.0, move that access to the GitHub App or `HUB_REPOS_READ_TOKEN`
  and narrow `AGENT_HUB_READ_TOKEN` back to the platform.

## [0.35.0] - 2026-11-10

### Changed

- A permission request in a session driven by `hub web` (a tool, a question, a plan approval) now waits a day for an
  answer before it is denied, not 10 minutes (AGH-796, ADR 0059). To keep the old wait, start `hub web` with
  `--permission-timeout-seconds 600`.
- Every `hub web` app offers Claude Code's `auto` mode in the composer, the New session dialog and the New feature
  screen, not only the dev app of `make playground` (AGH-796, ADR 0059). A new session still starts in "Ask before
  edits"; only the playground preselects Auto. `bypassPermissions` and `dontAsk` are still never offered.

## [0.34.0] - 2026-11-10

### Added

- `hub doctor` warns `workflows.shadow` for each hub workflow that overrides the built-in of its name (AGH-699). A
  copy identical to the built-in gets "delete it", one that differs gets "compare it". `hub init` copies every
  built-in pack, so a fresh hub lists one warning per copied workflow: delete each `workflows/<pack>/` you do not
  change, and the hub runs the built-in, which each release updates (`hub sync` does not bring it back).
- `hub doctor` warns `instructions.read_cap` when an instruction file sends agents to a doc over the Read tool's cap
  of about 25,000 tokens (pinned at 65,536 bytes), with the doc and its size (AGH-699).
- The backlog-care pass lists `merged` issues: open issues whose id is in a commit on a repo's default branch, as
  last fetched, with that commit as evidence (AGH-699). Your hub's `workflows/backlog-care` copy runs instead of the
  built-in until you delete it.
- `hub skill-usage` and the `hub web` Toolkit count the calls of the hub's knowledge tools (`mcp__hub__search`,
  `read` and `propose`), by main session and by subagent, names and counts only (AGH-699).
- Hook events outlive a stopped control plane (AGH-699): the event sensor keeps each event `hub web` does not take in
  `~/.local/state/agent-hub/hook-spool.jsonl` (or under `$XDG_STATE_HOME`; mode 0600, at most 8 MiB, the oldest
  dropped and counted), outside every hub and repo. `hub web` imports it when it starts, and `hub collect --spool`
  imports it without `hub web`, all or nothing, with the transcripts its Stop hooks name. Arrives after you bump
  `platform.version` and run `hub sync`.
- Hub CI fails a pull request whose title, body or commits carry AI attribution or a commit author other than
  `project.author_email`; the platform's CI runs the same check (AGH-699). Arrives after you bump `platform.version`
  and run `hub sync`.
- A commit-msg hook, `plugin/hub-workflow/hooks/commit_msg.py`, refuses the same attribution and a foreign author
  (AGH-699). Arrives after you bump `platform.version` and run `hub sync`. Nothing runs it for you yet: run
  `pre-commit install` in the hub once (the managed `.pre-commit-config.yaml` installs the commit-msg stage too).
- `/handoff` moves merged issues with green checks to Done, `/deliver` names the issues it leaves open and journals
  the merged pull request, and the release bump keeps `brain/now.md` current (AGH-699).

### Changed

- PR bodies no longer hold "Checks" or "Before merge" sections. The `plain-language` skill's PR bodies rules keep
  the ticket link, what the PR depends on, what changed for the user and links to its records; `/implement` and `/fix`
  put the checks they ran, the owner steps and the follow-ups in a comment on the tracker issue. `hub run` and
  `hub step pr` drop the body's `## Verification` section; `hub run` names the gate in its tracker comment instead.
  Run `hub sync` after bumping `platform.version` to get the new skill texts (AGH-778).
- Hub CI clones the hub's repos beside it, so `hub doctor`'s rules that read a repo run in CI too (AGH-699). A hub
  with private repos must give the `AGENT_HUB_READ_TOKEN` secret read access to each repo in `hub.json`, or hub CI
  fails. Arrives after you bump `platform.version` and run `hub sync`.
- The knowledge index keeps a file a secret rule matches, redacted, instead of skipping it (AGH-696). `hub search`,
  `hub mcp` and the `hub web` Brain search index its text with each match replaced by its `[redacted: <kind>]`
  marker, as event ingestion does, and `hub mcp`'s `read` returns that redacted text. Docs with placeholders such as
  `?token=<token>` or `scheme://user:pass@`, `docs/SPEC.md` among them, are now found and read; no secret is stored.
  `propose` still refuses a text with a secret. The index version moves to 3, so the first search after you bump
  `platform.version` rebuilds the index.
- `hub web`: writes to the config, environments, repos, platform sync, doctor fix, learning decisions, the Linear
  key and a feature's nickname now need the launch cookie and a JSON body (`Content-Type: application/json`), like
  the other strict writes; a request without the cookie gets 401, and a test pins the protection of every write route
  (AGH-699). A script that calls these routes must send the cookie.
- `hub search`, the `hub mcp` `search` tool and the `hub web` Brain search rank curated knowledge (ADRs, decisions,
  learnings, playbooks, domain and system notes) first, then notes whose `status` is approved or active, with draft
  or proposed notes last, then the text match; the output does not change (AGH-699).
- `hub mcp`'s `propose`, `hub ship` and `hub run` open and find pull requests through GitHub's REST API (`gh api`),
  so they work where `gh`'s GraphQL is refused, as in cloud sessions (AGH-699). Skills say the same for the
  pull requests they open, edit and read.
- The managed `CLAUDE.md` says the hub's rules 1 and 2 (authorship, branches) win over a session's own branch and
  attribution instructions, and names the superpowers key the hub enables (AGH-699).
- Every package declares the distributions it imports, and `make layout` fails on one that is missing; the
  agent-hub-core and agent-hub-claude-sessions wheels no longer ship their `testing` modules; typer is bounded to the
  tested range (AGH-699).
- `make check-changed` runs only the web checks and tests that a change to the web app's `.tsx` files reaches
  (AGH-699).

### Fixed

- The brain-care `inbox` workflow's `group` step states every output cap in its prompt, so a long `target` no longer
  fails its output contract (AGH-504). Your hub's `workflows/brain-care` copy runs instead of the built-in until you
  delete it.
- The sidebar badges show their counts as soon as the app connects, and Portfolio and Project overview refresh on
  the first change after that (AGH-699).
- A live session stream no longer drops a frame published while it replays the stored ones (AGH-699).
- `make check` no longer leaves `vite preview` servers running (AGH-699).
- A stream attached to a live session replays the stored records only up to the session's last record at attach, and
  its catch-up replay stops the same way, so a record emitted after the client connected arrives live and whole, never
  as its redacted stored copy (AGH-725).
- The guard's Bash rule for the curated `brain/` asks only when a command writes into the hub's own brain, read as a
  path from the session's folder or a leading `cd <folder> &&`, not on any `brain/` in the text such as the web app's
  `apps/web/src/screens/brain/` (AGH-720). It also asks on `brain/` itself, on `>|` and on a word split by quotes.
  Arrives after you bump `platform.version` and run `hub sync`.
- `hub web`: a click on a step of a proposal under review selects it and keeps the focus; the step list no longer
  rebuilds its parallel blocks on every render (AGH-659).

### Security

- vite 8.3.5, vitest 5.0.5, undici 7.30.2 and certifi 2026.10.23, past their published advisories (AGH-699).
- `hub web`'s owner sign-off route (`POST /features/{project}/{slug}/owner-signoff`) needs this server's Origin, a
  JSON body and the launch cookie, like the other item writes (AGH-695). Before, a request with no cookie and no
  Origin could write a SHIP eval with `provenance: owner`. In the container it answers 409 `hub_read_only`.

## [0.33.0] - 2026-11-06

### Added

- Agents consult the brain first (AGH-688): `hub mcp` sends server instructions on connect (search the task's topic
  in 2 to 4 key words, read, weigh `kind` and `status`, `propose`, and the `./hub search` fallback), the hub's
  `AGENTS.md` says the same at session start and before a feature's research, and `/kickoff`, `/implement` and
  `/feature` run one search and list up to 5 results. The managed `.claude/settings.json` enables the `hub` server
  (`enabledMcpjsonServers`), so a trusted hub no longer asks to approve it; opt out with `disabledMcpjsonServers` in
  `.claude/settings.local.json` (ADR 0057). The superpowers and plugin double-wiring notes move from `AGENTS.md` to
  `CLAUDE.md`. Arrives after you bump `platform.version` and run `hub sync`.

## [0.32.0] - 2026-11-06

### Added

- `hub web` Learnings: decide several learnings in one hub pull request (AGH-687).
  - The accept and reject dialogs offer "Mark to accept" or "Mark to reject" beside "Open pull request". Marks are
    kept in this browser, and the queue row shows "Marked: accept" or "Marked: reject". After a mark, the queue moves
    to the next learning that can be decided and is not marked yet.
  - A bar above the queue counts the marks. "Review and open PR" lists them by project, each project with its own
    "Open pull request" (at most 50 learnings per pull request). Deciding a marked learning on its own drops its mark.
  - `POST /api/v1/learnings/decisions` takes 1 to 50 accepts and rejects of one project. It opens one pull request on
    `<branch_prefix>learning-triage-<stamp>`, whose one commit moves and archives every note, and stores one
    `learning.accepted` or `learning.rejected` event per learning, each naming that pull request. When any decision is
    refused, the whole batch is refused and nothing is pushed or stored. It is a strict write, like accept and reject.
- `hub web` feature page: a "UX designs" tab, right after Spec, shows each screen the feature designs, one at a time
  (`?doc=designs&design=<file>`) (AGH-687).
  - A design with an HTML mockup opens on it; "Written design" (`?view=spec`) shows the `ux-*.md` instead. The mockup
    is drawn 1280 px wide, fitted to the column or at its actual size, with no scripts and no network.
  - "Comment on a point" drops numbered pins on the mockup that go into the next Discuss message, and the Discuss
    panel offers review questions for the design.
  - `GET /api/v1/features/{project}/{slug}/mockups/{name}` reads one `ux-*.html` mockup as JSON, and
    `GET …/mockups/{name}/page` serves it as a page with a policy of its own (inline styles only), which the tab
    frames. A name that is not `ux-*.html` is a 400; a missing file, a link or a file over 1 MiB is a 404.
    `FeatureDetail.ux_designs` lists each design with its `mockup`.
- `hub web` session review: when a session changed code in more than one repository, the Code tab can show one
  repository at a time ("All repos n", then each repository by its folder name). Picked, the tab lists only that
  repository's files, its pull request, its progress and its code and tests counts. A file a card in the chat opens
  still shows when it is in another repository (AGH-687).
- `hub web`: each browser tab is named after its screen (`<screen> · <project> · agent-hub`), and the app has the
  agent-hub favicon (AGH-687).

### Changed

- The `hub web` scenario builder edits one step at a time, in place (AGH-687).
  - An open step shows what matters, with the rest under "More details". Its action is chosen on the step, the code
    it runs sits under its action, and its body is edited as JSON by clicking it. "Edit all in the panel" opens the
    side panel, and the step then reads "Editing in the panel"; Esc closes the panel first.
  - An open Wait until reads as a poll: Done when lists its conditions, How often gives "every … · up to … · at most
    N checks", each editable in place, and it offers only actions that read.
  - Below 1920 px the left column is a rail of three buttons (Blocks, Variables, Actions) that opens the column over
    the list, and the app sidebar folds to its rail on the scenario page only, where the restored-changes banner takes one line. The
    sidebar's toggle expands it for the visit without changing your stored choice.
- A done Context step in a ticket's panel links to the ticket's context brief in Brain instead of saying "Not reached"
  (AGH-687).
- The `ux-designer` agent also writes a static HTML mockup, `ux-<new|change>-<screen>.html`, beside each design. Run
  `hub sync` after bumping `platform.version` to get it (AGH-687).

### Fixed

- `hub web` scenario builder: a service input's kind always matches its service. Choosing another kind empties the
  field and lists that kind's services, and Undo brings the service back (AGH-687).

## [0.31.0] - 2026-11-05

### Added

- For contributors, `make perf` measures more of `hub web` (AGH-608, AGH-623):
  - the Brain list route, one request at a time and six at once, on a synthetic hub that now has thirty feature
    folders;
  - the app shell's read, `/api/v1/screens/shell`;
  - the Project overview page, `/projects/perf`;
  - `api_kb` on each page row: the kilobytes of API answers the page read before it was ready.
- A driven session can run at an effort level (`low`, `medium`, `high`, `xhigh`, `max`): `POST /agent-sessions`
  takes `effort`, `POST /agent-sessions/{id}/settings` changes it while the session runs, and a reopened session
  keeps it. Without one, the CLI picks it, as before. The same goes for `ultracode` (off by default), and `fable`
  joins the model aliases. Migrations 0011 and 0012 add `agent_sessions.effort` and `agent_sessions.ultracode`,
  and skip a column the database already has (AGH-681).
- `hub web`: one menu in the message box picks the model and the effort, as in Claude Desktop: the model list, with
  the effort levels in a side menu and an Ultracode switch. The new session dialog and New feature have it too
  (New feature also gets the mode), and new sessions start with the effort last picked in this browser. The menu
  opens next to its pill, over dialogs. Fable is in the model list (AGH-681).

### Changed

- The session lists and the feature pages in `hub web` answer faster on a large event log (AGH-609, AGH-610).
  - Database reads reuse open connections instead of opening a new connection for each read.
  - A session list reads the agent-session links of all its sessions in one query. Each session's touched files are
    kept until its events change.
  - With 400,000 events, `/api/v1/sessions?issue=AGH-7` answers in about 75 ms instead of 2.9 s, and a feature page
    is ready in about 0.5 s instead of 8 s.
- The Toolkit page and the Portfolio's "Skills and agents" count the skill and agent uses once, and reuse that count
  until a new event arrives or a new UTC day starts. Before, they counted the event log again in each new second. A
  warm read of `/api/v1/projects/{project}/skills` takes about 30 ms with 400,000 events (AGH-611).
- `hub web` runs the doctor's checks in the background, so no request waits for them (AGH-608).
  - Soon after `hub web` starts, it checks each registered hub, one at a time. It checks a hub again when a file the
    check reads changes (at most once every 10 s), when its last check is 15 min old, and at the next 2 s tick after
    a config change or a hub action made through the app.
  - Health shows when the last check ended, such as "Checked 12 s ago", or "The first check is running". Until a
    hub's first check ends, its Portfolio card shows "Not checked".
  - `GET /api/v1/doctor/findings`, `GET /api/v1/projects`, `GET /api/v1/projects/{project}` and `GET /api/v1/hubs`
    carry `checked_at`, when that check ended. It is `null` before the hub's first check.
- The Features page loads with one call for the feature list, and no longer asks for each feature's tickets every
  minute (AGH-613).
  - While a tab of the app is open and a Linear key is set, `hub web` keeps its ticket cache warm in the background.
    The ticket counts on the list stay at most 15 min old, as before.
  - It reads a feature's tickets again when they are missing or 14 min old. After a rate-limit answer it pauses for a
    minute. After Linear refuses the key, it pauses for 15 min or until a minute after a new key is set.
  - With no key, no open tab, or a hub that reaches Linear through MCP, it makes no Linear call.
- The Portfolio, Project overview, Sessions and Session detail pages load in at most 5 API calls, as `make perf`
  counts them: with the session cookie, on a machine that cannot drive sessions
  ([ADR 0056](docs/adr/0056-screen-shaped-reads.md), AGH-623).
  - Each page asks for its first view in one screen read under `/api/v1/screens/`. The app shell makes two requests
    on every page: its own screen read and the event stream.
  - On a machine that can drive sessions, Sessions also asks for its workdirs and, when the CLI offers cloud sessions,
    for its cloud starts, as before: 5 or 6 calls there.
  - Without the session cookie, or in the container where session control is off, the agent-session parts come from
    their own routes: Sessions then makes 6 calls and Session detail one more.
  - Project overview reads the sessions of the issues worked on in the last 7 days, not the project's 200 newest
    sessions.
  - If a screen read fails, each part of the page reads its own route, as before. The resource routes stay as they are.
- PR bodies stay short and link their sources. The `plain-language` skill has a PR bodies section: the ticket link,
  what changed for the user, the checks with their results, what is left before merge; no placeholders, templates or
  process notes. Every AC, decision or plan step a body cites links to its record in the hub, built from `hub.json`
  (`project.hub_repo`, `project.default_branch`). `/feature` now opens a hub PR with the feature's records once its
  spec, plan and tickets are approved, and Build waits until it merges; `/implement` checks the cited records are on
  the hub's default branch before it opens a code PR. `/implement`, `/feature` and `/fix` point to the rule where
  they write the body; `/fix` now posts the `quality-reviewer` verdict and its findings on the tracker issue, not in
  the PR body. `hub step pr --feature SLUG` links the feature's folder in the body, and the `implement` workflow
  passes it. Run `hub sync` after bumping `platform.version` to get the new skill texts.

## [0.30.0] - 2026-11-01

### Added

- `make check-changed` runs the checks (format, lint, mypy, test layout, version lockstep) on the whole tree, and only
  the unit and contract tests a change can break: those of each changed package and of the packages that import it.
  It takes the paths from `PATHS="<paths>"`, `HUB_CHANGED_FILES` or git against `origin/main`, and
  `python -m scripts.check_changed --plan <paths>` prints the plan without running it. A build file, or a path it
  cannot place, runs every fast test. `make check` stays the gate before a PR and in CI (AGH-620).
- `repos[].check_stop` in `hub.json`: a narrower command the Stop hook runs instead of `check_fast`, with the paths the
  session changed in that checkout in `HUB_CHANGED_FILES`, one per line (in agent-hub, `make check-changed` reads
  them). When the list is too long or git quotes one of the paths, the variable stays unset and the command finds the
  changes itself. `check_fast_timeout` limits whichever command runs, and no check gets a `HUB_CHANGED_FILES` the hook
  inherited. `hub doctor`'s `config.stop_gate` warning no longer fires for a repo that sets `check_stop` without
  `check_fast`. Set the key only after bumping `platform.version` to a release that has it (AGH-619).

### Changed

- A tool call now starts one hook process instead of two: `pre_tool_use.py` runs the guard, then the event sensor. The
  guard answers each call as before, and its decision and the event still reach `hub web`, sent after the answer is
  printed and within one 0.5 s limit for both. The guard also loads less: its patterns are compiled when first used,
  and the sensor writes its request to a plain socket. Run `hub sync` after bumping `platform.version` to get the new
  hook (AGH-621).
  - The project guard (`plugin/<project>/hooks/project_guard.py`) runs in a fork of the hook instead of a new
    `python3`, with the same 3 s limit and the same asks when it fails. A missing `project_guard_runner.py` now gives
    `exit 1 (ModuleNotFoundError: …)` as the cause, where it gave `exit 2`.
  - A missing or broken `guard.py` now gets the guard's ask, where it used to block the call or let it through.
  - While blocked words or env files are set, an event the hook cannot read now gets the guard's ask for any tool,
    where only the tools the guard handled were asked.
  - In a synced hub, `hub run` checks for `pre_tool_use.py`, the hook the settings now name, so a hub missing only
    `guard.py` is no longer refused: the merged hook asks on every guarded call instead.
- `hub workflow list` starts faster. With exactly these arguments, the installed `hub` lists the workflows on a path of
  its own: it loads none of Typer, the `HubConfig` model and the `hub.json` reader, and it turns the garbage collector
  off. The other `hub workflow` commands load less code too (AGH-638).
  - Any other arguments, or a shell completion request, run the Typer app as before.
  - The listing hands over to the Typer app before it prints anything when the folder is not a hub, a workflow has a
    problem, a description holds an escape sequence, the output's encoding cannot hold the text, or an error comes up
    while it reads. The output and the exit code stay the same.
  - The `hub` script now runs `agent_hub.cli.console:main`. `python -m agent_hub.cli` still runs the Typer app.

### Fixed

- `hub doctor` no longer reports `brain.leak` errors for the lines of an ADR draft that reached a repo's `docs/adr/`
  folder, the place a draft is meant to end up. The same lines anywhere else in a repo are still errors, and
  `hub doctor --fix` now judges a draft only by the repo files outside `docs/adr/` (AGH-622).
- The Stop hook now runs `check_fast` when a new code file has ` -> ` in its name, such as `x -> y.py` (AGH-619).

## [0.29.0] - 2026-11-01

### Changed

- `hub web` sends the web app's scripts and styles Brotli-compressed to a browser that accepts `br`, at about a fifth
  of their size. The browser keeps each content-hashed file under `/assets/` for a year. It still checks `index.html`
  on every load, so it picks up a new release at once (AGH-615).
- The `hub web` app loads each page's code when that page first opens, so it starts with much less to fetch. If a
  page's code takes more than 300 ms, a page skeleton shows until it arrives. A page whose code cannot load, or that
  fails while drawing, now shows "This page could not load" or "This page could not be shown" inside the app, with
  "Reload page", instead of a blank window. Answers from `hub web` also no longer wait about 40 ms on a kept-alive
  connection (AGH-614).
- The Brain's note tree in `hub web` draws only the rows in view, so a brain of hundreds of notes stays fast. The tree
  is one Tab stop: the arrow keys, `j`/`k` and `Home`/`End` move between rows, `→`, `←`, `Enter`, `o` and `Space` open
  and close folders, and `↓` in the empty search field goes into the tree. Folders stay open until you close them,
  and the tree stays beside a long note as it scrolls. To find a note anywhere in the brain, search with `/`
  (AGH-617).

## [0.28.0] - 2026-10-30

### Added

- `hub.lock` records the commit of the pinned release: `platform_commit` and `platform_repository` ([ADR
  0054](docs/adr/0054-pin-the-platform-release-by-commit.md), AGH-603).
  - `hub sync` looks the tag up with one `git ls-remote`, only when the pin changes, and never with `--check`. Offline,
    it prints one warning and writes the lock without the commit; restore `hub.lock` from git and sync again with
    network.
  - `hub doctor --only lock.drift` (and a full doctor) checks the tag with a 5 s timeout: a different commit is a
    `lock.drift` error. An older lock without the fields keeps working.
- `hub brief --write-cache` writes the brief to `.hub-cache/brief.json` in the hub. The folder ignores itself in git.
  Plain `hub brief` still writes nothing (AGH-612).

### Changed

- Most `hub` commands start much faster: `hub --version` in about 80 ms instead of about 2 s. `hub repo list` and
  `hub env list` take about 200 ms, and `hub workflow list` about 520 ms instead of 1.3 s. Each command loads only its
  own code, and the built-in workflows ship pre-parsed (AGH-604, AGH-607, AGH-636).
- With a commit in `hub.lock`, `./hub`, the SessionStart hook and `scripts/cloud-setup.sh` run `uvx` once, at that
  commit, with no network call for the release. Without one they use the tag, as before (AGH-606).
- The SessionStart hook shows the cached brief with its age and refreshes it in a detached process, so a session
  starts in about 50 ms instead of several seconds. With no cache or an old one, it shows the short brief and names
  why ([ADR 0055](docs/adr/0055-session-start-brief-from-a-cache.md), AGH-612).
- `hub brief` runs its `git` and `gh` calls together within one 2 s deadline. A `gh run list` that does not answer
  shows `CI: unknown (timeout)` (AGH-605).

Run `hub sync` after bumping `platform.version` to get the new hooks, the shim and `cloud-setup.sh`.

## [0.27.1] - 2026-10-29

## [0.27.0] - 2026-10-28

### Added

- A ticket can own several repos (AGH-585, [ADR 0051](docs/adr/0051-a-ticket-owns-one-or-more-repos.md)): its
  `features.json` entry names `repos: [{repo, slices}]` in contract order, which is also the order its pull requests
  merge in. `hub step ticket-brief` reads main and the plan slices of each repo; one preflight covers every repo
  (`--commit REPO=SHA` per repo, record `agent-hub/preflight/2`); `hub worktree --only` can be given more than once;
  review rounds go to `reviews/<ticket>/<repo>/`; the eval is `agent-hub/eval/2` (a base and a commit per repo);
  the review record and the outcome list the PRs as `prs`, and hub web shows each one. `/implement` conducts such a
  ticket, and the `implement` workflow stops for it and names `/implement`. A ticket with one repo is unchanged.
- `hub repo list|add|set|remove` lists a hub's repos and changes them in `hub.json` without a hand edit. Each change
  is checked before it is written, and a refused change leaves the file as it was. `remove` refuses a repo that
  something else in `hub.json` or your `hub.local.json` still names, and lists each place. Nothing is cloned, synced or
  deleted: the command prints the next steps (`./hub sync`, `./hub setup`, `/onboard`). hub web's Hub config screen
  adds, changes and removes repos the same way, through `POST /api/v1/projects/{project}/config/repos`.
- hub web deletes a scenario from its row's menu on the Scenarios list or from the scenario page's Scenario actions
  menu. A confirm names the file and the `git restore` command; the scenario's file and Claude's proposal for it leave
  the hub folder (never through a link), its recorded scenario runs stay, and the toast offers the restore command.
  That command brings back only the last committed version: a scenario never committed, or edits not committed,
  cannot be restored.
  Delete is off while a scenario run of it is in progress. The API gains `DELETE /api/v1/scenarios/{project}/{name}`
  (204; 409 `scenario_run_in_progress`, `link_in_path` or `hub_read_only`), a strict item write (AGH-596).
- In the scenario builder, a selected step opens in place on its row: what it does (its action, runtime, timing and
  the code it runs, folded), the values it sets (a JSON body indented, with Edit and Copy), the values it takes from
  earlier and where each comes from, what it keeps for later steps, and each required value that nothing gives
  ("Needs a value", with Set it in the panel). A draft action says so, with its commit command (AGH-596).
- A step's service input is picked, never typed, in the open step and in the side panel: a searchable list of the
  services the hub declares, grouped by kind, each with its address in the run bar's environment, and a kind select
  that filters it. The list keeps its group order and its server icon on each row, and names kinds with the
  Environments page's words (a queue is "Queue or topic"). The pick is written as the service's name, or
  `<repo>/<name>` only when two repos share the name (AGH-596).

### Changed

- The guard asks before `hub repo add|set|remove`, as it does for `hub env`, because a change can alter the
  `check_fast` the Stop hook runs. Both now also ask when a `--` comes before the subcommand. Run `hub sync` after
  bumping `platform.version` to get the new guard and the `AGENTS.md` line that names `./hub repo`.
- The Scenarios list is laid out as the Features list: one row per scenario with its pack (and its project, with
  several) as tags, its description, its steps and its last scenario run, waiting, running and failed rows first, in a
  page box capped at 1440 px (AGH-596).
- The scenario page builds and runs a scenario on one screen, which replaces 0.26.0's storyline and Run mode. A run bar
  over the blocks holds the environment (never a production one unless you pick it), the mode, the inputs, Plan and the
  verdict, and Start. A run strip shows the scenario run on the blocks, with Cancel or Hide its states and Follow. A
  run panel beside them holds the debug pause, This plan, the draft actions to commit in one commit, and the scenario
  runs, each with Show (`?run=`). Each block shows its state in the shown run, what it kept, its plan line and its
  breakpoint (`b`), and renames in place with `F2`. Old `?mode=run` and `?view=document` links land on the one screen
  (AGH-596). A step's title keeps its room when the row's right side is full (AGH-596).
- The Graph view of a scenario written as blocks is drawn by its stages: a band per stage between Start and End, its
  blocks left to right, If, At the same time and Repeat as frames. Each graph card reads as its Blocks row, for a
  graph scenario too (AGH-596).
- Every code and file hub web shows is coloured by its language through one `HighlightedCode` component
  ([ADR 0052](docs/adr/0052-syntax-highlighting-across-the-app.md), proposed): the builder's YAML and the Migrate
  preview, an action's files, every command, a hook's command, a skill's Raw view and bundled files, and a Studio
  draft's files. No new dependency (AGH-596).
- Every select drawn as an input in hub web (`select.ah-input`) is drawn as a macOS pop-up button: a small
  up-and-down chevron from the tokens, with the same hover, focus and disabled look everywhere. The pill selects in
  New feature, the Composer and New session keep their own look (AGH-596).

## [0.26.0] - 2026-10-27

### Added

- `hub step prompt --stage STAGE --with NAME=VALUE…` prints the prompt the `implement` workflow gives one of its
  agents (preflight, ticket plan, spec and quality lenses, ticket eval), and `hub step output --stage STAGE` checks a
  subagent's reply against that agent's output contract, as a workflow run does. `hub step change-request` takes its
  evidence, proposal and affected tickets from `--findings` when they are not given.

### Changed

- `/implement` (and so hub web's Start on a ticket) no longer runs `./hub workflow run implement`, which the hub's
  sandbox stopped at its first agent step. The session conducts the ticket itself: context brief, preflight, a plan
  change request the owner decides in that chat or in the ticket panel, worktree, ticket plan, implementation, review
  rounds, ticket eval and, after the owner's OK, the PR. Each agent stage is a subagent with the workflow's own prompt
  and checks, and the chat reports each stage. The records are the ones a run writes, so the ticket page shows each
  stage, and the ticket's sessions list that one session. A ticket stacked on a blocker in review now goes through
  `/implement` too. The `implement` workflow is unchanged for the Workflow runs screen and the CLI. Run `hub sync`
  after bumping `platform.version` to get the new skill.

### Fixed

- hub web's New scenario writes the new scenario as blocks (`version: 2`), so it opens in the builder as stages and
  its runs can be debugged. The blank scenario is one stage holding one You block, and the brief Claude gets teaches
  the blocks format. Saving a new scenario written as blocks no longer fails with "Field required".

## [0.25.0] - 2026-10-26

### Added

- Scenarios written as blocks, and a debugger for their runs (ADR 0049, accepted): a scenario may be written as
  `version: 2`, named stages of ordered blocks (Do, Wait until, You, Wait, Include; Repeat, If/else, At the same
  time), which core translates to the node graph at load, so the policy, gates, records and fixtures work as before,
  and each load or plan problem names its block's address and tree key path. `generator` writes a scenario in one
  canonical form, which `hub scenario migrate` and hub web's Save share. `hub scenario migrate [NAME…] [--check]`
  writes graph scenarios (`version: 1`) again in place as blocks, or writes nothing and names each node it cannot map
  and why; `hub doctor` warns (`scenarios.graph_format`) on each graph scenario, which a later release stops reading,
  and `hub init` seeds `demo-service-up` as `version: 2`. A scenario run written as blocks can be debugged off
  production: `hub scenario run --break ADDR`, `hub scenario break RUN [ADDR]… [--off|--set]`, `hub scenario step RUN`
  and `hub scenario continue RUN` pause it before a block, run the next block, or run to the next breakpoint; no debug
  command answers an ask, edits a value or changes what the run does, and the `debug.*` events record each pause and
  command. In hub web, the builder edits a `version: 2` scenario as its stages of blocks (stage headers to add,
  rename, move and remove, a Stage block in the Blocks tab, each block numbered by its address, the Graph view a
  picture of how they run, Claude's prompt and proposal review in blocks), and Save of an unchanged file writes
  nothing; it keeps editing a `version: 1` scenario as before and offers Migrate for it. A scenario run's page lists
  the blocks the run pinned, each with its state and a breakpoint toggle, offers Step and Continue in a debug pause,
  and shows the run's inputs and each finished block's values while it is paused; the scenario page sets breakpoints
  before a start. The API gains the routes for breakpoints, Step, Continue, a paused run's values and migrate, and a
  scenario run's start takes `breakpoints` (AGH-507).

### Fixed

- `hub web` answers 404 to a request whose path holds a control character (a trailing `%0A` included), before any
  other check, so no such path reaches a route without the checks its own path gets (AGH-507).

## [0.24.0] - 2026-10-25

### Added

- The built-in `flaky` pack (AGH-449) runs one pytest test many times to tell why it fails only sometimes:
  `./hub workflow run flaky --input repo=<dir> --input test=<node id> --live` (`runs`, default 20, is the runs per
  mode; fetch first). Each round runs it alone, in its file's order, shuffled (pytest-randomly or
  pytest-random-order) and with its folder under pytest-xdist `-n auto`, in a throwaway worktree at
  `origin/<default branch>`; a mode whose plugin is missing is skipped and named. When a run fails, a read-only agent
  names the likely cause, and the counts, the cause and the failure tails go to `brain/_inbox/flaky-<test slug>.md`,
  one note per test; no code change and no tracker write.
- A ticket page, `/tickets/<project>/<issue>`, shows the commits, files and pull requests a ticket's sessions changed,
  each session with what it did, and for a feature's ticket the feature's records; the Tickets list now also keeps a
  feature's tickets, tagged Feature (AGH-521).
- A New scenario button on the Scenarios list and in its empty state opens `/scenarios/new`, a guided form (what to
  check, environment, pack, name) that hands Claude the request and the scenario format in the Discuss panel, then
  watches the catalog for the new scenario, as New workflow does; "Create it blank and build with blocks" saves a
  one-step scenario and opens it in the builder (AGH-521).
- The scenario page has a builder: a numbered step list with a Blocks tab to build by hand, Variables and Actions
  tabs, the environment in view, and a step editor with Settings and Script tabs; values read as name, value and what
  it is, shared values move into the environment, JSON values are edited as fields or JSON, Claude can propose steps
  to review, and unsaved work is kept. Its API validates, saves as a recorded version, reads Claude's proposal and
  writes draft actions (AGH-521).
- Scenario run values and environment values: an action input a step leaves out takes the scenario run's input of that
  name, and a run input not given takes the environment's non-secret value of that name (`values` in `hub.json` or
  `hub.local.json`, set with `hub env add|set --value NAME=VALUE` and `--unset-value`) before its default (AGH-521).
- ADR 0049 (proposed): scenarios as ordered stages of blocks (`version: 2`) translated to the graph at load, and a
  debugger as engine run control, with its reference fixtures; not built yet (AGH-508, AGH-521).

### Changed

- `/feature` step 0 asks, in the brief's Outcome, for the line "How we will know after merge that it solved the
  problem" with a signal anyone can check (a command `post-merge-verify` can run, a `/retro` number by a date, or no
  new bug of a kind for N weeks). `/triage` drafts it, and the Definition of Ready lists it. `./hub run` still checks
  the headings only. A hub gets it with `hub sync` after it bumps `platform.version` (AGH-451).
- The hub's agents keep code comments short and plain: the `plain-language` skill gains a Code comments section with an
  example and a rule to prefer the common word to an internal name, the rendered `AGENTS.md` rule 6 counts code
  comments as text for people, and the `quality-reviewer` flags comments that restate the code, narrate the change or
  name a ticket. A hub gets it with `hub sync` after it bumps `platform.version` (AGH-521).
- The sidebar has two groups: Work (Features, Tickets, Scenarios, Sessions, Workflow runs, Environments) and Knowledge
  (Brain, Learnings, Toolkit) (AGH-521).
- The sessions rail beside the chat resizes from its right edge (drag or arrow keys, kept in this browser, Home resets
  it), and the chat column stays still while it does (AGH-521).
- The Environments, Brain, Toolkit and Hub config project pickers show a calm setup hint (Setup tips, Setup needs a
  fix) instead of the red Doctor errors badge, and nothing for a healthy hub; the Portfolio keeps the badge (AGH-521).
- The Features list says each feature's stage in words (step name and "step N of 8"), its criteria as "N of M", what
  comes next in plain words, its label beside every title, and the features a live session is working on now at the
  top of In progress; it warms the Linear snapshot so a feature whose tickets are done leaves In progress (AGH-521).
- The feature page's header shows what the feature's sessions cost so far (`cost` on `GET
  /api/v1/features/{project}/{slug}`) instead of the AC bar, its golden path leaves out a skipped UX design step and
  keeps Acceptance not reached while Build is in progress, and the ticket panel is laid out around its current step:
  the steps across, the open step's evidence under them, one callout for what waits, and ACs, dependencies and
  sessions as rows (AGH-521).
- A workflow opens as a pan and zoom graph, top to bottom in topological order, with rounds as frames, a docked step
  panel, zoom, fit and a minimap; run detail uses the same canvas. The feature's ticket flow moves onto that canvas:
  cards with the AI session, step bar, ACs and assignee, one trunk per blocker, one Tab stop with arrow keys along the
  edges, and a full window view (`f`) (AGH-521).
- The scenario page reads as a storyline of steps beside a run panel, with each step's action, values and stops in
  words, the actions' scripts and the scenario file one click away, and it follows a running scenario run live, with
  Cancel; `GET /api/v1/scenarios/{project}/{name}` adds each step's keys, the file and the actions it calls (AGH-521).
- `make demo` also seeds scenarios: two synthetic actions whose scripts reach nothing, the scenario
  `demo-order-roundtrip` beside the `demo-service-up` example `hub init` writes, a `local` environment with a value,
  and three scenario runs (passed, failed, running) (AGH-521).

### Fixed

- Start on a ticket free to start runs `/implement`, so its Context and Preflight steps are recorded; a stacked ticket
  stays on `/feature`'s in-line steps (AGH-521).
- An AskUserQuestion question or answer longer than 200 characters can be answered from hub web: the key and the
  answer take up to 8192 characters and the Other field up to 4096 (AGH-521).
- Skipping a question, or denying a tool use without a message, no longer breaks the session: the deny carries a
  default message for the request's kind, since Claude's API refuses an empty error tool result (AGH-521).
- The review's diff colours each hunk on its own, so a string or comment left open in one hunk no longer colours the
  next (AGH-521).

## [0.23.0] - 2026-10-23

### Added

- `hub web` starts workflows by itself (AGH-481, ADR 0048, proposed): `hub.json` declares `schedules` (a workflow, a
  5-field cron read in UTC, inputs and an optional environment) and `events` (a workflow started on a repo's `merge`,
  `ci_red` or `pr_opened`, polled through `gh` every 5 minutes, the first poll a baseline). Each slot and each event
  starts at most once, kept in `<hub>/.agent-runs/schedules/state.json`; a slot missed while `hub web` was down runs
  once when it comes back. Such a run records `trigger` in its start record. `hub workflow schedule list` prints each
  schedule's next start, and the `hub doctor` rule `workflows.starts` reports an entry that names an unknown workflow
  or `issue-to-pr`.
- The built-in `retro` workflow pack: the week's run metrics (per workflow from the run records, plus the retro
  metrics, `hub skill-usage` and the transcript counts), at most five changes from an agent that a script keeps only
  when they cite those numbers exactly, the owner's pick, and issue drafts in `brain/_inbox/retro-<date>.md` for
  `/triage`; no node writes the tracker. `/retro` starts it when the pinned CLI has it. Left out for now: per-workflow
  cost (AGH-303) and the event store's per-workflow numbers (AGH-450) (AGH-488).
- `hub skill-usage [--days 7|30|90]` prints the hub's own skills and agents (its `.claude/skills` and `.claude/agents`)
  with their runs over 7, 30 and 90 days and their last use, never-used first, as a Markdown table read from the
  local event store (AGH-482). `/retro` gathers it when the pinned CLI has it; `GET /api/v1/skill-usage` serves the
  same report.
- The Portfolio shows the hub's skills and agents with their runs over 7, 30 or 90 days (a switch, 30 days by
  default), never-used first, with the last use; the first 10 rows, then "Show all" (AGH-482).
- The built-in `post-merge-verify` pack (AGH-490) runs the merged tickets' AC verifications again on the default
  branch: `./hub workflow run post-merge-verify --input repo=<dir> --input sha=<merge sha> --live` (a blank `sha`
  verifies every passing AC at `ref`, default `origin/main`; fetch first). Each verification runs once, in a throwaway
  worktree at the commit with `WT` set to it; one with a machine path is listed as "cannot run after merge", never as a
  failure. A read-only agent names the merge likely behind each failure, and the report goes to
  `brain/_inbox/verify-<date>.md` (nothing when all pass); no tracker write. To run it on each merge and every Sunday,
  add to `hub.json` `"events": [{"workflow": "post-merge-verify", "on": "merge", "repo": "<dir>", "inputs": {"repo":
  "<dir>"}}]` and `"schedules": [{"workflow": "post-merge-verify", "cron": "0 6 * * 0", "inputs": {"repo": "<dir>"}}]`.
- The built-in `brain-care` pack (AGH-487), seeded by `hub sync`: `inbox`, the weekly inbox review (a read-only agent
  groups `brain/_inbox/` notes, the owner decides each group at its own gate, an external note always alone, then one
  hub PR with only `brain/` changes), and `context`, the monthly always-loaded context audit (a script names the files
  past `/context-audit`'s limits; a trim, in a hub PR, only after the owner's approval). `/learn promote` starts `inbox`.
  Neither writes the tracker.
- The built-in `spike` pack (AGH-492): `/feature` runs a spike as the `spike` workflow (recall, research, 2 or 3
  options, the owner's pick or a request for more, a premortem of the pick), which writes
  `brain/features/<slug>/research.md` and an unnumbered ADR draft for `/adr`, changes no code, and ends done, marked
  incomplete, when its timebox of agent time (`--input timebox=2h` by default) runs out.
- The built-in `incident` pack, started by `/incident` (AGH-483): git evidence since a window (first-parent commits,
  tags and changed files of each repo as last fetched; failing checks on main and logs are left out, so the owner pastes
  excerpts into the report), a recall of past incidents, at most 5 ranked hypotheses each with a read-only check, run
  as an argv on an allow-list in a throwaway worktree with an environment built from nothing, a mitigation gate, then a
  hand-off draft for `/fix` (or `/change`) and a blameless postmortem draft (`draft`, or `open` when nothing was
  confirmed) in `brain/_inbox/`. The pack applies nothing and writes no tracker.
- The built-in `upgrade` workflow pack (AGH-484): one uv or npm package from its changelog to a PR. The bump is made
  with the repo's own tooling (`uv add`/`uv lock --upgrade-package`, `npm install --ignore-scripts`), never by
  editing a lockfile; the upstream release notes are read without a token; a read-only agent lists where each
  breaking change hits the repo; the repo's `check_fast` (read from `hub.json`) runs, then up to three adapt rounds;
  test strength runs on the adapted lines; a major bump, no changelog or more than five touched files asks the
  `size` approval; the full check runs, and the push waits on the `publish` approval. Three red rounds end the run
  `blocked` with the failing check named. Existing hubs get the pack on `./hub sync`.
- The `security-sweep` built-in pack (AGH-486): weekly read-only scanners on every repo, a security-reviewer triage
  of the new findings, and a note in `brain/_inbox/` for `/triage`, with no secret value and no tracker write.
- The built-in `backlog-care` pack and `/triage --backlog` (AGH-489): the skill reads the open issues (at most 50, or
  `--limit N`, oldest first) into one JSON file and runs `backlog-care` on it. The run reports orphan, stale,
  duplicate and cyclic issues with their evidence and how many open issues were left unread, drafts at most 10 issues
  with neither the ready label nor `needs-human`, and opens one approval per issue (apply or skip). No node reads or
  writes the tracker: `/triage` applies the approved drafts after the run, one issue at a time, and leaves skipped
  ones as they were. A schedule cannot start it (it needs the file the skill writes): run `/triage --backlog` weekly.
- The built-in `doc-drift` workflow pack (AGH-491): after a merge (or monthly), it lists the contract names the change
  removed, finds the doc lines that still name them, has a read-only judge propose each corrected line, and after the
  owner's approval opens a docs-only PR in the repo. ADR lines are reported, never edited; nothing writes the tracker.
- The built-in `review-incoming` workflow pack (AGH-493): someone else's PR through the spec, quality and security
  lenses (the security lens when a script finds the diff touches input handling, auth, secrets, subprocesses, file
  paths or parsing), the repo's `check` at the head in a throwaway worktree (never for a fork), then one draft in
  `.agent-runs/review-incoming/<run>.md` that you edit and answer with `./hub workflow respond <run> --choice
  comment|request-changes|approve|reject`. The run never posts: it writes the payload `/review` posts. A new pack
  folder: `./hub sync` seeds it into an existing hub.
- A built-in `release` workflow pack (AGH-494): `/release` runs it to list the PRs merged since the last tag,
  propose the version, make the release commit, compute what `hub sync` rewrites, write the notes and run the check on
  that exact commit; the release PR opens after the owner's approval. Once the platform repo's release workflow has
  tagged the release commit (the PR's head: merge it with a merge commit), a second approval opens the hub PR that
  raises `platform.version` and runs `./hub sync`. A red check ends the run blocked; no node creates a tag or writes
  the tracker.
- A flow table (AGH-495): which built-in flow to use, how it starts, the gates you decide and the hub skills and
  agents it reuses, generated from each built-in workflow's description and its pack. A new hub's `README.md` ends
  with it, and the new `docs/FLOWS.md` holds the same table with each flow's details; an existing hub can copy it from there (`hub sync`
  does not rewrite the README). `/kickoff` and `/triage` now route work to the flows by name.

- `hub step config [--branch NAME --slug SLUG|--run-slug]` prints, as one JSON object, the `hub.json` values the
  built-in packs' scripts need (the project's branch, the developer's branch prefix with `hub.local.json` first, the
  author, the ready label and team keys, each repo's GitHub name, default branch and gates, and target skeletons for
  `hub step commits|pr`), read-only and without any token (AGH-480). Every pack's scripts now take these values from a
  `config` node instead of opening `hub.json` or `hub.local.json`.
- Scenarios and actions (AGH-350, [ADR 0041](docs/adr/0041-scenarios-actions-and-enforced-access.md), proposed;
  [scenarios.md](docs/design/scenarios.md)). The CLI parts shipped in 0.19.0 and 0.20.0 without an entry here, and the screens in
  0.21.0 (below); this entry covers the whole feature. A hub without `scenarios/`, `actions/` and `environments` renders, syncs and runs
  workflows as before.
  - Actions are a project's own scripts in the hub's `actions/<pack>/` (AGH-352, AGH-356): each declares an `effect`
    (`read`, `write`, `destroy`), typed inputs (a `service` input resolves to its endpoint in the environment) and an
    output schema; a script reads one JSON object on stdin and prints one JSON value, and in `plan` mode changes
    nothing. Only an action committed in the hub runs; a new or changed one is a draft. `hub action list|plan|run`.
  - The access policy in core decides every action before it runs, from the environment's `access` (`hub.local.json`
    only tightens), the effect and who proposed it: allow, ask (an approval gate `<step>__ask`) or deny. A production
    write or destroy never runs, and no key or flag turns an ask into an allow (AGH-352).
  - Credentials: an environment or endpoint may name a git-ignored dotenv file, `credentials.env_file`
    (`hub env add|set --env-file`). Only the action's process gets its variables, values are redacted from the
    action's output, and every agent session loses the declared credential names. The guard denies agents any read of
    a declared env file (rule `env_file`) and asks when a command or URL reaches an endpoint of a read-only or
    production environment (rule `environment_endpoint`); doctor's `environments.env_file` warns about a missing,
    not ignored or outside file (AGH-352, AGH-354, AGH-356).
  - Scenarios are workflow files with `kind: scenario` in `scenarios/<pack>/`, built from `action` and `expect`
    (poll a read action until `until_when` holds) steps with `capture` and `$CTX` (AGH-355). `hub scenario list|plan`
    shows each step, its endpoint, content hash, draft state and decision before anything runs (AGH-357);
    `hub scenario run` pins its actions and gates, runs in `regression` mode (no agent; a divergence fails it) or
    `interactive` mode, the default (AGH-358, AGH-360).
  - Process workflows may declare `environment` (`hub workflow run --env`): their `action`, `shell` and `script`
    nodes get the same policy (`shell` and `script` take `effect`, default `write`) (AGH-359).
  - An interactive scenario run pauses at an investigation gate when a step diverges. `hub web` starts one read-only
    Claude session that may read the hub, run read actions and record findings and workaround options with
    `hub scenario propose`; you pick an option, retry or stop (`hub workflow respond`, or hub web) (AGH-360, AGH-361).
    `hub scenario findings RUN` lists the findings; `--issue` creates a tracker issue once after a `y`, `--inbox`
    writes an inbox note (AGH-362).
  - `hub web` gains the scenario routes (AGH-363) and the Scenarios screens in the sidebar's Work group (AGH-364):
    the list, a scenario with its plan for a chosen environment and Start, and a scenario run's timeline with the
    investigation chat, the options with their plans, the pick and its policy asks. `/runs` lists workflow runs only;
    a scenario run's `/runs/<id>` redirects to its page.
  - `hub init` writes an example: the read action `actions/demo/demo-get-status.yaml` with its script and the scenario
    `scenarios/demo/demo-service-up.yaml`, each only where absent (AGH-365). They are your files: `hub sync` never
    adds them to an existing hub and `hub.lock` does not list them.

### Changed

- `/upgrade` starts the `upgrade` workflow (`./hub workflow run upgrade … --live`) for a uv or npm package, one run
  per package; a toolchain, plugin pin, Docker digest, GitHub Action or lock-maintenance bump follows its steps by
  hand, as before.
- `/review` reads the PR into files, fetches its head to `refs/agent-hub/review/<n>` (never a branch) and starts
  `review-incoming`; it posts only when the run ended with an outcome, after the payload's sha256 matches the run's
  record, and deletes the ref once the run ended (AGH-493).

## [0.22.0] - 2026-10-23

### Added

- `hub web`'s knowledge view (AGH-393): search a project's notes and repo docs from its Brain screen and from ⌘K's
  "Brain notes" group, over the `hub search` index, synced on each search
  (`GET /projects/{project}/knowledge/search`); "Linked from" under each note lists the notes and repo docs that link
  to it (`GET /projects/{project}/brain/backlinks`; the index now stores each document's links into `brain/`, read
  with the doctor's `links.dead` scan); "Where this note came from" shows its provenance, sources, the accepted
  learnings that put it there and their sessions; and the learning detail shows the trail session → proposal →
  decision (pull request) → note. `GET /learnings` takes `brain_path`. The database gains migration 0010 (the
  `knowledge_links` table), and the index's version becomes 2, so each hub's index is rebuilt once by its first
  search, reindex or note read after the upgrade. Nothing measures a note's effect.

## [0.21.0] - 2026-10-23

### Added

- Scenarios in `hub web` (AGH-364): a **Scenarios** entry under Work, after Workflow runs, opens the list of the
  hub's scenarios (`/scenarios`, filter with `?q=`). A scenario's page shows its plan and starts a run, the
  environment pre-filled from `?env=` (the plan never runs on load). A scenario run has its own page
  (`/scenarios/<project>/<name>/runs/<run>`) with its timeline, the investigation's answer options and its
  findings; `/runs/<run>` for a scenario run redirects there, and search lists scenario runs. Workflow runs shows only
  once a run of kind `workflow` exists. An investigation session keeps its read-only permission mode, and its chat
  shows no mode switch.

- `hub.json` → `repos[].ui_paths` (AGH-474): optional globs of a repo's screen paths, matched from the repo root
  (`**` spans folders); absent means the repo has no UI. The new `hub doctor` rule `repos.ui_paths` warns about each
  glob that matches no file of the repo's checkout. A hub can set the key only once its pin carries this release.
  The rule reads the repo checkouts even when no repo sets `ui_paths`: a hub that turned off `brain.leak`,
  `links.dead` and `repos.agents` now gets the missing or unlistable checkout findings under `repos.ui_paths`.
- Review outputs accept `reviewer` `ux` and `overengineering`, saved as `reviews/<ticket>/ux-r<N>.json` and
  `overengineering-r<N>.json` (AGH-474). Existing review files stay valid. The lenses that write them come later.
- A merged ticket's outcome (two-level-flows S3, AGH-473): `hub step outcome --feature --ticket --pr --built --changes
  --interfaces [--merged-at]` writes `tickets/<ticket>/outcome.md` once (frontmatter `merged_at`, `pr`, `dependents`;
  what was built, what changed against the plan, the final interfaces), never committing; a second run writes
  nothing. In `hub web` the ticket's Merged step reads "Outcome recorded" and Build counts the ticket merged when
  Linear has it Done or its outcome exists, on the Features list, the detail and the Tickets tab alike (Build is done
  without Linear once every ticket has an outcome). A dependent whose latest preflight predates a blocker's outcome
  reads Preflight "stale" with "<blocker> merged: re-run preflight" until a newer preflight runs. A malformed outcome
  (16 KiB at most) turns only its Merged step unknown.
- A built-in `preflight` workflow (`sdlc` pack, AGH-473): a dependent ticket's read-only preflight after a blocker
  merged (`hub workflow run preflight --input feature=… --input ticket=… --input blocker=…`, which `/merge` will
  start). It changes no checkout and makes no branch, commit or PR; on plan drift it opens a change request and waits
  for you, as `/implement` does. `hub step preflight-due` says first whether the dependent still has to read the
  outcome, so running it again for the same merge adds no second preflight.

### Changed

- `ticket-pass` now includes the preflight from the new built-in `preflight-check` workflow (AGH-473), so its
  preflight steps are recorded as `<pass>__check__<step>` (`pass-1__check__preflight`, `pass-1__check__gate`…). A
  hub's own fixtures or scripts that name `pass-1__preflight` and the like need the new names.

## [0.20.1] - 2026-10-22

### Added

- `release.yml` creates the release tag when dispatched (AGH-455, ADR 0047): `gh workflow run release.yml -f version=X.Y.Z
  -f sha=<full sha> -f notes=…` checks the version, that the commit is on `main` and declares that version, and that
  the tag is new, then pushes the annotated tag with the notes as its message, and runs the release checks on it. The
  tag is created only on a dispatch from `main` (any other ref fails the run), and the run is named
  `release vX.Y.Z at <sha>`. A tag pushed by hand is still checked. The `/release` skill opens the version PR itself, dispatches the workflow and
  watches its run; a platform repo without such a workflow still gets the commands printed for the owner.
- An environment's page in `hub web` offers "Find services with Claude" (AGH-418): pick the repos and environments,
  and a read-only Claude session starts on the click; its progress shows the cost, the conversation and Stop. The
  review lists each proposed environment and service with the file and line it came from and its status (new,
  differs from yours, already declared); new ones start selected, production and differences wait for you, and one
  write adds the selection to `hub.json`. Probably missing services lead to Add service, and the Environments page
  leads back to a search still open.
- `hub web` can find a project's services with a read-only Claude session (AGH-418, ADR 0046):
  `POST /projects/{project}/environment-discoveries` starts a session limited to `Read`, `Grep` and `Glob` (no MCP
  server; any other tool request is denied without asking) on the picked repos, and each read answers its state and
  the proposal of its final reply, every item checked with `hub.json`'s shapes, its access set from a preset and
  marked new, differs or already declared. Nothing is written until the person applies rows through the batch edit.
  The database gains migration 0009 (a session's tool access, kept when it is reopened).
- `hub web` has an Environments page, in the sidebar's Work group (AGH-417): a table of the project's environments
  (what agents may do, secrets by name, services, who set them) whose rows open each environment's own page. There
  you change the access (for the team, or stricter for you only), where the secrets live and the description in place,
  one section at a time; see its services and open one in a side panel to change its kind, description and every
  address at once; and read a short summary of what agents see. Removing an environment in use is one confirmation.
  Step-by-step pages add an environment or a service by plain questions, including where an environment's secrets
  live; for an env file, hub web lists its variable names, never a value (`GET /projects/{project}/env-file-keys`).
  A long address, and a long name in the chat's files list, is shown whole when it fits, else cut in the middle with
  the whole text on hover. The Hub config screen keeps a summary row that opens the page.
- `hub web` reads and edits the declared environments and services (AGH-416). The Hub config view carries every
  effective environment and repo service with the file it comes from (and hub.json's access of a tightened one), and
  `POST /projects/{project}/config/environments` adds, changes, renames and removes environments, services and
  endpoints in `hub.json` or `hub.local.json`, one edit or a batch written together, checked as a read checks them and
  never committed. A team rename also renames your own `hub.local.json` entries; other developers rename theirs.
- Session review in `hub web` (AGH-424): the Code tab shows the code and its tests together or apart (kept per
  browser); a narrow file list keeps each name on one line, cut at its end; diffs (review, transcript edits, commits,
  item history) are coloured in the file's language as on GitHub, and highlighted code takes GitHub's syntax palette;
  files the session touched and then put back sit in a `Discarded` tab, out of the totals and the review; a pull
  request's diff expands around its hunks, read from the new `GET /api/v1/agent-sessions/{id}/repo-changes/file`.
- hub web gains a Tickets list (sidebar Work → Tickets, `/tickets`, AGH-426): the maintenance, fixes and small
  changes the sessions worked on outside a feature (`/fix`, `/refactor`, `/upgrade`, `/incident`, `/triage`,
  `/deliver`, `/review`, hub runs), one row per tracker issue under Needs you, In progress and Ended, with a Kind
  filter and search. **Start ticket** opens the New session dialog on the hub folder with `/fix` in the prompt.
- `hub web` lists an env file's variable names, never a value (AGH-417): `GET /projects/{project}/env-file-keys`
  reads only a regular file of at most 64 KiB that the hub or a declared repo holds, reached through no link, and says
  whether git ignores it. A long name in the chat's files list is shown whole when it fits, else cut in the middle with
  the whole text on hover.
- `hub web`'s agent-session API takes PDF and text files with a message for Claude to read, up to 10 per message and
  5 MB each (AGH-419): a PDF goes to Claude as a document, a text file as text that names it. The server keeps no
  file byte, only each file's name and size in the log. A session's first prompt may carry pasted images and files
  too. The agent-session routes' body cap goes to 160 MiB.
- `hub web` starts a feature with Claude (AGH-420): New feature on the Features list opens `/features/new`, where
  you describe what to build in a box that takes images, PDFs and text files like the chat, and optionally give the
  tracker issue, a slug and a size. Start with Claude (or Ctrl/⌘+Enter) opens the Discuss panel on a conversation in
  the hub folder that runs the hub's `feature` skill from the brief, one question at a time; the page links to the
  feature once its record is written. Code fields such as the issue id now show in the mono face.
- `hub web`'s chat takes PDF and text files with a message for Claude to read, up to 10 per message and 5 MB each
  (AGH-419): Attach, a paste or a drop adds them as chips with name and size beside the images, and a sent message
  lists them. The server keeps no file byte, only each file's name and size in the log. A session's first prompt may
  carry pasted images and files too, so the Discuss panel takes them from its first message. The agent-session
  routes' body cap goes to 160 MiB.
- A sessions rail sits beside the full chat (AGH-422): the sessions waiting for you, then the open ones, then the
  recent ended ones, each named by its ticket as the chat's header names it and tagged with its project, ticket and
  feature; a filter narrows it and it folds to a strip of status dots. The app's sidebar and the rail take the chat's
  softer style, and the chat page never scrolls past its own height.
- The full chat's header is a toolbar on the window and a heading in the column (AGH-422): the breadcrumb names the
  project and the session's short id, the title has its own line with the status, feature and cost under it, the
  cost reads "Cost $X · estimated" with the split in its tooltip, Review changes is the only bordered button while
  files wait, background tasks show only while they run, and "Open timeline" and "Open cost details" are one click
  away.
- hub web's chat reads calmer, in the panel and on its page (AGH-422): Claude's reply flows without a bubble at 15/24
  in a 768 px column, your turn is a soft card, one pulse is the only motion, and no chat text is under 12 px. The
  composer is one floating card with round Send, Stop and attach buttons, the Discuss references inside it and the
  mode and model pickers sized to their value; tall images stay inside their thumbnail.
- hub web's Discuss panel talks with a feature's own session (the one that wrote its spec, research or plan) from
  the feature's page, with a new conversation one click away (AGH-422). The panel resizes from its left edge (kept per
  browser), docks beside the page from 1280 px and lays over it below, closes with Escape and gives focus back; its
  header is two quiet rows with one menu, it shows what Claude is doing and full errors, and it starts with a short
  title and the starters as rows.

### Changed

- The chat's side drawers (Activity, Steps, Background tasks, the review) close on a click outside them. The Steps
  drawer reads as a timeline: each call's icon, what it is for with its command below, a calm Failed or Denied, its
  output folded behind one line. An expanded tool call reads like a terminal: a `$` command line with its
  description and Copy, a JSON reply in the JSON viewer, grep output with coloured paths and line numbers, a line
  count, Copy and "No output" (AGH-423).
- hub web: a workflow's page reads as a step timeline beside a sticky About rail, capped at 1280 px: each step
  leads with what it does, then its kind, id and what it waits for; conditions and a rounds step's real stop rule
  are visible text, commands have Copy, prompts fold with Copy, and `j`/`k` move across steps. A node chosen in the
  graph opens under it at full width. The Toolkit's Workflows tab shows catalog cards like its other tabs (AGH-427).
- hub web: with All projects in scope, Toolkit, Brain and Hub config let you pick a project from cards that carry
  the Portfolio card's head (name, team, hub, repos, platform, health), the section's figures and a foot line for
  what needs a look, with a Retry when that project's source fails; `j`/`k`/`o` move across the cards (AGH-427).
- `hub web`: the owner can mark an acceptance criterion they checked by hand as passing, from its card in the
  Acceptance criteria tab (AGH-425). It writes an owner sign-off eval over that AC only; the AC then reads "Signed
  off" and counts as passing even though `features.json` still says it does not. `POST .../owner-signoff` takes
  `acs` for it, with the sign-off's usual refusals.
- The `/summarize` skill repeats every open question of a record in its summary, in plain words with its context and
  options, and `hub web` shows those questions above the Approve bar while the summary is current (AGH-425). It
  arrives with `hub sync` after you bump `platform.version`.
- `hub web` feature page (AGH-425): an approved spec, research or plan says it is approved instead of offering the
  approval again; the tabs read Spec, Research, Plan, Acceptance criteria, Tickets, Eval; the header no longer shows
  ticket chips (the Tickets tab has them); each feature's fixed label, its slug, shows beside its name on its page
  and in the Features list.
- hub web: the project overview shows the hub configuration at a glance in four plain-sentence cards (where the
  work comes from, how work is named, what agents may touch, the hub), Recent work as the features and tickets
  worked on in the last 7 days instead of sessions, and a plainer Repositories table (checks and agent instructions
  in words, commands in a tooltip). Tooltips are reachable by keyboard, a failed sessions read says so in each
  column, and the header's setup badge opens Setup and health (AGH-427).
- The light theme of `hub web` uses warm sand off-whites for its grounds instead of bright white (AGH-428). The
  dark theme is unchanged.
- `hub web` opens a session much faster on a busy store: a session is folded again only when the clock crosses one
  of its status thresholds, and a project's hub path is found without running its doctor (AGH-429).
- The hub guard denies, instead of asking, a call it would ask about when the session runs in Claude Code's
  `auto` mode, with the same reason and a note, so the agent takes another way; other modes still ask (AGH-430). It
  arrives with `hub sync` after you bump `platform.version`.
- hub web's New session writes its first prompt in the chat's message card (AGH-421): images, PDFs and text files
  pasted, dropped or attached go with it, `/` lists the folder's skills, and the mode and model are pills in the
  card's bar, sized to their value, instead of an Options section. A shake's screenshot sits in the same attachments
  row, and the chat shows the first prompt's images.

### Fixed

- `make playground` selects the web app's Node before it starts the conductor, so the sessions' Stop gate no
  longer fails on an older Node; `make playground-export` maps the Environments and Tickets screens; tests no longer
  depend on the interpreter's stack depth or on GNU make 4 (AGH-431).

## [0.20.0] - 2026-10-22

### Added

- `/implement <ticket>` takes one ticket of a planned feature to a PR through the built-in `implement` workflow
  (`hub workflow run implement`), with no spec, research or plan step; a ticket in no feature is sent to `hub run`
  (`issue-to-pr`) or `/fix`. `/feature`'s Build step now follows `/implement`'s steps once per can-start ticket,
  one ticket at a time, and `/feature <id>` for a ticket of a planned feature points to `/implement <id>`. Arrives
  after you bump `platform.version` and run `hub sync` (AGH-406).
- Feature detail shows plan change requests (AGH-405): a "Waiting for you" banner names each open request and opens
  its ticket's panel at Preflight, Plan carries "v3 waits for you", tickets read "Waiting for you: plan change",
  "Held: plan change pending", a re-run or their local drift, and the panel lists every preflight run, local note and
  discovery, shows the request's evidence, proposal and consequences, and decides it (Approve, or Decline with a
  note) through its run's gate, or, only when the run is gone, through the new
  `POST /features/{project}/{slug}/change-requests/{n}/decision`, which creates the request's decision file once
  and refuses while the run lives. `GET /features/{project}/{slug}/tickets/{ticket}` serves a ticket's records, the detail's
  `change_requests` carry their gate's `approval_id`, the Features list ranks a plan change and a hand-written
  sign-off in Needs you, and every owner wait reads "Waiting for you".
- `hub search QUERY [--kind KIND]… [--hub NAME] [--json] [--db PATH]` searches the hub's `brain/` (not `brain/auto/`)
  and each repo's `docs/` through a local SQLite FTS5 index in the database `hub web` and `hub collect` use, synced
  with the checkout on every search; `hub brain reindex [--hub NAME] [--db PATH]` rebuilds it. Markdown only, at most
  256 KiB, no link followed, no file a secret rule matches; each skipped file is named once (a file that cannot be
  read, on every search). A query with no word (`!!!`) exits 2, and a query that starts with `-` goes after `--`
  (`hub search -- -foo`). The database gains migration 0008; a Python whose SQLite lacks FTS5 can no longer migrate
  it (ADR 0044) (AGH-391).
- `hub mcp` serves the hub's knowledge to Claude Code as a local stdio MCP server (ADR 0044): `search` (the
  `hub search` index, at most 50 results, 10 by default), `read` (one file of `brain/` or a repo's `docs/`, under the
  index's file rules) and `propose` (a hub pull request adding one `brain/_inbox/` note on
  `<prefix>learning-propose-<slug>`, from a temporary clone; needs `gh`). `hub sync` now renders a managed `.mcp.json`
  declaring it: a hub that already has its own `.mcp.json` gets a sync conflict (exit 3); move its servers to your
  user scope (`claude mcp add --scope user`) first. Claude Code asks once to approve the `hub` server. Arrives after
  you bump `platform.version` and run `hub sync` (AGH-392).

### Changed

- Redaction `r1` skips its four `secret` rules on a text with no name word followed by `=` or a JSON key's `:`,
  which no `secret` rule can match: the same rule set with identical results, about three times faster on note-sized
  prose (AGH-391).
- The built-in `sdlc` pack gains the `implement` workflow and its `ticket-pass` (AGH-404): one planned ticket of a
  feature to a PR without redoing spec, research or plan. It writes the context brief, then runs a fresh read-only
  preflight against `origin/<base>` (no checkout, no branch) and appends it to `preflight.json`. On plan drift it
  opens a change request and pauses for the owner (approve, or decline with a note), writes the decision and the
  plan's `A<k>` amendment, and checks the ticket again; an approval the plan moved past since is checked again rather
  than failing. Only once a preflight passed does it make the worktree and branch, write the ticket plan, run the
  review rounds, loop back to preflight on a discovery (at most twice), evaluate the ticket and open the PR on SHIP or
  SHIP-WITH-OWNER-STEPS. Its report lists this run's hub files for your hub PR; it never commits them (a failed run's
  files are left for you to collect with `git status`). A hub that already holds `workflows/sdlc/` runs it from the
  release.
- `hub step pending-decision` reads a decision given in `hub web` after a run was lost, and the next run follows it.
  `hub step preflight` now takes the agent's findings and main's commit (`--findings`, `--commit`, `--input`,
  `--input-text`, `--request`) and fills the run's time, id and plan version itself (it no longer takes `--run`). `hub step change-request`
  takes the run's id only from `AGENT_HUB_RUN_ID`, which a workflow's steps and scripts now get (`--run-id` is gone),
  and `--affected` is one comma-separated value. `hub step verdict` also prints the reply's `discovery`, and
  `ticket-brief` the hub's path, the ticket's repo and main's commit. A fixture's approval stub may name its `approver`.
- An approval another amendment overtook is not applied (A23): `amend-plan` says "change request <n> approved but
  superseded by plan v<k>: not applied", the `implement` run re-checks the ticket in the same pass against the current
  plan, told so (no discovery loop is spent), records it in the preflight run and lists it in its report under
  `superseded`; if plan drift remains, the run ends blocked and the next `/implement` opens a new change request
  (A24). `ticket-brief` reads main's commit once (the preflight reads it, its run records it and the branch
  starts from it: `hub step worktree --commit`, which needs no fetch) and refuses a ticket whose repo `hub.json` lacks; the run takes the
  ticket's repo from `features.json`, not an input. A workflow agent marked `mutates_checkout: false` gets the Read,
  Glob and Grep tools and git's read forms only (no `--output`), and its check compares HEAD too, ignoring the
  upstream lines a fetch moves and `brain/features/`, which parallel runs write.

## [0.19.0] - 2026-10-21

### Added

- The base plugin gains the `/premortem` and `/context-audit` skills (AGH-414). `/premortem` assumes a decision
  already failed and gives its top three causes an early-warning sign and the cheapest experiment that could prove the
  choice wrong. `/context-audit` estimates the always-loaded context of a hub and its repos and ranks the cuts by
  tokens saved. Both only report. They arrive with `hub sync` after you bump `platform.version`.
- The base plugin gains the `security-reviewer` agent and the `/design-fit` skill (AGH-413). `security-reviewer`
  reviews a diff's added lines in a fresh context, runs Semgrep or Bandit when installed, traces each finding from an
  untrusted source to a sink and refutes it before reporting; a scanner that did not run is reported as not run.
  `/design-fit` runs before code: what already exists, where the change belongs, and no abstraction without a consumer
  today, in at most five lines. Neither is started by `/feature` yet. Both arrive with `hub sync` after you bump
  `platform.version`; `models.agents` accepts `security-reviewer`.
- The base plugin gains the `test-writer` agent and the `/property-based-testing` skill (AGH-411). `test-writer`
  writes a task's failing acceptance tests from its ACs and public interfaces, never reading the implementation, at
  most three per AC, and commits them RED; `/feature` does not start it yet (AGH-88 measures it first).
  `/property-based-testing` writes property tests grounded in the code's own claims and classifies each failure.
  Both arrive with `hub sync` after you bump `platform.version`.
- The base plugin gains the `/test-strength` skill (AGH-412): mutation testing on the lines a diff changed only, with
  the repo's own tool and a time budget, each surviving mutant classified as a test gap, an equivalent mutant (proved)
  or unresolved, and redundant tests pointed out, never deleted. It sets no score target. Arrives with `hub sync`
  after you bump `platform.version`.
- `hub validate-output preflight <file>` checks a ticket's `preflight.json` against `agent-hub/preflight/1` and names
  the JSON path of each problem (AGH-402). `hub web` reads a ticket's records (`tickets/<id>/brief.md`,
  `preflight.json`, `plan.md`) and the feature's plan change requests (`change-requests/<n>.md` and their
  `<n>.decision.md`): the ticket flow's Context, Preflight and Implement steps follow them, step states gain `waiting`
  and `stale`, and the API's steps and features carry a `signal` and `waiting_on_owner`. A malformed record turns only
  its own step unknown; the screens that show them land with AGH-405.
- `hub step ticket-brief|preflight|change-request|decide|amend-plan` write a ticket's context brief (a new version per
  run), append a preflight run, open a plan change request, record its decision once and append its `A<k>` amendment
  to `plan.md`, in the hub and never committed (AGH-403). A gate decision whose approver names no person (empty or
  `unknown`) is refused and the run stays paused; `hub workflow approve|reject|respond` refuse when no account name is
  known instead of recording `unknown`, and an approval's output carries its `approver`.
- `hub web` can publish a Studio draft itself (AGH-298, `POST .../skills/drafts/{draft_id}/publish` with
  `{target, confirm_managed}`), and the Studio's Publish now calls it instead of asking Claude to copy the draft:
  Claude only edits the draft, the Studio shows "Publishing…" then "Published." with a link to the item, warns before
  publishing a managed item, and offers Discard for a draft already published. The draft in `.hub-drafts/<id>/` lands on
  the item it edits, or as a new item in the project's plugin, after the item's current content is recorded, and a
  `publish` version names the draft and your identity; the draft is then removed. A skill edit keeps the files the
  draft does not hold (a rename moves the folder), a hook edit replaces that one hook in its file, and a new hook is
  merged into the plugin's `hooks/hooks.json` with its scripts. An invalid draft, a name already taken or a draft
  already published is refused with nothing written; an item `hub.lock` manages needs a confirmation; in the
  container (`make up`) it answers 409 `hub_read_only`. Neither a publish nor a restore spawns a process (no git,
  no doctor check): the change shows in the hub's working tree.

### Changed

- `make playground-export`: a session is credited with the hub files of a Studio Publish through the draft it
  wrote (the `draft_id` a `publish` version names, read from the conductor's item versions), instead of a
  `PUBLISHED <path>` line in Claude's reply, which the server publish no longer gives (AGH-298). A conductor older
  than that leaves those files under "Not made by a playground session".
- `hub web` Features and Feature detail: the golden path shows the feature's own steps, Spec, UX design, Research,
  Plan, Tickets, Build, Acceptance and Shipped, instead of Implement, Review and Evaluate (AGH-325). A brief alone
  keeps Spec in progress; UX design is done when every `ux-*.md` is approved; Plan shows the plan's version; Build
  counts the tickets merged; Acceptance moves only on a whole-feature eval (`acs: all`), reading "Not recorded" with
  the ACs the ticket evals cover until one exists, so a feature with only ticket evals no longer reads Shipped. A
  SHIP-WITH-OWNER-STEPS one reads "Waiting on you: sign off N ACs" until the owner signs off, and the sign-off covers
  exactly the ACs it waits on (a legacy `eval.md` too); it is refused, writing nothing, when one of those ACs has a
  NO-SHIP as its latest eval (named), when the eval is undated or future-dated, or when not every eval was read. With
  no AC listed it keeps waiting until the owner writes the sign-off by hand. The API's `phase` values change to
  match; ADR 0043 records the two levels.
- `hub web` Features list: rows draw the feature steps with the shared step bar ("Build · 6/8"), the Step filter
  offers the eight steps and old `?phase=implement`, `review` and `evaluate` links open Build and Acceptance; the
  Evaluated group is gone, so a feature the evaluator says ship for is listed in In progress until it ships
  (AGH-327).
- `hub web` Feature detail, Tickets tab: Flow and Table are two views of the tickets, toggled ("Flow · Table", kept
  in `?tickets=`), so Start shows once; each card and row draws the ticket's own steps, Context, Preflight,
  Implement, Review, Eval, PR and Merged ("Review · 4/7"), from its review rounds, review record, evals and Linear;
  the flow's columns read "Group 1", "Group 2". The tickets route's rows carry the steps as `flow` (AGH-326).
- `hub web` Feature detail: a ticket panel shows one ticket's seven steps (the current one open), its ACs, blockers
  and sessions beside the Tickets tab (`?ticket=<id>`); a card's title, a table row (`Enter` / `o`, `j` / `k` to
  move) or a header chip opens it, Esc closes it. `v` toggles Flow and Table; at 1280 the table hides Assignee and
  Sessions (AGH-330).
- `hub web` Feature detail: each owner wait has one prompt. The decisions on the whole-feature eval live on the Eval
  tab's callout, which follows the server's rule: an undated acceptance eval asks to evaluate again (the Evaluate
  prompt names the re-run), a future-dated one says when a sign-off becomes possible, reopened ACs offer only "Needs
  more work"; neither undated nor future-dated ranks the feature as needing you. The "Mark owner steps done" banner
  above the tabs is gone: one "Waiting on you" banner points to each prompt, and the Acceptance step opens the
  acceptance eval; each of them moves focus to that eval. The feature detail's `acceptance_eval` gains `owner_wait`,
  with `signable_after` for a future-dated eval (AGH-330).

## [0.18.0] - 2026-10-20

### Fixed

- `hub web` Feature detail: the golden path's Review and Shipped steps read "Partial" once some tickets are
  reviewed or Done in Linear, instead of "Not reached" next to a partial Evaluate (AGH-322).
- `hub web` chat: it opens at its latest message when nothing waits for you, and on the pending card when that card
  sits inside an activity group, instead of near the top (AGH-379).
- Starting a stacked ticket from the Tickets tab creates the blocker's repo's worktree from the blocker's pull request
  branch even when the ticket's own work is in another repo of the hub: the session is given
  `./hub worktree <id> --stack-on <PR url>` instead of being asked to read the branch (AGH-381).
- The guard decides a long quote- or dot-dense Bash command (`echo 'a'a'a…`) in time linear in its length (AGH-302):
  before, its secret-file rule took quadratic time, so a command near or over the blocked-words 1 MiB cap ran past
  the 10 s hook timeout and Claude Code went on with no verdict (no "too large" ask).
- `hub run`'s implementing session and every workflow agent node whose `cwd` is a repo now run under the hub's hooks
  (guard, SessionStart brief, Stop gate, post-edit, event sensor), through a hooks-only `--settings` file,
  `<hub>/.agent-runs/session-settings/<effort>.json`, rebuilt from the hub's `.claude/settings.json` before each
  session (AGH-278). A hub whose `.claude/settings.json` or one of its hook scripts is missing is refused: `hub run`
  exits 1 before reading the issue, dry or live, and such a workflow node fails with kind `config`. The Stop gate now
  runs the repo's `check_fast` inside the session (at most 3 blocks), and a guard `ask` is refused there.
- While blocked words, or a problem with the blocked-word list, are in effect, the guard asks on a tool call whose
  hook input it cannot read (not a JSON object, or nested too deep for the parser) instead of letting it through
  unchecked (AGH-293).

### Added

- Blocked words reach MCP tool calls, WebSearch queries, subagent prompts (Task, Agent) and SendMessage: the guard
  denies a call whose input holds a blocked word in any key or string value, and asks when the input is over 1 MiB or
  50,000 values or its 300 ms budget runs out; only this rule runs on those tools, and the project extension does not
  (AGH-293). Still not checked: tool and MCP server names (AGH-373); `deny_hosts` does not apply to these inputs
  (AGH-372); Skill, TodoWrite, ExitPlanMode and AskUserQuestion (AGH-373); a recorded guard event carries their input
  whole (AGH-371); the guard's stdin has no byte cap (AGH-375).

- `hub web` Feature detail: the Plan tab shows the plan's version line ("Plan v3 · amendments A1, A2", one link per
  amendment to its section of the plan), and the header verdict is the latest whole-feature eval's (`acs: all`, or a
  legacy `eval.md` without scope); a ticket-scoped eval no longer sets it (AGH-323). The feature detail API serves
  `plan` and `acceptance_eval`.
- `hub brief` prints an `## Environments` block (both files: access, `PRODUCTION`, source, credential names, endpoints
  and blocked words, at most 60 lines), and the hooks' fallback brief lists the environments' names and access
  (AGH-286). `hub doctor`'s new `environments.production` rule names each production environment: a warning for
  `write` or `ask` access, info for `read`; turn it off or retune it in `doctor.rules`. Environment and service text
  now refuses line-separator and bidi characters, and a secret-shaped blocked word is refused.
- `hub setup` has an environments step (AGH-289): on a terminal without `--yes` it asks whether to declare your own
  environments, then each one's name, access and whether it is production (no unless you answer `y`), and adds them to
  `hub.local.json` only, checked as `hub env add --local` checks them. An `environments` item lists the declared
  environments, with a `production environment:` sub-line per production one; a hub with none prints no line,
  and a `hub.local.json` that conflicts with `hub.json` makes it missing (exit 1).
- The guard asks before a `hub env` that changes the environments (`add`, `set`, `remove`, `service add|remove`;
  `list` and `show` pass) and before an edit or shell write of `hub.local.json` (AGH-288). The README's guard section
  explains blocked words.
- Base skill `plain-language` (AGH-319): rules for text that people read (chat, PR bodies and replies, tracker
  comments, handoffs, summaries, brain notes), in the reader's language. `AGENTS.md` gains cross-repo rule 6, which
  points to it; `/summarize`, `/handoff`, `/feature` and `/deliver` cite it. To make room for rule 6, workflow step 3
  and the outside-content brain rule are each shortened to one line, with the same meaning. `hub sync` adds the skill
  and its link after you bump `platform.version`.
- `hub worktree --base BRANCH` starts the worktrees from `origin/BRANCH`, and `--stack-on PR_URL` starts only the
  pull request's repo from its head branch (an open pull request of a `hub.json` repo, read with `gh`), the other
  repos from their default branch: a task stacked on a blocker still in review (AGH-381).
- `hub web` Features (AGH-374): an In progress feature that needs you (a warning, or a live session waiting on you)
  leads its group and opens the feature; the sidebar badges Features with how many need you.
- `hub web` Feature detail (AGH-376): each ticket shows the AC meter and a last PR column (from its review record);
  the tickets table drops Scope; the ticket flow card has a status line and two fact rows; an AC opens in the
  Criteria tab and previews its text on hover; evals fold by ticket as a tree aligned with the table, an eval that
  waits on owner steps gets a Waiting on you callout, and the owner settles one eval's owner steps (SHIP or
  NO-SHIP, with a note; `POST …/owner-signoff` takes the eval); an owner-steps eval signed off since reads as SHIP.
- A ticket blocked only by one in review with a pull request reads "Can start on X's branch" and starts, after a
  confirmation, a session stacked on that branch; a session is attributed to the issue its first prompt names
  (AGH-381).
- `hub web` session review (AGH-377): the changed files split into Code, Reviews & specs, Learnings and Scratch tabs,
  markdown opens rendered, only code asks for viewed marks and counts in the totals; the drawer shows whole file
  names, cut in the middle, and its file list resizes. The Code tab reads each repository the session worked in
  with git (the branch against the branch it was started from, every changed file, each file's commits and a
  commit's diff, worktrees the session's calls name), lays out review threads as a conversation, and lists each
  repository's pull request and where it stands. The review is recorded on the session (migration 0007), so it is
  kept after the worktree is gone. New routes: `GET /agent-sessions/{id}/repo-changes` and
  `GET /agent-sessions/{id}/repo-changes/commit`.
- `hub web` chat (AGH-379): a record's open questions are answered by picking an option, as in the chat; URLs, pull
  requests, tickets and review files Claude names become links; the slash menu lists the hub's skills and agents
  (and the session's subagents as `/agent-<name>`) anywhere in the message, with aligned descriptions and a hub
  item's page one click away; a session in a repo or worktree loads the hub's plugins. The requirements analyst
  writes 2 to 4 options under a question whose answer is a choice.
- `hub web` sessions (AGH-380): background agents and commands still running after a turn ends show in the header
  ("Background · N agents"), the live bar, a Background drawer and a closing card, and a task can be stopped
  (`POST /agent-sessions/{id}/tasks/{task_id}/stop`); an idle session waiting on one is not timed out. A session on a
  ticket is named by the ticket (its title once read) and links its feature.
- `hub web` Toolkit and shell (AGH-382): Workflows become a Toolkit tab (`/workflows` redirects); the Toolkit has kind
  tabs, a filter toolbar and a Your drafts card; the sidebar Portfolio is the project overview when a project is in
  scope; Hub config shows one view of the values agents use, with who set each (you, the team, built-in) and
  Change for me.

### Changed

- The guard's `PreToolUse` matcher is now
  `^(Bash|Read|Grep|Glob|Edit|Write|MultiEdit|NotebookEdit|WebFetch|WebSearch|Task|Agent|SendMessage)$|^mcp__`.
  **Run `hub sync` after you bump `platform.version`**: until then your hub keeps the old matcher, the new tools stay
  unchecked, and `hub doctor` reports `hooks.PreToolUse: a base hook group is missing or changed` (AGH-293).

- `hub web --sessions-max 0` (`AGENT_HUB_SESSIONS_MAX=0`) sets no limit on live agent sessions: none is ended or
  refused for the limit. `make playground` starts its conductor that way, instead of 16 sessions (AGH-383,
  ADR 0042).
- Generated hubs: `/feature` tells each implementer to change files with the Edit or Write tool, never by a shell
  script, so the session's review shows each change (AGH-378). `hub sync` brings it after you bump
  `platform.version`.

## [0.17.0] - 2026-10-19

### Added

- `hub doctor` warns with `items.leftovers` about each `.<name>.hub-tmp-<8 hex>` entry an interrupted
  `hub web` Publish or Restore left beside a skill, agent, hook, script or workflow (a skill's stage or old
  folder may hold the only copy of its hidden files); check it, then remove it.
- Declared environments and blocked words (AGH-277): `hub.json` can declare `environments` (an `access` of `read`,
  `write` or `ask`, a `production` flag, credential names, never values) and `repos[].services` with their endpoints,
  and `hub.local.json` a developer's own ones and stricter access; `AGENTS.md` and the session brief list them. The
  guard denies any command, path or listed file that names a `guard.blocked_words` word. `hub env` (`list`, `show`,
  `add`, `set`, `remove`, `service add|remove`) lists and edits them without prompts (`--local` for `hub.local.json`,
  `--json`), checking each write before it happens ([environments.md](docs/design/environments.md)).
- The Toolkit keeps a version history of every skill folder, agent file and hook file, and the Workflows page of every
  hub workflow file (AGH-296): reading the catalog, the Workflows list or an item's detail stores a baseline the first
  time a unit is seen and a new version when its content changed,
  in agent-hub's database (`item_versions`, migration 0005, upgraded on start). A link is versioned once, at its
  target; a built-in workflow, or a unit with a secret match or past the 256 KiB or 200-file bounds, is never
  stored; the hub's files are not touched.
- `hub web` can restore an earlier version of a Toolkit item or a hub workflow (AGH-297,
  `POST .../versions/{version_id}/restore`): the hub's file or skill folder is written back as that version, its
  executable bits included, after the current content is recorded first, and a `restore` version names its source
  and your identity. A unit `hub.lock` manages needs a confirmation, a unit with a secret match on disk is refused,
  and in the container (`make up`) the hubs are read-only, so a restore answers 409 `hub_read_only`. git is never
  run: the change shows in the hub's working tree.
- The Toolkit detail and a hub workflow's page have a History panel (AGH-297): each version with its origin in words
  ("Published", "Restored from <hash>", "Changed outside the app", "First seen"), its author or "Outside the app",
  when and its hash; Compare shows any two versions as a diff, file by file for a skill folder; Restore asks first,
  warns when `hub.lock` manages the file (the next `hub sync` rewrites it) and says how many hooks a hook file's
  restore brings back. A unit with a secret match on disk shows "Not versioned: secret" and cannot be restored.

- The playground work of 2026-10-17/18 (AGH-314): Sessions as an inbox with a summary strip and one action per
  row; the chat's header menu, Events link, live activity bar and Steps drawer, and Changed files on the final result;
  Continue in chat for an ended terminal session; Features grouped by state with search, filters and nicknames kept on
  this machine; on a feature's page the Waiting on you banner and owner sign-off, the Eval history per scope, Approve
  with the spec's open questions, ticket sessions and Run on an AC's check; Workflows as plain rows with a step list
  and New workflow; Settings › Linear with a key kept on this machine and a release sync for a hub on another pin;
  Health's Fix (`hub doctor --fix`, which rewrites every `brain.leak` on the brain side); the Hub config screen and
  `hub.local.json` editing. `agent_sessions` gains three columns (migration 0006, upgraded on start). The app writes
  into a hub only what the CLI would, and never commits there
  ([ADR 0040](docs/adr/0040-hub-web-keeps-local-settings-writes-hub-files-and-runs-checks.md)).

## [0.16.1] - 2026-10-17

### Fixed

- The 0.16.0 release: `v0.16.0` was pushed as a lightweight tag, which the release check rejects, and a tag is never
  moved. 0.16.1 ships the same code under an annotated tag; pin `platform.version` to `0.16.1`, not `0.16.0`.

## [0.16.0] - 2026-10-17

### Added

- `hub-workflow` ships two read-only review skills and a design agent (AGH-274). `/overengineering-review` reads a
  diff, branch, PR or module for abstractions, options, layers and tests with no real consumer today, proves each
  finding with a search and names the smaller shape (`references/patterns.md`). `/ux-review` holds a screen or a UI
  diff to the design system the repo's `AGENTS.md` names, and to standard heuristics and WCAG 2.2
  (`references/checklist.md`). The `ux-designer` agent writes one `ux-<new|change>-<screen>.md` design per screen a
  feature touches, for your approval before the plan; `models.agents` takes `ux-designer`. `./hub sync` adds them
  and links them into `.claude/`; a project skill or agent of the same name is a conflict, so rename yours first.
- Discuss with Claude works on every screen: a screen that names no feature, workflow, skill, agent, hook or note is
  itself the subject, and the first message takes along the screen's text and a screenshot of it (AGH-273).
- A feature's Spec, Research and Plan tabs open on a short human summary of the record (For humans), with the
  record itself one click away (Agent markdown); a summary point opens the record at its section, and the tab says
  when the record changed after its summary was written. The new hub-workflow `/summarize` skill writes
  `brain/features/<slug>/summaries/<record>.md`, and `/feature`, `/research` and `/create-plan` run it whenever a
  record is written or amended (run `hub sync` to get it). The brain note route returns the file's `sha256`
  (AGH-269).
- A feature's acceptance criteria read as sentences: the tab is "Acceptance criteria", every criterion is listed at
  once with its status in words, the evidence in plain words ("4 tests passed", with the commit and date), how many
  of the feature's records cite it and a labelled Discuss button; opening one shows what must be true, how it was
  proven (commit, pull request, result, failed before the change, its eval), the command to check it, and every
  record and section that cites it (AGH-269).
- A feature's Eval tab runs the hub-workflow evaluator: pick the whole feature or one ticket and press Evaluate; a
  session starts in the project's hub folder and the tab follows it (Evaluating, Waiting for you with Answer in chat,
  Finished with a Show link to the new eval, Finished without a new eval) with a link to its chat. The selected eval
  is read in place below the list, kept in `?eval=` (default: the newest), and Discuss follows it (AGH-269).
- Learnings has a search, quick views (All, Ready to decide, Blocked) and compact Project, Claude and Source menus with
  counts, all in the URL. Triage with Claude reviews up to 15 proposals of one project in one session, each the way a
  single review does; a progress strip follows it live and each row and detail shows Claude's recommendation (AGH-272).
- Review a learning with Claude: a session in the hub folder checks the note against `/learn`'s bar and writes its
  verdict, checks, a suggested target and, when needed, a revised body into a draft folder; the learning shows
  them as Claude's recommendation, with Use Claude's revision (it becomes your edit) and Use target. Nothing is
  decided by the agent (AGH-272).
- Discuss offers one-click starters: "Is this worth keeping?" on a proposed learning (Discuss opens on arrival),
  "Is this still true?", "Improve the note" and "Duplicate or overlap?" on a learning or a Brain note (AGH-272).
- Edit a learning's note before accepting it: Edit note opens a Write / Preview editor of the body in place, the edit
  is a draft kept in this browser (it survives a reload; Discard edits asks first; a warning shows when the hub's
  note changed since), and Accept sends it as `note_body`, so the hub PR's one commit moves the note and writes the
  edited body under its kept frontmatter (ADR 0037, AGH-272).
- Feature detail's Tickets tab opens on a live flow of the tickets: the parallel groups left to right, then the
  settled tickets, each card with its Linear status, readiness, AC progress, review and critical path, and the
  feature's epic (a ticket that parents others: the plan's new `parent`, else Linear's parent issue) above it with its
  children's progress. A started ticket reads "In progress", never "Can start now"; Implement counts the tickets in
  progress and ends once every ticket is In Review or Done. The tab rereads Linear every 30 s and the Features list
  its records every 30 s; `hub doctor` checks the plan's `parent` (AGH-268).
- The ticket flow is a graph: an edge from each blocker to the ticket it holds back, cards that lead with id and
  title, and done tickets kept in their step. A feature opens on the tab of its phase, each golden path step opens
  the tab holding its evidence, and the header's ticket chips show their Linear status (AGH-268).
- `GET /api/v1/sessions` takes `issue` (any case). The Tickets table lists each ticket's sessions, the title's scope in
  its own column, and a ticket that can start now has Start: a Claude session in the hub folder that works it with
  `/feature` (AGH-268).
- Sessions has a grid view, the default: each status section shows its sessions as tiles (waiting reason, last
  action, problems, stats, a sparkline until it ends, a red edge when one needs you, a Chat badge when hub web drives
  it), 50 then Load more, optionally grouped `within` repo, run or workflow. The Grid/Table control and the `v` key
  switch views; `view=` in the URL wins over the last choice, kept in the browser (AGH-245).
- Sessions have names: the title Claude Code writes in each transcript (or the one set with `/rename`) is stored as a
  `session.title` event (redacted, 80 characters) and shown as the session's name in Sessions, the live tiles and
  the session header, with issue, workflow, repo and branch below it (ADR 0035, AGH-262). Older sessions get theirs
  when their transcript is read again (`hub collect --transcript FILE`, or the live tail after a restart).
- A session started from hub web takes the title Claude Code gives it at the end of each turn, in place of its first
  prompt; its row in Sessions shows that name on one line (the whole of it on hover), like the other sessions
  (AGH-262).
- `make playground` (ADR 0036, AGH-262): the whole live loop for agent-hub's own web app in one command, then the
  browser open on `http://127.0.0.1:5173/`. A conductor `hub web` on 7420 (a copy of the checkout, uncommitted files
  included, taken at each start) drives the Claude sessions; `make live` serves the checkout's API on 7421,
  restarted on each Python change (`scripts/live_api.py`), and the web app with hot reload on 5173, whose proxy
  sends the agent-session routes to 7420 and the rest to 7421, so a change never ends a session. One address signs
  the browser in (`/__playground/session?token=`); `make playground-stop` stops it all.
- Permission mode `auto` (Claude Code's classifier approves safe actions and blocks risky ones), offered and
  preselected by the dev app's shake and New session, in the served checkout's project and folder. The built app
  keeps `default`, `acceptEdits` and `plan`; `bypassPermissions` and `dontAsk` are still refused (ADR 0036, AGH-262).
- Discuss: a panel on the right holds one Claude conversation per feature, workflow, skill, agent, hook or note on
  screen, started in the hub folder with that artifact as context. A feature opens it on arrival with every record
  of the feature; each acceptance criterion and any selected passage can be pointed at in the conversation
  (AGH-262).
- Studio: create a skill, an agent or a hook with Claude; the session writes a draft under `.hub-drafts/<id>/` and
  the preview shows the catalog card it will be as the files stream. The Skills catalog gets tabs per kind with a
  short explanation of each, kind tiles with 30-day use, a sort, and hooks grouped by lifecycle event (AGH-262).
- A message to an ended local session (hub web stopped, idle timeout, closed, failed) reopens the same session on its
  Claude conversation and plays it (AGH-262).
- `make playground-export [SINCE=<ref>]`: the playground's commits since the last export (a local
  `playground-export/*` tag), as a delivery's input in `.playground/exports/<stamp>/` (ignored by git). Each request
  the owner made is one delivery in `brief.md` and `export.json`: their turns in their own words, the commits, files,
  screens, hub files and uncommitted files it made, with its own patch; the touched screens are captured by
  Playwright from the `HEAD` build on synthetic data. Each export also commits the checkout as it is to a local
  `<prefix>/playground-snapshot/<stamp>` branch, never pushed (AGH-263).
- The chat shows a session's first screenshot again after a reload (the browser keeps the latest 20 in IndexedDB; the
  server still stores no image bytes). A screenshot thumbnail opens it large, and in New session it opens a markup
  editor (arrow, box, ellipse, pen, highlighter, text, crop, colours, undo) whose marks go into the PNG that is sent
  (AGH-266).
- A chat message can carry up to ten images: paste, drop or pick them into the composer, mark them up, and they go
  to Claude before the text; the record keeps a marker per image, never its bytes. A message's text may be up to
  1 MiB by default (`--message-max-bytes` up to 4 MiB). The composer's mode and model are compact pills (AGH-266).
- Knowledge › Brain and Knowledge › Skills, with All projects in scope, list the projects in a table that says what
  each holds before you open it: Brain shows the current focus and counts notes, features, decisions, learnings and
  the inbox to triage; Skills counts skills, agents and hooks, those used in 30 days and those with problems. A
  project's Brain and Skills pages get a breadcrumb and a purpose line, the scope switcher shows the page's project,
  and the Brain tree groups Start here, Folders (with note counts) and the unreviewed inbox, with a note filter (`/`)
  (AGH-270).
- Edit an existing skill, agent or hook with Claude: its detail page has Edit with Claude beside Discuss, which opens
  the Studio on an edit draft (the open one when there is one). Claude changes a copy in `.hub-drafts/<id>/`, the
  preview shows the diff against the current version, and Publish writes it over the item; nothing is committed
  (AGH-271).

### Changed

- Session detail reads a session's events 1,000 at a time (`GET /sessions/{id}/events` takes `limit` up to 1,000;
  the default stays 200) and starts reading them alongside the session, so a 5,000-event session is complete in
  about half the time (AGH-275).
- The chat folds what Claude does between two messages, its calls and the thoughts between them, into one line
  ("Ran 3 commands, read 2 files, thought 12 s", or the call it is on while it works, and how many failed). The line
  opens the steps in an Activity drawer over the right of the page; a permission card stays under the line. The
  session page's "What went wrong" folds the problems the agent or you already dealt with into one line, "Nothing
  needs you · …", behind "Show N handled" (AGH-265).
- The chat's header shows the files Claude changed as a chip (files, lines added and removed, how many wait for
  review); it opens a Changed files drawer listing them by folder, like source control, each opening alone with
  every change to it as a diff and a Viewed mark kept per session in the browser. Each turn that edited files shows
  them in a card under its activity line. Both drawers resize from their left edge, by mouse or keyboard, or widen
  to the page (AGH-265).
- A file change in the chat's review and activity panel shows the file's real line numbers (git's two gutters,
  kept in view while the code scrolls sideways) once Claude reports the change: the driver stores it as the
  `tool.result` record's `diff`. A long file's changes keep their height and scroll whole (AGH-265).
- In the chat's review, + beside a changed line (Shift+click for a range) comments on it, like on a pull request:
  the comment is a message to the session's own Claude, anchored to the file and lines with the code, so it stays in
  the log and comes back after a reload. Each thread shows under its line with Claude's answers and your replies,
  waits for Claude, and can be resolved; in the chat a review comment reads as one, linking back to its file
  (AGH-265).
- Knowledge › Skills is now Toolkit (its tabs stay Skills, Agents and Hooks), and agents come first. A skill, agent or
  hook detail reads at a glance: a lean header (how to use it, state, health), Steps and Text first, an About rail
  (source, `hub.lock`, tools, context cost, relations), diagnostics only when there are findings. Steps carry the
  type they declare and a plain summary, and only declared gates show as gates (AGH-271).
- The Skills catalog stays on the design system (neutral kind badges, type on the scale, no dashed outline on the
  managed tag and New link, full text on hover when truncated) and lays out at every width: tiles four across or two
  by two, hook rows aligned per event (AGH-271).
- The sidebar is grouped by task: Portfolio, then Work (Sessions, Workflow runs, Workflows, Features), then
  Knowledge (Learnings, Brain and Skills as items of their own), with Health and Settings pinned to the footer
  (AGH-273).
- The project overview is written for product people: what needs you and this week's numbers first, plain section
  names, the agents' tickets as one list with their step progress instead of seven mostly empty columns, recent work
  without turns and errors, and repositories, checks, doctor findings and hub configuration folded into a collapsed
  "Setup and health" section (AGH-273).
- Learnings lists the proposals that can be decided first and the blocked ones after them, each naming why
  ("{r} ready · {b} blocked"); a missing note explains itself and the detail says "Cannot be decided here" in a
  banner. Titles drop an agent's "Proposal:" prefix and wrap to two lines, the detail shows the note's frontmatter
  (type, repos, last verified, provenance), and the status is in the URL (`?status=`), so Back undoes it (AGH-272).
- The Features list reads at a glance: who needs to act ("Waiting for you"), the step position and only the step's own
  progress in the golden path, header hints instead of a footnote, fixed column widths, the extra issues in a
  popover, the verdict's scope under its badge, and shipped features last (AGH-268).
- The Live sessions screen is retired: Sessions is the one sessions screen and its sidebar entry carries the live
  count. A `/live` bookmark opens the Sessions grid (its `group=` becomes `within=`), and so does `g l`. Sessions
  announces new waiting and ended sessions to screen readers at most every 15 s, and its empty state shows how to
  start `claude` (AGH-246).
- Confirmation dialogs (Delete this session, Remove hub) close with Escape, the X or a press on the backdrop, keep
  Tab inside, start on Cancel and give focus back to the button that opened them. Remove hub's stays open while the
  removal runs, and Ctrl K, ? and the other shortcuts open nothing over a dialog (AGH-248).
- `hub web` highlights completed code blocks in the chat, notes and plans (about a dozen languages, lazily loaded,
  design-token colours in both themes) with `lowlight`; a block still streaming or over 2,000 lines or 64 KiB stays
  plain, and agent output stays inert (ADR 0034, AGH-252, AC-234.31).
- At the live-sessions limit, a new session no longer gets a 429 while some are only idle: the one idle the longest
  ends `idle_timeout` and a message reopens it in place. Only busy sessions (running, or waiting on an answer) fill
  the limit now (AGH-263).
- The shake is lighter (3 reversals of 25 px within 700 ms) and captures only the visible screen, so a long page
  such as a chat opens New session at once. Under `make dev` or `make live` it starts in the project and folder of
  the served checkout, whatever the scope (AGH-262).
- A driven session's row in Sessions reads its first prompt until Claude Code's title reaches its label (AGH-262).
- A shake opens New session on every screen, Settings and "All projects" included: with no project in the route
  or the scope, it starts in the first registered project, as Sessions' New session does. It still does nothing
  when no project is registered (AGH-262).
- The chat's permission card is easier to read and answer: it says what the call is for, wraps the command as a
  terminal line, names the Always allow rule on one line and shows the A / D keys only while it has focus. Questions
  are radio or checkbox rows with Claude's descriptions in view, a Recommended tag, an Other field in place and a
  neutral Skip question; several questions go one page at a time with numbered steps; an answered question keeps
  each answer, and its outcome reads Answered, Skipped, Plan approved or Kept planning (AGH-264).

### Removed

- The Approvals screen and its sidebar entry and `g a` shortcut: a workflow gate is answered in its run's page, any
  other approval in its session, and Needs you, activity and search hits link there (AGH-273).

### Fixed

- A session started from hub web takes Claude Code's title during its first turn (checked every 5 s until it has
  one) and when it ends, so a session stopped during its first turn (a hub web restart) no longer keeps its first
  prompt as its name for good; the first sweep after a restart names the sessions that ended unnamed (AGH-267).
- Accept and Reject on a learning work for a note `/learn` wrote in the hub checkout and nobody pushed: the pull
  request adds it from the checkout, which is only read (ADR 0037, AGH-272).
- A hub whose `origin` is an ssh host alias `github.com-<account>` counts as on GitHub, so its learning actions are
  on (ADR 0037, AGH-272).
- `make dev` on macOS no longer shows a blank page: the chat's model module `transcript.ts` is now `model.ts`, so
  `./Transcript` no longer resolves to it on a case-insensitive file system (AGH-262).
- New session is short: Where (the project, then the working folder last used for it) and the Prompt, which has
  focus; Mode and Model wait under Options with a one-line summary, Ctrl+Enter or Cmd+Enter starts, and a disabled
  Start says why. The "Start sessions in" select left the Sessions header, and the dialog's "Start from" picker of
  past sessions is gone; fork returns with AGH-249 (AGH-248).
- Resume and fork are back: an ended or failed driven session's row and tile in Sessions carry a Resume link to its
  chat, where a message resumes it in place, and Fork… in the chat opens New session on its folder, mode and model
  (Ask before edits for an auto session outside the playground) to start a new conversation from it (AGH-249,
  AC-234.15).

## [0.15.0] - 2026-10-16

### Added

- README: a Workflows section, and the banner no longer says the control plane is read-only. USING.md points to
  it. The web smoke starts a workflow run, approves its gate and cancels it against an installed `hub web`
  (AGH-233, AC-213.20).
- `hub web` can start a Claude session from any project screen by shaking the mouse, with a screenshot of the
  screen: a "Shake to start a session" setting (off by default) opens New session with the prompt focused and an
  "Attach a screenshot" checkbox; `POST /api/v1/agent-sessions` takes an optional PNG `screenshot` (at most
  3,932,160 bytes decoded, 8 MiB body on that route only) sent to `claude` as an image block with the first prompt;
  the stored conversation keeps only an `attachments` marker. Under `make dev` it preselects the served checkout and
  Accept edits, so Claude's edits show through Vite's live reload (AGH-260).
- Workflow runs start from hub web: "Start run" (replacing the P4 placeholder) picks a workflow and fills a form built
  from its `inputs:`, starts it live (a dry run belongs to the CLI; issue-to-pr starts from `hub run`) and opens the
  new run. Run detail offers Cancel, Resume and Abandon on an engine run, each after a confirmation; issue-to-pr runs
  keep their P4 retry (AGH-233).
- Approvals and Run detail decide a workflow run's open gate: one button per declared decision or option (labels
  from the workflow), a dialog for the reason or response where the gate takes one, and the run resumes on the
  server; Run detail lists the running run's open gates and shows the card in the waiting node's panel. Human gates
  outside a workflow run keep their Phase 4 placeholders (AGH-231).
- `hub web` can decide a paused workflow run's gate: `GET /api/v1/approvals/{id}/gate` shows its decisions or options
  (with labels) and whether it takes a text, and `POST /api/v1/approvals/{id}/decision` (a strict write that needs
  the launch cookie) records the answer through the new hidden `hub workflow decide RUN --gate ID` (text on stdin,
  no resume, `gate.result` where `web`), then resumes the run detached (AGH-231).
- `hub web` can start, cancel, resume and abandon workflow runs: `POST /api/v1/workflow-runs` and
  `/workflow-runs/{run_id}/cancel|resume|abandon` run `hub workflow run --live` as a detached child (no
  `LINEAR_API_KEY`, a pid file under `.agent-runs/web/`), keep one live run per issue across starts and resumes,
  refuse `issue-to-pr`, and are strict writes that need the launch cookie. A run's events now carry its `issue` input
  when it is a tracker key (AGH-232).
- `hub workflow list` and `hub workflow validate [NAME]` load and plan the hub's `workflows/<pack>/` files (YAML through
  the strict loader, or JSON), then the built-ins, against the graph workflow format (ADR 0032): unknown keys, unknown
  or non-upstream node references, argv references that are not a whole element, cycles and a bad
  `returns`/`outcome_field` are reported as `<file>:<line>: <key>: <message>`, exit 1 (AGH-218).
- `hub workflow test [NAME]` dry-runs each pack's `fixtures/*.yaml` through the workflow engine with stubbed node
  results, in memory (no child, network, tracker write or event), and checks `expect` (status, outcome) and the exact
  `failed` and `reached` sets; a reached node without a stub fails its fixture, and any failure exits 1.
  `--stubs-init` writes a passing skeleton fixture for NAME without overwriting a file (AGH-222).
- Workflow `approval` and `wait` nodes. An approval (`message`, `decisions`, `capture_response`) or a wait (`duration`
  up to 7 days, an `until` instant, or `attention` answered with text or one of `options`) pauses the run: `hub
  workflow run` prints `run <id>: paused at <node>` and records a `gate.request` (an approval or attention wait shows
  in Approvals). `--resume RUN` takes the same gate up again and goes on once it has its decision or its time. The
  output (`{decision}`, `{at}`, `{text}`, `{choice, text}`) is readable from `when:`; rejecting the default decisions
  cancels the run unless a `when:` reads the decision. An `until` is at most 7 days ahead; a timed wait ends on a
  resume past its time. `hub workflow test` stubs gates with `{decision, text}`, `{text}`, `{choice}` or `{}`; without
  a stub the run pauses (`expect.status: paused`). A gate in a `loop_group` body pauses its iteration, and the resume
  goes on in it (rework: reject, fix, approve); two gates with no order between them are a load error (AGH-230).
- `hub workflow approve|reject|respond RUN [NODE] [TEXT]` decide a paused run's open gate (`respond` takes
  `--choice` for a declared decision or option) and resume the run. One decision per gate: a second, a gate that is
  not open or an answer the gate does not take is refused. The text stays in the run's record; the event database
  gets a `control_plane` `gate.result`, so Approvals shows the gate decided. A workflow gate closed without a decision
  (run abandoned, gate skipped or failed on resume) shows declined, and its "How to decide" names these commands
  (AGH-230).
- `hub workflow run NAME --input name=value` prints the nodes a run would start; with `--live` it runs them: agent
  nodes as `claude -p` in the hub with its settings and plugin, shell and script nodes as programs without a shell,
  each child with a scoped environment (none gets `LINEAR_API_KEY`). The run is recorded under
  `.agent-runs/workflows/<run>/` with a snapshot of its document, prompts and scripts, and its events go to the
  event database. `--resume RUN` continues a failed run on its snapshot, reusing what completed; `--abandon RUN` ends
  it cancelled. It makes no tracker write (AGH-221).
- Workflow runs read any workflow engine run: steps keep their node ids (`a__b` inside an include) with `skipped`,
  `failure_kind` and `skip_cause`; a run has `status`, `outcome`, `revision` and `content_hash`, and its latest
  `run.end` decides how a resumed run ended. `GET /api/v1/workflow-runs` filters by `workflow` and `failure_kind`;
  `hub run` runs read as before (AGH-225).
- `GET /api/v1/workflows` lists each project's workflows (source `hub` or `builtin`) and the files that do not load;
  `GET /api/v1/workflows/{project}/{name}` gives a workflow's document and its layers (AGH-225).
- `hub web` has a Workflows page (sidebar group Improve): each workflow with its source (hub or built-in), the files
  that do not load, and a workflow's graph by layers (a column per layer, arrows for `depends_on`, a list view, a
  keyboard-reachable node panel) with its document, read-only (AGH-226).
- `hub web` Run detail shows an engine run as its workflow's graph: each node with its state, attempt, skip cause and
  failure kind, and a side panel (reason, sessions, loop body steps); issue-to-pr runs keep their stage pipeline. The
  Runs list gains Workflow and Failure kind facets (AGH-226).
- `hub step worktree|verdict|commits|pr|report` run `hub run`'s stages one at a time and print one JSON object each (the
  worktree and the repo's target, the session's verdict, the branch's commits, the PR's url, the delivery), for the issue-to-pr
  workflow's `hub step` nodes. Only the fetch, the push and `gh` get the GitHub tokens; none reads or writes the
  tracker (AGH-223).
- `GET /api/v1/sessions` and `GET /api/v1/sessions/{session_id}` carry the Live tile fields (`waiting_reason`,
  `last_action`, `last_tool`, `needs_you_problem`, `failing_notice`, and `sparkline_60s` until the session ends), derived
  by the same code as the Live tiles, so a sessions list can show what Live shows (AGH-236).
- `GET /api/v1/agent-sessions` and `GET /api/v1/agent-sessions/{id}` carry `observed_session_id`, the observed
  session's id once its twin has been observed, else `null`, so a list can show a driven session once (AGH-236).
- The built-in `issue-to-pr` workflow (inputs `issue`, `repo`, `issue_text`) takes one issue to a PR as `hub run` does:
  `hub step worktree`, one implementing session in the worktree with `hub run`'s prompt, `hub step verdict`,
  `hub step commits`, the repo's `check`, `hub step pr`, then `hub step report`, whose `delivery` is the run's outcome;
  no node retries. Its fixtures (delivered, no commit, blocked, dirty tree, error, gate failure, PR failure) run in
  `hub workflow test`. Agent and loop nodes take an optional `cwd`, a reference allowed, inside the hub or a configured
  repo; shell and script nodes take an optional `stdin`, a literal or one whole reference written to the child (at
  most 1 MiB, as an agent's reply, `hub run`'s session cap), which carries the reply to `hub step verdict`; the dry
  run shows it (AGH-223).
- `hub workflow run issue-to-pr --live --input issue=ISSUE --input repo=REPO` gives what `hub run ISSUE --repo REPO --live`
  gives: it reads the issue (filling `issue_text`), writes the same `.agent-runs` records and events, makes ADR 0030's
  tracker writes from the run's delivery and exits 0 (delivered, no changes), 3 (blocked) or 1 (failed); its runs
  cannot be resumed or abandoned (exit 2) (AGH-223).
- A workflow node of type `include` copies in another workflow of the same pack at load: its nodes become
  `<include id>__<id>`, `with:` fills its `inputs`, the include's `depends_on`/`when`/`trigger_rule` go to the block's
  roots, and `$<include>.output` reads its `returns` node (or its single sink); at most 3 levels and 512 nodes, no
  cycles. A block's prompt files read its own inputs and nodes. Fixtures stub the namespaced ids (AGH-228).
- A `loop_group` node repeats a body of nodes until its `until_when` holds or its `until_bash` exits 0, at most
  `max_iterations` times; body steps are recorded as `<group>__<id>`, `$LOOP_PREV.<id>.output` reads the previous
  iteration, and `$<group>.output.<id>` reads the last one (AGH-228).
- The workflow engine runs a layer's nodes concurrently (at most 4 attempts at once in a run), each recorded as it
  ends; Ctrl-C stops the running children. A `mutates_checkout: false` node never shares a layer with one that may change the checkout, and fails
  `config` when its attempt changes `git status` (AGH-228).
- `hub init` and `hub sync` seed the built-in `issue-to-pr` pack into the hub once, byte for byte as shipped
  (`workflows/issue-to-pr/`: the workflow, its prompt and its fixtures), as a whole: never into a hub whose `hub.lock`
  already lists the pack or whose folder holds files of its own, so a later release never adds a file to the hub's
  pack. The hub then owns its copy, which `hub run` and `hub workflow` read instead of the built-in; delete
  `workflows/issue-to-pr/` to follow the built-in again (AGH-227).
- `hub doctor` rule `workflows.valid` (error): every workflow of the hub's `workflows/` and the built-ins loads and
  plans, as `hub workflow validate` checks them, one finding per problem at its file and line (AGH-227).
- Built-in pack `sdlc`, seeded into hubs next to `issue-to-pr`: `review` runs the spec and quality lenses side by
  side (the pack's own reviewer prompts; a lens whose attempt changes the checkout's git status fails), each replying
  with the review JSON `hub validate-output review` checks, then a verdict (PASS only when both pass, the run's
  outcome); `deliver` takes an issue (`issue`, `repo`, `issue_text`) through up to three rounds of implement, its
  verdict (a blocked session ends the rounds), the repo's check and that review, each round reading the last one's
  check and findings within 32 KiB, then the commits, the PR and the delivery as `issue-to-pr` makes them, with no
  tracker read or write. A loop group's body agent with `context: fresh` starts afresh each iteration. `hub workflow
  test` takes several names, and a dry `hub workflow run` lists a loop group's body under it (AGH-229).

### Changed

- The chat of a session `hub web` drives is one fixed-height column: the header (title, status, cost, actions) and the
  composer stay on screen and only the transcript scrolls. It opens at the latest message, or at the oldest permission
  still waiting, follows the reply while you are at the bottom, stops when you scroll up, and offers "Jump to latest ·
  N new" (or End); Send brings you back to the bottom (AGH-237).
- The chat streams smoothly: replies render once per frame with a caret, long transcripts open fast, a "Claude is
  working · <tool>" row shows while a turn runs, Stop works while a permission waits, Esc in the empty composer stops
  the turn, and "Turn interrupted" follows its result (AGH-238).
- `hub run --live` now runs the `issue-to-pr` workflow through the workflow engine, with its options, records, events,
  tracker writes and exit codes unchanged: a hub's own `workflows/<pack>/issue-to-pr.yaml` replaces the built-in (it
  must load, else exit 1, and declare the inputs `issue`, `repo`, `issue_text`, plus `start` for `--from verify`, else
  exit 2) and is read from a copy taken at the start. `--model`, `--effort`, `--max-turns` and `--budget`, when typed,
  win over its `implement` node's own model and limits (the built-in's are `hub run`'s defaults). A failed stage's `failed`
  record and its `step.end` event now carry the failure kind (`failure_kind`, e.g. `exec_failed`, `timeout`). The dry
  run is unchanged. The built-in `issue-to-pr` gains the input `start` (`verify` skips the session), runs its `hub step`
  nodes in process as `hub run` does, and keeps the gate output's last line break (AGH-224).
- The chat composer grows with its text up to 40% of the window, keeps an unsent draft per session in the browser
  (restored after a reload), has focus on open unless a permission waits, ignores Enter while an IME composes (and on
  touch screens Enter is a new line); a message shows "Sending…" at once, and "Queued: Claude reads it after this
  turn" when sent during a running turn (AGH-239).
- Chat tool cards read running, waiting for you, done, error or denied (icon and text), with a call's permission card
  right under it; output over 10,000 characters is cut with "Show all (N characters)", consecutive calls group as
  "Explored · 3 Read, 2 Grep" (open while one waits for you or failed), and thinking reads "Thought for N s" (AGH-240).
- Chat messages show when they were written ("3 min ago", the full date and time on hover) and a Copy button for
  their raw Markdown, on hover or focus (always on touch screens); Markdown code blocks show their language and a Copy
  button, and wide tables scroll sideways in their own region (AGH-241).
- A hub's `make check` also runs `./hub workflow test`, the workflow packs' fixtures, after `hub doctor` and before the
  hub's own tests (AGH-227).
- The chat is complete for the keyboard and screen readers: `/` at the start of a message lists the session's slash
  commands and skills (filter as you type, arrows, Enter or Tab inserts, Esc closes; Enter never sends while it is
  open, and a live region announces how many commands match); Ctrl/Cmd+Alt+Enter allows and Ctrl/Cmd+Alt+Backspace
  denies the oldest waiting tool permission (not on a key repeat, mid-composition or under a dialog), `a` / `d`
  answer a focused tool card (`g a` still goes to Approvals and never allows), plain Alt+Enter still sends, Shift+Esc focuses the composer, ArrowUp in an empty composer recalls your last prompt, and a new
  permission card never takes focus from a composer holding text; the shortcut sheet has a Chat group, and the chat
  has no serious axe violation in any state (AGH-242).
- Sessions groups its table into Waiting, Live, Idle and Ended or failed sections, each with its own count, table
  and "Load more", and one shared sort applied within each section; a header button collapses a section (remembered
  in this browser), empty sections are hidden, a section past 100 rows scrolls in its own window, a status facet
  shows only its section, and the period now filters only Ended or failed (the count line says so), so a running
  session older than the period still shows (AGH-243).
- Sessions' status sections refresh live as sessions change (at most every 2 s), without moving your scroll position
  or losing the focused row when it moves to another section (AGH-243).
- Sessions lists the sessions hub web drives in its status sections: one with an observed twin shows once, as that
  row with a "Chat" badge, and opens its chat (in Waiting while it waits on a permission); one without a twin shows in
  the section of its status with the fields it has. "New session" moves to the page header, the "Driven from hub web"
  list is gone, and the cloud guidance is a collapsed "Cloud sessions" below the sections (AGH-244).

### Fixed

- Releases are annotated tags again. The tags `v0.9.0` to `v0.14.0` were pushed as lightweight tags, so `release.yml`
  refused each one (red runs nobody acted on), and a stray `v.0.14.0` tag points at the `v0.14.0` commit; `release.yml`
  refused it for its form. Tags are never moved or deleted, so all of them stay, and `v.0.14.0` is not a release: do not
  pin it. This patch release is the first annotated tag since `v0.8.0`; nothing changes for a hub that pins an older
  version. A new e2e test runs the workflow's annotation step with real git and proves a lightweight tag is refused
  (AGH-216).

## [0.14.0] - 2026-10-14

### Added

- Read-only agents are held when they change a checkout. An agent whose frontmatter says `mutates_checkout: false` (the
  base researcher, spec-reviewer and quality-reviewer; any hub or project agent may add the key) is checked by a new
  hook, `plugin/hub-workflow/hooks/readonly_gate.py`, on SubagentStart and SubagentStop: the repos of `hub.json`, the
  hub (not `brain/`) and their task worktrees are snapshotted at the start and compared at the stop. A change the
  agent's own file tools made, or any change when nothing else ran meanwhile, holds its stop once with the paths and its
  Bash commands; a change something else may have made is reported to the main session, never blocked. Outcomes go to a
  local record, `$TMPDIR/hub-readonly-<session>.jsonl` (paths only), and nothing is sent yet (AGH-159). The gate fails
  open with a `not checked` note. Run `./hub sync` after the bump: it adds the hook and rewrites `hooks.json`,
  `.claude/settings.json` and the three agents (AGH-141).
- Drive Claude Code sessions from `hub web`: "New session" on the Sessions screen starts your own `claude` in the hub,
  a repo or a worktree, with the hub's CLAUDE.md, hooks (the guard still applies), skills and agents; the chat sends
  messages, answers permission prompts, interrupts, changes mode and model, resumes and forks. Install with the
  `sessions` extra (`agent-hub[sessions]`, the Claude Agent SDK). `hub web` now prints
  `http://127.0.0.1:<port>/?token=…`: open it once per browser, the token becomes the cookie the new
  `/api/v1/agent-sessions` routes need (every other route is unchanged); `--open` opens it, and the session limits are
  options with `AGENT_HUB_*` variables. These sessions' conversations are stored, redacted, in the `hub web` database
  for 30 days after they end. Off in the Docker image. No `hub.json` change and no `hub sync` needed (ADR 0031,
  AGH-165).
- `hub validate-output review|eval FILE` checks one agent JSON output, a reviewer's
  `reviews/<ticket>/<reviewer>-r<N>.json` or the evaluator's `evals/<delivery>.json` (with its sibling `.md` and the
  feature's `features.json`), against its versioned schema and cross-field rules: exit 0 `<file>: valid`, exit 1 with
  one line per problem (the first 200, then the total), exit 2 on a usage error. Links are never followed and no
  `hub.json` is needed. `hub sync` now ships the two JSON Schemas to `plugin/hub-workflow/schemas/review.v1.json` and
  `eval.v1.json` (managed, run `hub sync` after the bump) (AGH-139).
- `hub doctor` (`features.tracker`) warns on a feature's agent outputs, `evals/*.json` and `reviews/<ticket>/*.json`:
  one without its `.md` record, or one that fails validation, with its problem count, its first problem and the
  `./hub validate-output` command that lists them all. Warnings only; one validation budget per run, and an info line counts the outputs it skipped (AGH-139).
- Skills tab in `hub web` (`/projects/:project/skills`): every skill, agent and hook of the hub with what it does, a
  copyable invocation, origin (managed by `hub sync`, project-owned or local) and invocation mode, the frontmatter, the
  rendered text with a table of contents and a Raw view, the steps derived from the text, uses and used-by links,
  bundled files by role, diagnostics, an approximate context cost and 30-day usage counts from the collected events.
  Read-only and bounded; links are never followed. New routes `GET /api/v1/projects/{project}/skills` and below
  (AGH-164).
- `hub.json` takes an optional `models` key: `tiers` maps `small`, `medium` and `large` to model names, and `agents`
  moves a plugin agent to another tier, e.g. `{"tiers": {"large": "claude-opus-4-1"}, "agents": {"researcher":
  "large"}}`. `./hub sync` renders each agent's `model:` from it, and `hub run` takes its default model from `medium`
  (`--model` still wins). Without the key nothing changes (AGH-180).
- `hub.json` takes `guard.readable_env_files` and `guard.secret_env_files`: env file names (`.env.<suffix>`) the guard
  lets agents read, e.g. `[".env.local"]`, or always denies, e.g. `[".env.staging"]`. `.env` itself, paths and key
  files are rejected, and a name cannot be in both lists. A `$HUB_CONFIG` file can add secret names but never release
  one. `hub doctor` (`secrets.config`) lists both as infos. Run `./hub sync` after bumping `platform.version` to get
  the new guard. Without the keys nothing changes (AGH-210).

### Changed

- The `spec-reviewer` and `quality-reviewer` agents speak one vocabulary: `PASS` or `FAIL`, findings `blocking` or
  `minor`, `PASS` only when no finding is `blocking` (`APPROVE`/`CHANGES` and `blocker`/`should-fix`/`nit` are gone).
  Given the ticket, task, round and commit, each ends its reply with one JSON block, a review output
  (`agent-hub/review/1`); both stay read-only. `/fix`, `/refactor` and `/review` read the new words. `hub sync` rewrites
  five managed files (the two agents and the three skills): run `hub sync` after the bump (AGH-139).
- `/feature` acts only on validated outputs. Step 7 saves each reviewer's JSON to
  `reviews/<ticket>/<reviewer>-r<N>.json`, runs `./hub validate-output review`, re-asks once with every printed line
  and stops on a second failure; a ticket is `approved` only when the latest round of both reviewers is a validated
  `PASS`. The evaluator writes and validates `evals/<delivery>.json` beside its `.md`; step 8 re-dispatches it once
  (a new `-rN` pair) when that file is missing or invalid, and ships only on a validated `SHIP`. `hub sync` rewrites
  `agents/evaluator.md` and `skills/feature/SKILL.md`: run `hub sync` after the bump (AGH-139).
- `hub run` no longer reports a run that ended with no commit, or whose session stopped to ask a human, as a failure.
  No commit: a `Run <id> ended with no changes at <STAGE>: …` comment, no label, exit 0. Stopped: the blocked label, a
  `Run <id> stopped at <STAGE> and needs a human. The session asked: …` comment, exit 3. A failure still adds
  `tracker.failed_label` and exits 1. A run that did not fail, and `hub ship`, remove the failed and blocked labels the
  issue carries. When you bump `platform.version`, update scripts that read `hub run`'s exit code: 0 now includes "no
  changes" and 3 is new (ADR 0030, AGH-178).
- `hub run` refuses, dry or live, an issue whose description lacks one of the six input-brief headings (Problem, Why,
  Why now, Outcome, Invariants, Acceptance criteria), naming them, before it creates anything; `/feature` gains step 0
  Brief, which drafts the missing sections with you. When you bump `platform.version`, add the headings to the issues
  you run (ADR 0026, AGH-138).

### Added

- Optional `tracker.blocked_label` in `hub.json`: the label a blocked `hub run` adds. Absent, it is
  `tracker.failed_label`; create the label in the tracker before you set it (ADR 0030, AGH-178).

## [0.13.0] - 2026-10-13

### Added

- Feature Tickets tab in `hub web`: each ticket with its Linear status, assignee and link, the parallel groups
  (layers), a recommended order, what blocks each ticket (from the plan's `blocked_by` and Linear's relations), cycles,
  outside blockers and the critical path. `hub web` reads Linear server-side and read-only when `LINEAR_API_KEY` is
  set (cached 60 s; ADR 0025); without it the tab shows the plan from `features.json` with a notice. New route
  `GET /api/v1/features/{project}/{slug}/tickets` (AGH-136).
- Feature records: `features.json` gains `tickets` (with `blocked_by`) and a `ticket` per AC; the evaluator writes
  one `evals/<delivery>.md` per delivery instead of overwriting `eval.md`; reviews are recorded in
  `reviews/<ticket>.md`; approved specs change only through an Amendments section. `hub doctor` checks them
  (AGH-136).

### Changed

- The golden path reflects the whole feature: Evaluate is done only when the latest evals cover every AC, Review
  only when every ticket is reviewed (Linear `completed` or an approved review record), Implement counts tickets and
  ACs; a canceled ticket no longer blocks. Run `hub sync` after bumping `platform.version` to get the updated
  planner, evaluator, requirements-analyst and `/feature` templates (AGH-136).

## [0.12.0] - 2026-10-13

### Added

- `hub run` keeps the run's status apart from what it delivered: a session that left no commit (`no_changes`) or
  stopped to ask for a human (`blocked`) records `not_delivered` instead of `failed`, and `reported` names the
  `outcome`. The control plane shows those runs as "No changes" or "Blocked" (not failed), with the reason, the
  workflow-run API adds `delivery` and `delivery_reason`, and `retro_metrics.py` counts them apart. The tracker
  still gets the failed label for them, and the command still exits 1 (AGH-140).
- Apache License 2.0 (`LICENSE`, `NOTICE`, and `license` in every package), `SECURITY.md`, this changelog, a Renovate
  configuration, and `llms.txt` / `llms-full.txt` for AI agents, generated from the docs and checked by
  `make check-fast` (AGH-137).

### Changed

- The generated hub-workflow asks for the minimum: `/feature` states a minimum-sufficient rule that the
  requirements-analyst, architect, implement step and both reviewers cite; *bounded* is the default size and a path
  under `guard.ask_before_edit` alone no longer makes a feature *architectural*; hostile-input scale, bounds and budget
  checks apply only to code that parses untrusted or unbounded input; reviewers flag what is extra and the main session
  weighs their findings. Bump `platform.version` and run `./hub sync` (AGH-147).

### Fixed

- A feature's tracker issue ids now reach `features.json` → `linear`, where `hub web` reads them: `/feature` step 4
  writes the ids of the issues it creates there and runs `./hub doctor --only features.tracker`, and the planner
  writes `"linear": []`. `features.tracker` warns on a feature folder with `issues.md` but no tracker id in
  `features.json` or in the spec's frontmatter. After `./hub sync`, fill `linear` for existing features; the warning
  names any left (AGH-143).

## [0.11.0] - 2026-10-13

### Added

- Control plane: readable sessions, problems, learning accept and reject through hub PRs, the Brain browser and
  feature records (AGH-201).

### Changed

- Generated `.claude/settings.json` leaves `terraform` and `aws` to the guard's infra rules instead of denying them
  outright (AGH-45).

## [0.10.0] - 2026-10-12

### Added

- The guard classifies infra commands by environment (`guard.infra`: allow and prod-marker patterns) (AGH-45).

### Changed

- The hub workflow works inside Claude Code's sandbox, which generated hubs now enable: `./hub` moves uv's folders
  into `.hub-uv/` when the sandbox denies them, and `hub doctor` checks the setup (`sandbox.workflow`) (AGH-134).

## [0.9.0] - 2026-10-12

### Added

- `hub ship`: checks, push and cross-linked PRs per changed repo, and the issue moved to review (AGH-63).
- `hub start ISSUE`: worktrees, the issue moved to started, and a Claude session with a first prompt (AGH-62).
- `hub setup`: one-command onboarding of a developer's machine (AGH-71, AGH-51).
- `tracker.states` with `started` and `review`; the tracker moves an issue only from an unstarted state (AGH-62).
- Phase 2's first slice: the control plane `hub web` (REST API, React app, hook sensor, transcript collector,
  redaction) and its Docker packaging (AGH-200).
- Infra settings in `hub.json` (`guard.infra`) (AGH-45).

### Fixed

- The Stop gate sees an unstaged edit of a tracked code file (AGH-132).
- `release.yml` refuses a lightweight tag (AGH-30).

## [0.8.0] - 2026-10-09

### Added

- Workflow skills: `/fix`, `/triage`, `/review`, `/deliver`, `/release`, `/retro`, `/refactor`, `/incident`, `/adr`,
  `/upgrade` and `/onboard`, registered and routed from `/kickoff` and `/feature` (AGH-108).
- Stop gate budget and timeouts, and an optional `check_fast`.
- Hubs seed a starter `AGENTS.md` for app repos; `hub doctor` warns when a repo has none, and when personal memory
  can reach git.
- Learnings are routed by layer; personal memory stays local.
- Worktree setup scripts get the task's name, folders and port offset.
- A configurable platform repository in `hub.json` (`platform.repository`).
- The superpowers plugin is optional in generated hubs.
- The agent usage guide (`docs/USING.md`), executed as a test (AGH-111).

### Fixed

- The guard denies clustered force flags and `--mirror`, and `/kickoff` detects unguarded sessions.
- Headless `/onboard` can write its proposals (AGH-114).
- `hub bench` runs its git worktree commands one at a time (AGH-120).

## [0.7.0] - 2026-10-06

### Added

- `hub sync --adopt [--accept PATH]`: join a hand-made hub to `hub.lock` (AGH-16).
- Per-developer identity in `hub.local.json` (AGH-65), several tracker teams (AGH-56), per-repo default branch
  (AGH-46) and conventions in `hub.json` (AGH-57).

## [0.6.0] - 2026-10-02

### Added

- Optional modules (`cloud`, `bench`, `contract-sync`, `marketplace`) with their templates and makefiles.
- `hub bench` and `hub bench --validate`.

## [0.5.0] - 2026-10-02

### Added

- `hub next` and `hub run` on the tracker port.
- The Linear MCP transport, chosen by `tracker.transport`.

## [0.4.0] - 2026-10-01

Includes 0.3.0, which was never tagged.

### Added

- `hub doctor` with its rule runner and config rules.
- The tracker port and the Linear GraphQL adapter.
- `hub worktree`, `hub agent`, the `./hub` shim and the `./agent` launcher.

## [0.2.0] - 2026-09-30

### Added

- The foundation: uv workspace, `check-fast`/`check` gates, ADRs, the canonical event, `hub collect` and the event
  store.
- The `hub.json` config model and schema, the generator templates, `hub init` and `hub sync`.
- The release check on `v*` tags.

[Unreleased]: https://github.com/jroquette/agent-hub/compare/v0.40.0...HEAD
[0.40.0]: https://github.com/jroquette/agent-hub/compare/v0.39.0...v0.40.0
[0.39.0]: https://github.com/jroquette/agent-hub/compare/v0.38.0...v0.39.0
[0.38.0]: https://github.com/jroquette/agent-hub/releases/tag/v0.38.0
[0.37.0]: https://github.com/jroquette/agent-hub/compare/v0.36.0...v0.37.0
[0.36.0]: https://github.com/jroquette/agent-hub/compare/v0.35.1...v0.36.0
[0.35.1]: https://github.com/jroquette/agent-hub/compare/v0.35.0...v0.35.1
[0.35.0]: https://github.com/jroquette/agent-hub/compare/v0.34.0...v0.35.0
[0.34.0]: https://github.com/jroquette/agent-hub/compare/v0.33.0...v0.34.0
[0.33.0]: https://github.com/jroquette/agent-hub/compare/v0.32.0...v0.33.0
[0.32.0]: https://github.com/jroquette/agent-hub/compare/v0.31.0...v0.32.0
[0.31.0]: https://github.com/jroquette/agent-hub/compare/v0.30.0...v0.31.0
[0.30.0]: https://github.com/jroquette/agent-hub/compare/v0.29.0...v0.30.0
[0.29.0]: https://github.com/jroquette/agent-hub/compare/v0.28.0...v0.29.0
[0.28.0]: https://github.com/jroquette/agent-hub/compare/v0.27.1...v0.28.0
[0.27.1]: https://github.com/jroquette/agent-hub/compare/v0.27.0...v0.27.1
[0.27.0]: https://github.com/jroquette/agent-hub/compare/v0.26.0...v0.27.0
[0.26.0]: https://github.com/jroquette/agent-hub/compare/v0.25.0...v0.26.0
[0.25.0]: https://github.com/jroquette/agent-hub/compare/v0.24.0...v0.25.0
[0.24.0]: https://github.com/jroquette/agent-hub/compare/v0.23.0...v0.24.0
[0.23.0]: https://github.com/jroquette/agent-hub/compare/v0.22.0...v0.23.0
[0.22.0]: https://github.com/jroquette/agent-hub/compare/v0.21.0...v0.22.0
[0.21.0]: https://github.com/jroquette/agent-hub/compare/v0.20.1...v0.21.0
[0.20.1]: https://github.com/jroquette/agent-hub/compare/v0.20.0...v0.20.1
[0.20.0]: https://github.com/jroquette/agent-hub/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/jroquette/agent-hub/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/jroquette/agent-hub/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/jroquette/agent-hub/compare/v0.16.1...v0.17.0
[0.16.1]: https://github.com/jroquette/agent-hub/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/jroquette/agent-hub/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/jroquette/agent-hub/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/jroquette/agent-hub/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/jroquette/agent-hub/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/jroquette/agent-hub/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/jroquette/agent-hub/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/jroquette/agent-hub/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/jroquette/agent-hub/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/jroquette/agent-hub/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/jroquette/agent-hub/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/jroquette/agent-hub/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/jroquette/agent-hub/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/jroquette/agent-hub/compare/v0.2.0...v0.4.0
[0.2.0]: https://github.com/jroquette/agent-hub/releases/tag/v0.2.0
