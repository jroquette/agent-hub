# 0070. In hub web sessions, a guard ask in auto mode becomes an owner card, and hub web passes the workspace and the hub's allow rules itself

- Status: proposed
- Date: 2026-12-07
- Deciders: José Henrique Roquette (AGH-904, 2026-12-04; change requests 1 and 2 of AGH-905's plan, 2026-12-06 and
  2026-12-07)
- Partially supersedes, neither file edited:
  - [ADR 0059](0059-auto-mode-offered-in-every-app.md), its consequence "The guard hook still runs first, and in
    `auto` it denies where it would ask (AGH-430)", for sessions `hub web` drives only (terminal sessions keep it);
  - [ADR 0031](0031-driving-claude-code-sessions-from-the-app.md), its **Permissions** decision, which this ADR
    widens in three places: a session `hub web` drives gets the workspace folders as `--add-dir` folders and the
    hub's own `permissions.allow` rules as allowed tools, and a card for a guard ask offers no suggestion.

## Context and Problem Statement

On 2026-12-03 the owner drove AGH-894 from `hub web`, end to end. Two permission problems made the owner watch the
chat:

1. **Reads asked.** 18 of 23 requests changed nothing: a Read of a sibling repo, `cd ../agent-hub && grep … | head`, a
   Read in `$TMPDIR`. The hub's `.claude/settings.json` holds `permissions.additionalDirectories: ["../agent-hub"]` and
   50 `allow` rules, which a terminal session gets. A `hub web` session did not, verified on claude 2.1.294 and
   2.1.336: Claude Code drops the **allow side** of a project settings file (`additionalDirectories`, `allow`) in a
   folder it does not trust, and trust is set only by the interactive trust dialog, which a session started through
   the SDK never shows. Hooks and `deny` rules of the same file still load. `--add-dir` folders passed on the command
   line apply with no trust.
2. **In auto mode, a guard ask was silently denied.** The guard turns every `ask` into a `deny` in `auto`
   (`in_auto_mode`, `AUTO_MODE_SUFFIX`), because in a terminal nobody may be there to confirm. To approve one reviewed
   ADR the owner left `auto`, approved 17 requests and switched back. A hook's `ask` reaches the SDK's `can_use_tool`
   in `auto` mode (verified), so `hub web` can show it as a card with no new routing.

How should a session `hub web` drives get the reads a terminal session gets, and the owner's yes for a guard ask in
`auto`, without loosening what the guard and the `deny` rules refuse?

## Decision Drivers

- The guard still denies secrets, a push to `main`, a force-push and AI attribution, in every mode.
- A path under `guard.ask_before_edit` is never edited without the owner's explicit yes, `auto` included.
- No permission rule of our own: Claude Code's own read rules decide what runs without a card.
- `hub web` never writes trust or anything else to `~/.claude.json`.
- Terminal sessions do not change.

## Considered Options

1. **`hub web` passes the workspace as `--add-dir` folders and the hub's allow rules as allowed tools; the guard
   keeps its ask in sessions `hub web` drives.**
2. Our own read classifier: a `PreToolUse` hook of `hub web` that parses Bash and allows workspace-only reads.
3. `hub web` marks the hub folder as trusted in `~/.claude.json`, so the project settings apply as in a terminal.
4. Leave reads as they are; the owner runs `hub web` sessions in `auto`.

## Decision Outcome

Chosen option: **option 1**, because it uses Claude Code's own rules and the hub's own rules, adds no parser to
maintain, and writes nothing outside `hub web`'s database.

- **The workspace folders.** Each session `hub web` starts or reopens with no restriction and every tool (not an
  investigation's `tool_policy`, not a read-only discovery) gets as `--add-dir` folders: the hub, each repo of
  `hub.json` → `repos` that the workdir listing keeps (its worktrees are inside it), and `hub web`'s `$TMPDIR` (or
  `/tmp` when it is unset). A folder that is or holds the session's own cwd is left out. Paths are real paths, in
  order, with no duplicates. `git fetch`, a redirect to a file, `$(…)` and anything outside these folders ask, as
  Claude Code decides. In `acceptEdits` these folders also take edits with no card, as the session's own folder does;
  the guard's paths (`guard.ask_before_edit`, a test's assertions) still ask. Restricting writes in the main checkout
  is AGH-909.
- **The hub's allow rules.** `hub web` reads `permissions.allow` from exactly two files of the hub it serves,
  `.claude/settings.json` and `.claude/settings.project.json`, and passes the rules to the same sessions as allowed
  tools (`ClaudeAgentOptions.allowed_tools`, the CLI's `--allowedTools`). Never from a repo, a worktree or
  `~/.claude`. `deny` rules and the guard still win: a hook `deny` or `ask` and a `permissions.deny` rule beat an
  allowed tool (verified, and re-checked by an end-to-end test). Each file is read with bounds (1 MiB, 500 rules,
  1 KiB a rule); a file that fails them passes no rule and the session says so.
- **Visible.** The session's `init` record lists the folders and the rules passed, and the chat's "Session started"
  line shows them.
- **No trust write.** `hub web` never writes `~/.claude.json`. An end-to-end test checks that a session leaves no
  trust entry for the hub there, and a static test under `tests/e2e` checks that no source under `packages/*/src`
  names `.claude.json` or `hasTrustDialogAccepted`.
- **Guard asks in auto.** Every session the SDK driver starts (restricted ones included) has
  `AGENT_HUB_WEB_SESSION=1` in its environment, set after the caller's environment so no extra variable overrides it.
  The guard template keeps an `ask` as an `ask` in `auto` when that variable is `1`; everywhere else (`0`, empty or
  unset) it still turns the ask into a deny with `AUTO_MODE_SUFFIX`. The variable can only turn a deny into an ask,
  never into an allow. Every guard ask becomes a card, not only `guard.ask_before_edit`: test-assertion removal, skip
  markers, brain writes, `hub env` and `hub repo` commands, infra asks, "could not check this call".
- **The guard card.** A request whose reason starts with `[hub guard]` shows that reason and the call: the content of a
  Write, the old and new text of an Edit or of each MultiEdit edit, or the Bash command, up to 64 KiB with a
  "truncated" marker. It offers Allow once and Deny only: no suggestion, so no "Always allow". The live view is not
  redacted and the stored copy is (ADR 0031, Data).

### Consequences

- Good: in a `hub web` session the owner gets the reads and the allowlist a trusted terminal gets, with no trust write
  and no parser of our own.
- Good: in `auto`, a guard ask stops for the owner on a card instead of a silent deny; the owner stays in `auto`.
- Good: a regression in Claude Code's read rules fails our build, since the tests run the real CLI.
- Bad: what reads run without a card now follows Claude Code's rules, which can change with a CLI update. The
  end-to-end tests run the CLI bundled with the pinned SDK, not the owner's newer one on `PATH`.
- Bad: an `auto` session can now wait for the owner on a guard card, up to `--permission-timeout-seconds` (one day).
- Bad: in `acceptEdits`, a session can edit the hub, each repo's main checkout and the temp folder with no card; only
  the guard's paths ask. AGH-909 restricts writes in the main checkout.
- Bad: a variable in the environment decides between ask and deny. Anyone who sets it in a terminal gets asks instead
  of denies there: never an allow.
- Bad: a rule of the project file anchored with a leading `/` (relative to the settings folder) may resolve against
  the session's cwd once passed on the command line. It can only allow less, or the same, when the cwd is the hub.
- Neutral: `git fetch` still asks. A rule for `git fetch origin <ref>` may come later, in a ticket of its own.

### Why not the others

- **Option 2.** A shell parser with a closed list of commands and flags is a large surface where one gap is a false
  allow, and Claude Code already ships read rules that run compound reads inside its working folders.
- **Option 3.** Writing trust into the owner's `~/.claude.json` changes the owner's terminal behaviour for that folder
  too, and is a write outside `hub web`'s data the owner did not make.
- **Option 4.** It does not fix reads in `default` or `acceptEdits`, and `auto` asks Claude Code's classifier, not the
  owner, for every other action.

## More Information

- [ADR 0031](0031-driving-claude-code-sessions-from-the-app.md): the permission policy this ADR widens.
- [ADR 0059](0059-auto-mode-offered-in-every-app.md): `auto` in every app, and the deny-in-auto line this ADR narrows.
- `docs/design/agent-sessions.md`, "Port and adapter" and "Invariants"; `docs/SPEC.md`, "Agent sessions".
