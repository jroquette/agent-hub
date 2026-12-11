# Agent sessions: Claude Code sessions `hub web` drives

## Purpose

`hub web` opens Claude Code sessions and keeps talking to them as the desktop app does: send, interrupt, answer
permission prompts, change mode and model, close, resume, fork. It drives the user's own installed `claude`, never a
loop of its own ([ADR 0031](../adr/0031-driving-claude-code-sessions-from-the-app.md)). This file is the contract of
the core area `agent_hub.core.agent_sessions`, its adapter `agent_hub.claude_sessions` and what the API builds on
them; the routes and frames are in [API.md](../API.md#agent-sessions), the product rules in the
[SPEC](../SPEC.md).

## Contract

### Port and adapter

- `SessionDriver` (`driver.py`), async: `start(StartSpec)` → handle, `send`, `interrupt`, `answer_permission`,
  `set_mode`, `set_model`, `set_effort`, `set_ultracode`, `close`, `events(handle)` (an async iterator),
  `list_resumable(cwd)`, `capabilities()`.
  `StartSpec` holds a resolved `cwd`, the mode, an optional model and effort, `ultracode`, `resume` and `fork`, an
  optional `session_id` and `environment_extra` (`AGENT_HUB_WEB_URL` only).
  `tool_access` is `all`, or `read_only` for a session only the server starts (a discovery,
  [ADR 0046](../adr/0046-read-only-discovery-sessions.md)): `Read`, `Grep` and `Glob` are its whole tool set, no MCP
  server, every other tool request denied without asking; stored with the session (migration 0009) so a reopened one
  keeps it. `add_dirs` are folders the server resolved for it besides its own: it reads them and, in `acceptEdits`,
  edits them with no card, as its own (the guard's paths still ask; restricting writes in the main checkout is
  AGH-909). `allowed_rules` are the hub's own `permissions.allow` rules, passed as the CLI's allowed tools.
- Workspace ([ADR 0070](../adr/0070-hub-web-sessions-guard-asks-and-permissions.md), AGH-905). Claude Code drops the
  allow side of a project settings file in a folder it does not trust, and an SDK session never shows the trust
  dialog, so `hub web` passes that side itself. A session with every tool and no restriction (not an investigation,
  not a discovery), started or reopened, gets as `add_dirs` the hub, the repos the workdir listing keeps and
  `hub web`'s temp folder (`workspace.py`; a folder that is or holds the cwd is left out), and as `allowed_rules`
  the `permissions.allow` rules of the hub's `.claude/settings.json` and `.claude/settings.project.json`
  (`hub_allow_rules.py`: at most 1 MiB a file, 500 rules, 1 KiB a rule; a file that fails passes no rule and is named
  in `problems`). Claude Code's own read rules then decide what runs without a card. A `git fetch`, a redirect to a
  file, `$(…)` and anything outside these folders still ask. With Claude Code's sandbox off (as in the end-to-end
  tests), three read shapes still ask too, left to a follow-up ticket: `cd <dir> && <relative read>` (such as
  `cd <repo> && grep -n hello README.md | head -20`) while a `Read()` deny rule exists, `cd <repo> && git log`, and
  `git -C <repo> log`.
- Driver events, a closed union: `init` (Claude's `session_id`, model, slash commands), `text.delta`, `text`,
  `thinking`, `tool.call`, `tool.result`, `todos`, `permission.request` (`request_kind`: `tool`,
  `ask_user_question`, `plan_approval`; suggestions; `reason`, why the hook that asked did), `permission.closed`
  (the CLI cancelled a parked request nobody answered yet; never a record of its own: control closes the request
  with a `permission.decision` `by: closed`), `result` (cost, usage, terminal reason), `error`, `exited`.
- `ClaudeSdkSessionDriver` (`claude_sessions/sdk_driver.py`, `claude-agent-sdk==0.2.165`): one `ClaudeSDKClient` per
  session, streaming input, partial messages, `can_use_tool` parked on a future, `cli_path` = the absolute
  `shutil.which("claude")` of `hub web`'s `PATH`; setting sources stay the CLI's defaults (CLAUDE.md, hooks, skills,
  agents load). Mode `default` maps to the CLI's own name when it differs; a mode is always passed (the CLI's default
  is `auto`). Every session it starts has `AGENT_HUB_WEB_SESSION=1` in its environment, set after the extras, so in
  `auto` the hub's guard keeps its ask and the owner gets a card. `PermissionBridge` passes the hook's
  `decision_reason` as the request's `reason`.
- Guard asks (`permission_input.py`). A request whose `reason` starts with `[hub guard]` offers no suggestion, so no
  "Always allow". Its `input` is the call itself (a Write's content, an Edit's texts, each MultiEdit edit, a Bash
  command), its strings clipped fairly so the whole JSON is at most 64 KiB, with `"truncated": true` when any was cut.
  The reason is clipped to 4 KiB, like a summary. The live copy is raw; the stored copy is redacted.
- `CloudLauncher` (`cloud.py`), implemented by `ClaudeCloudLauncher`: `claude -p --cloud <id> --output-format json`,
  argv only, 60 s and 64 KiB. Starting a cloud session is link-out guidance (`claude --cloud` needs a terminal).
- `AgentSessionStore` (`store.py`), implemented by `SqliteAgentSessionStore`: tables `agent_sessions` and
  `agent_session_records` (migration 0004), primary key `(agent_session_id, seq)`; the store deletes records itself.
  `list` filters by one `status` or by several `statuses` (any of them; none when empty), which the reopen at start
  uses to read the rows a crash left unfinished.

### The log

- Every session has an ordered log of `LogRecord`s (`seq`, `at`, `kind`, `by`, `body`), `seq` gap-free from 1. Driver
  records come from events; audit records (`user.message`, `permission.decision`, `interrupt`, `settings`, `close`,
  `log.truncated`, `cloud.*`) from what people or deadlines did, `by` `web`, `timeout`, `closed`, `driver` or `server`.
- Each record is built twice: the live copy (raw, within the caps) for subscribers in memory, the stored copy
  redacted with the event store's rule set. Text deltas never reach the store: a ring of at most 2,000 per session
  holds them for reconnects, superseded by the completed `text` record.
- Caps: 50,000 records or 32 MiB of text per session (16 records of headroom for the audit and terminal records),
  a tool result 64 KiB, an input summary 4 KiB, an error 2 KiB, a title 200 characters.
- `subscription.frames(after)` yields stored records after `seq`, then the ring's deltas after `n`, then live frames;
  a position it cannot resume gives a `reset`. At most 8 subscribers per session; one more detaches the oldest.

### State machine

| Status | Means | Moves to |
| --- | --- | --- |
| `idle` | no turn running (a new session without a prompt starts here) | `running` on a message |
| `running` | a turn is open | `waiting_permission`, `idle` on its `result` |
| `waiting_permission` | at least one request unanswered | `running` when all are answered (`idle` once its turn ended) |
| `ended` | closed, idle timeout, server stopped, log full | (terminal; Resume starts a new session) |
| `failed` | the CLI exited non-zero or broke the protocol | (terminal) |

A turn's `result` keeps the requests still open (a subagent's can outlive its turn): the session stays
`waiting_permission` until each is answered, denied or cancelled, then is `idle`.

`end_reason` is `closed`, `idle_timeout`, `server_stopped`, `failed` or `log_full`. A command on a terminal session
is refused (`terminal`, or `log-full` naming Resume); a command while an interrupted turn ends is `busy`.

### Commands and time

- `AgentSessionControl` (`control.py`) owns the live sessions in `hub web`'s event loop: `create`, `send` (queued
  while a turn runs), `interrupt`, `answer`, `change_settings`, `close` (idempotent), `delete` (ended only),
  `snapshot` (with the open request's raw summary), `events` (a page of the stored log), `subscribe`.
- `interrupt` denies every open request `by: closed`, a request left open after its turn included, so it works
  between turns too; the driver denies the parked ones itself.
- No sleeps in core: `sweep(now)` applies permission deadlines (deny by `timeout`), the idle timeout and retention.
  The idle clock runs only while a session is `idle` with no request or task open: a session waiting for an answer
  never idles out, and its clock starts again when it becomes `idle`.
  The API's `SessionRuntime` sweeps every 0.5 s (no purge) and hourly (with purge), and on exit calls `shutdown()`:
  each session in parallel is interrupted, closed, its process group killed if needed, stored `ended` /
  `server_stopped`, all within 5 s. Its `close` record says what the session was doing (`before`: `waiting` on a
  request, `busy` in a turn or task, `idle`), and each request still open is denied `by: server` with the message
  "hub web went down". At start, rows a crash left open become `ended` / `server_stopped`.
- Reopen after a restart ([ADR 0071](../adr/0071-sessions-reopen-after-hub-web-restart.md), `reopen.py`). Before
  `end_unfinished`, `SessionRuntime.start` calls `reopen_candidates()`: the local rows a crash left unfinished, and
  the `ended` / `server_stopped` local rows whose last record is the stop's `close`, among the newest 1000 ended local
  rows of any end reason (`list` has no end-reason filter; an older stopped row stays ended). A stopped row is read in
  full only when the last `REOPEN_KINDS` record of its last 20 records is a `close` saying `waiting` or `busy`. Each
  log is read for the kinds that matter only (`REOPEN_KINDS`). A session is `waiting` when its `close` says so, or
  after a crash when a request has no decision or the row is `waiting_permission`; `busy` when its `close` says so, or after a crash when the row
  is `running` or a `task` has no end. A crash's requests with no decision are denied `by: server`, and each crash
  candidate gets a `close` (`server_stopped`, `before` its kind, dated at its log's last record) before
  `end_unfinished`, so a stop or kill before its reopen runs leaves it a candidate at the next start. Once the server
  serves, `reopen_after_restart` runs in the background: waiting sessions first, then busy ones, latest first, at
  most `--sessions-max`, each reopened in place (`--resume`) on one `user.message` `by: server`:
  - busy: "hub web went down at HH:MM; the running command `<x>` was lost; carry on from there", `<x>` the last
    `tool.call` with no result (a Bash command, else the tool's name) or `none`, on one line and cut to 200
    characters ending in `…` (`MAX_WENT_DOWN_DETAIL_CHARS`, the request's too);
  - waiting: "hub web went down at HH:MM; you were waiting for the owner on `<request>`; ask it again". The agent's
    new request is a new card; the old one stays denied.

  `HH:MM` is the stop's `close` time, or the log's last record after a crash, in local time. A session that cannot
  reopen stays ended with an `error` record "hub web could not reopen this session: `<why>`" (over the limit, Claude
  no longer has its conversation, its start failed, its log could not be read, its open requests could not be
  closed). Once only: the reopen message or error comes after the stop's records, so a second restart does not send
  it again; after a crash only the records after the last such message or error count, so a session that worked on
  after a reopen and crashed again reopens again, while one with only server records after it does not (any record
  not `by: server`, of any kind, is progress: one page of every kind is read after that message or error). A failed
  read or reopen is logged and the server goes on; a stop during the reopen waits for it, then ends what it reopened.
- Workdirs: the registered hub, its repos (`hub.json` `repos[].dir`, siblings of the hub) and their
  `.claude/worktrees/*`, directories only, no link followed, at most 200 worktrees per repo; `workdir_id` is the first
  16 hex of SHA-256 over `kind\0realpath`, resolved only by lookup in a fresh listing.

- Title (ADR 0035): a driven session is named by its first prompt until Claude Code gives it a title (its
  `ai-title`, or the user's `/rename`), read through `session_title(cwd, claude_session_id)`. Acceptance criteria
  (AGH-267):
  - **AC-267.1** Given a live session not named yet whose first turn still runs, when `sweep` runs, then it reads the
    title at most once per `TITLE_POLL` (5 s) and stores it while the session keeps running.
  - **AC-267.2** Given a live session, when it ends (closed, idle timeout, server stopped), then its title is read once
    more before it is stored ended, so a session stopped during its first turn takes Claude Code's title.
  - **AC-267.3** Given stored sessions that ended unnamed (a server stopped before the title was read), when the first
    `sweep` of a new `hub web` runs, then each takes Claude Code's title; one whose project or workdir is gone keeps
    its own.
  - **AC-267.4** A title is still read at the end of each turn; a missing or failing reader keeps the current name.

### Limits (`SessionLimits`, `hub web` options and `AGENT_HUB_*` variables)

| Limit | Default | Range |
| --- | --- | --- |
| live sessions (`--sessions-max`) | 4 | 0-16 (0: no limit) |
| idle seconds (`--session-idle-seconds`) | 1800 | 1-86400 |
| permission answer seconds (`--permission-timeout-seconds`) | 86400 (one day, ADR 0059) | 1-86400 |
| log records (`--session-log-records`) / bytes (`--session-log-bytes`) | 50000 / 32 MiB | 100-1000000 / 64 KiB-1 GiB |
| message bytes (`--message-max-bytes`) | 1048576 | 1024-4194304 |
| cloud command seconds (`--cloud-timeout-seconds`) | 60 | 5-600 |
| retention days after the end (`--session-retention-days`) | 30 | 1-3650 |

At the live-sessions limit, a start or a reopen first ends the local session idle the longest (no request open)
`idle_timeout`, `by: server`; a message reopens it in place. A session running, waiting on a request (one left open
after its turn included) or running a task is never ended for the limit. Only when every live session is one of
those or a cloud one is the start refused (`LiveLimitError`, 429 `limit`); the refusal lists the live local sessions
(`LimitedSession`: id, title, status), so the owner can pick one to close. With `--sessions-max 0` (the playground's conductor) no
session is ended or refused for the limit.

**No live-session limit (AGH-383, [ADR 0042](../adr/0042-no-live-session-limit-in-the-playground.md))**

**Session limits (core)**

- **AC-383.1** Given `SessionLimits`, when `sessions_max` is 0, then it is accepted and means no limit on live
  sessions.
- **AC-383.2** Given `sessions_max` 1 to 16, when the limits are built, then they are accepted as before; -1 and 17
  are refused.
- **AC-383.3** Given no limit (`sessions_max` 0) and an idle session beside running ones, when another session starts,
  then none is ended for the limit: the idle one stays idle and the running ones keep running.
- **AC-383.4** Given no limit and 17 running sessions (more than the 16 ceiling), when another session starts, then it
  is not refused and starts idle.
- **AC-383.5** Given a limit of 2 with both sessions running, when a third starts, then it is refused
  (`LiveLimitError`, limit 2), and starts once one closes (unchanged behavior).

**hub web (cli)**

- **AC-383.6** Given `hub web --sessions-max 0`, when it starts, then it serves with no session limit (`sessions_max`
  0); its help says "Live agent sessions; 0: no limit."
- **AC-383.7** Given `AGENT_HUB_SESSIONS_MAX=0`, when `hub web` starts, then it serves with no session limit.
- **AC-383.8** Given `--sessions-max -1` or `17`, when `hub web` starts, then it refuses the value.

**make playground**

- **AC-383.9** Given `make playground`, when it starts the conductor, then it passes `AGENT_HUB_SESSIONS_MAX=0` (with
  `AGENT_HUB_SESSION_IDLE_SECONDS=86400`).

### Links

`AgentSessionLinks.links_of(project, claude_session_ids)` (live sessions first, then one store read for the
others, then one read of the first prompts whose issue is not known yet) gives the folded Sessions their
`agent_session_id` and makes a live tile `waiting` while a request is open; the read models ask it once per project
per read, and `link_of` answers one Claude session through it. The tile carries `agent_session_id` too, so the web app
links it to the chat (a hook-observed prompt links to Approvals).

### Read-only sessions (AGH-418)

A session the server starts for a discovery ([ADR 0046](../adr/0046-read-only-discovery-sessions.md),
[environments.md](environments.md#discoveries)) carries `tool_access: read_only`; every session the browser starts
has `all`, and the body of `POST /agent-sessions` cannot change it. `final_reply` reads the assistant's stored
(redacted) text after the session's last message, and whether that turn was interrupted, so the server can read what
the session answered without the browser.

- **AC-418.1** Given a `read_only` session, when it starts or is reopened by a later message, then `Read`, `Grep` and
  `Glob` are its whole tool set, allowed outright, every tool that writes, runs a command, reaches the network or
  starts an agent is disallowed, no MCP server loads, and the permission bridge denies any other tool request at once
  without asking; its `tool_access` is stored (migration 0009, `all` for every row already there) and survives an
  update; a session started from the body of `POST /agent-sessions` keeps all tools.
- **AC-418.2** Given a session, when its final reply is read, then it answers the stored text blocks after its last
  message joined by a blank line (an earlier turn's text left out), and none before any text.

## Chat behaviour

The chat at `/agent-sessions/:id` (`apps/web/src/screens/agent-session/`) is a full page
([ADR 0033](../adr/0033-sessions-and-chat-interaction-model.md)). Transport, access and storage stay as above.

- **Layout.** A fixed-height column: the header (title, status, cost, actions) and the composer stay on screen, the
  transcript is the only scroll container; messages and tool cards share one centred column (text about 80ch wide);
  the todo list collapses.
- **Scroll.** It opens at the latest entry, or at the oldest pending permission card when one exists. While the
  reader is within 24 px of the bottom, new entries and deltas keep it pinned; once they scroll up, nothing moves it.
  Send pins it again. A detached reader sees "Jump to latest" with the count of new entries ("3 new"); the button or
  End in the transcript scrolls to the bottom and hides it.
- **Streaming.** Deltas are batched per animation frame: one render and at most one Markdown parse of the streaming
  bubble per frame. The bubble shows a caret while it streams; while a turn runs with no text streaming, a "Claude is
  working · <tool>" row shows.
- **Stop.** Visible and enabled while `running` or `waiting_permission`. Esc in an empty composer with no menu open
  posts one interrupt; a "Turn interrupted" notice follows the turn's result.
- **Messages.** On hover or focus (always under `hover: none`) a row shows `<time datetime>` (relative text, absolute
  time in its title) and Copy, which copies the raw Markdown. Code blocks carry a language label and Copy; wide tables
  scroll in a wrapper; raw HTML stays inert text. A completed code block in a known language is syntax highlighted
  ([ADR 0034](../adr/0034-syntax-highlighting-in-the-chat.md)); one still streaming stays plain until its fence
  closes or the reply ends, and one over 2,000 lines or 64 KiB stays plain.
- **Tool calls.** Each card shows an icon and text: running, waiting for you, done, error or denied; a call with an
  open permission reads "Waiting for you". Output over 10,000 characters is cut with "Show all (N characters)". What
  Claude does between two messages (its calls and the thoughts between them) folds into one activity line that
  opens the Activity side panel (below). Thinking reads "Thought for N s" (from the previous record's `at`), else
  "Thinking"; thoughts with no call among them stay in the conversation. An expanded call reads like a terminal:
  a shell command as a `$` line with its description above it, a JSON reply in the JSON viewer, grep output with its
  paths and line numbers told apart (AGH-423, below).
- **Permission and question cards** (AGH-264). A pending card is raised, with a warning-tone halo, an icon tile and a
  "Waiting for you" badge; once answered it is flat and its outcome reads as a pill.
  - AC-264.1 A tool card shows what the call is for (the tool input's `description`) under its title, and the
    command as a terminal line (`$ ` before a Bash command) that wraps instead of scrolling sideways.
  - AC-264.2 "Always allow" names its rule on one line, cut with an ellipsis; the deny message field sits on its own
    row with Deny at its end; the `A` / `D` key hints show on Allow once and Deny only while the card itself has
    focus, and are not part of the buttons' names.
  - AC-264.3 An `AskUserQuestion` shows each option as a radio row (a checkbox row, with "Choose any", when several
    may be chosen) with Claude's description in view; a trailing "(Recommended)" becomes a Recommended tag and the
    answer sent keeps the label as Claude wrote it; "Other" reads "Write your own answer" and opens its field in place.
  - AC-264.4 Several questions show one page at a time: numbered steps above them (a tick, and "(answered)" in the
    step's name, once answered; the current one `aria-current="step"`), "N of M answered", Back and Next between
    pages, a single choice moving on to the next page, and Send answers on the last one, enabled once all are
    answered.
  - AC-264.5 A question card has no deny message and no red Deny: a neutral Skip question denies it plainly.
  - AC-264.6 An answered question keeps each question with the answer given, read from the `permission.decision`
    record's `answers`, and its outcome reads Answered or Skipped (not Allowed once); a plan reads "Plan approved ·
    <mode>" (the decision's `mode`) or "Kept planning".
  - Guard card (AGH-905, [ADR 0070](../adr/0070-hub-web-sessions-guard-asks-and-permissions.md)). A card whose
    request has a `reason` shows it; when the hub's guard asked, it reads "The hub guard asks: <reason>". The card
    shows the call: what a Write will write and the old and new text of an Edit or of each MultiEdit edit as diffs, or
    the whole Bash command. "Truncated: the call is longer than shown (64 KiB)." follows a clipped call. It offers
    Allow once and Deny only, in every mode, `auto` included.
- **Session started.** The `init` record shows as a "Session started" notice. Under it, a closed "Passed to
  Claude: N folders, M allow rules" lists the folders and rules `hub web` passed (AGH-905); each hub settings file that
  passed no rule shows as a warning, "Hub allow rules not passed: <problem>". A session that got nothing shows
  neither.
- **Composer.** Grows up to 40% of the viewport. The draft is saved to `ah.chat.draft.<id>` in the browser after
  500 ms (not above 64 KiB), restored on reload, cleared once a send is accepted. It has focus on open unless a
  permission is pending and keeps it after Send. Enter does not send during IME composition or within 500 ms after
  `compositionend` or with Ctrl/Cmd+Alt (the allow chord; plain Alt+Enter sends); under `pointer: coarse` Enter is a
  newline. A send shows a "Sending…" bubble until the echoed
  record replaces it; during a running turn it reads "Queued: Claude reads it after this turn".
- **Ended.** A message to an ended local session resumes it in place
  ([ADR 0036](../adr/0036-live-playground-and-auto-mode.md)); its row and tile in Sessions carry a "Resume" link to
  this chat. Fork… in the header opens New session on its folder, mode and model, and starts a new conversation from
  it (`resume_session_id` with `fork`), keeping this one unchanged. Neither shows for a cloud or `log_full` session.
- **From hub web.** The message `hub web` sends a session it reopened after a restart (a `user.message`
  `by: server`, ADR 0071) shows as an info notice with a server icon, "From hub web: <text>", never as the owner's
  bubble nor as the echo of a send; like a message, it starts a turn. A request a stop left open reads
  "Denied: hub web went down".
- **`/` menu.** `/` at the start of the composer lists the `init` record's slash commands and skills (at most 200,
  strings of at most 100 characters, de-duplicated; else "No commands"); typing filters, arrows move, Enter or Tab
  inserts, Esc closes, and Enter never sends while it is open. A polite live region announces its match count
  ("3 commands") or "No commands" when it opens and when the count changes.
- **Keys.** Ctrl/Cmd+Alt+Enter allows once and Ctrl/Cmd+Alt+Backspace denies the oldest pending tool permission
  (inert when none; a question or plan card ahead of it is skipped, and only the target's buttons carry
  `aria-keyshortcuts`); `a` / `d` do
  the same while a tool permission card has focus, except as the second key of a `g` sequence (`g a` goes to
  Approvals). The chords do nothing on a key repeat, during IME composition, when the `/` menu took the key or while a
  modal (`aria-modal`) is open;
  Shift+Esc focuses the composer; ArrowUp in an empty composer recalls the last prompt sent. The shortcut sheet has a
  "Chat" group. A new pending card never takes focus from a composer holding text.
- **Screenshots (AGH-266).**
  - AC-266.1: a screenshot thumbnail, in a chat message or in New session, opens it large in a lightbox; in the chat
    it only views (Download, close with Esc or the X).
  - AC-266.2: the chat shows the screenshot sent with the first message again after a reload: the browser keeps the
    latest 20 in IndexedDB (`agent-hub-screenshots`); the server still stores no image bytes. Without IndexedDB the
    copy lasts for the page only and a reload shows the record's "Screenshot attached" marker.
  - AC-266.3: in New session the lightbox is a markup editor: arrow, rectangle, ellipse, pen, highlighter and text
    (keys A, R, O, P, H, T), five colours, undo (Ctrl/Cmd+Z) and Clear. Done flattens the marks into the PNG that is
    sent and checks "Attach"; the chat then shows the image sent, marked up or not.
  - AC-266.4: a marked-up PNG over the screenshot limit (3,932,160 bytes decoded) is scaled down until it fits.
  - AC-266.5: Crop (key C) is one more entry of the edit history, so undo and Clear take it back; the area cut away is
    dimmed while editing, a crop under 10 image pixels is ignored, and the saved PNG keeps only the cropped area,
    marks included.
- **Images in a message (AGH-266).**
  - AC-266.6: an image pasted into the composer, dropped on it or picked with "Add an image" shows as a thumbnail
    above the text (open it to mark it up, or remove it); a message takes up to 10, more are refused with "A message
    takes up to 10 images."; the browser converts any image it decodes to a PNG scaled under the screenshot limit. A
    message with images needs text; a cloud session takes no image.
  - AC-266.7: `POST /{id}/messages` takes `screenshots[]` (1 to 10), each checked like the first prompt's screenshot
    before anything is logged or sent, and sent to Claude before the text.
  - AC-266.8: the `user.message` record keeps one marker per image, never its bytes; the chat shows the images this
    browser sent with each message (kept by the message's seq), else "N images attached".
  - AC-266.9: a message's text may be up to `--message-max-bytes`, 1 MiB by default (at most 4 MiB); the body caps
    are 160 MiB for a message and for a session's first prompt (AC-419.6).
  - AC-266.10: the composer's toolbar shows mode and model as compact pills (icon, value, caret) over native selects,
    the mode tinting its pill; Stop shows only while a turn can be stopped; the hint sits under the bar.
- **Files in a message (AGH-419).** PDFs and text files go with a message for Claude to read, like images; the
  server keeps no file byte.
  - **AC-419.1** Given `POST /{id}/messages` with `files: [{name, media_type, data}]` (1 to 10; `media_type`
    `application/pdf` or `text/plain`, `data` base64), when it is accepted, then Claude gets the files first, then the
    images, then the text: a PDF as a `document` block titled by its name, a text file as a `text` block wrapped in
    `<file name="…">`.
  - **AC-419.2** Given a file whose `data` is not strict base64, a PDF without the `%PDF-` signature, or a text that is
    not UTF-8 or holds a NUL byte, when it is sent, then it is refused with 422 `invalid-file` pointing at
    `/files/{index}/data`, before anything is logged or sent; the detail never quotes the data.
  - **AC-419.3** Given a file over 5,242,880 bytes decoded (5 MiB), when it is sent, then it is refused with 413
    `file-too-large` (`limit`, `size`) before anything is logged or sent; one exactly at the limit is taken. More than
    10 files is 422.
  - **AC-419.4** Given a message with files, when it is logged, then the `user.message` record carries
    `attachments: [{kind: "file", media_type, bytes, name}]`, one per file, and never its bytes; the request's and the
    driver's models never print the data in a repr.
  - **AC-419.5** Given `POST ""` with a first prompt, when it carries `screenshots[]` (1 to 10) and `files[]` (1 to
    10) besides the screen's `screenshot`, then they are checked like a message's before the session starts, logged
    as markers and sent with the prompt (the capture first, then the images); without `prompt` they are refused
    (422).
  - **AC-419.6** Given the body caps, then `POST ""` and `POST /{id}/messages` take bodies up to 160 MiB, so ten
    images and ten files fit; 413 above.
  - **AC-419.7** Given the composer of a local session, when a PDF or a UTF-8 text file is picked with Attach
    ("Attach a file"; it also takes images), pasted or dropped, then it shows above the text as a chip with its name
    and size (KB, MB) and a remove button, and goes with the message; images keep their thumbnails beside the chips.
    A cloud session offers no Attach.
  - **AC-419.8** Given a file over 5 MB, an empty one, or one that is neither a PDF nor UTF-8 text, when it is added,
    then it is refused with the reason ("“x.zip” is 6.0 MB: files go up to 5 MB.", "Claude reads PDFs and text files
    here, and “x.bin” is neither.") and the rest stay; past 10 files, "A message takes up to 10 files.".
  - **AC-419.9** Given files attached and no text, then Send stays off and the hint reads "Add a message to send with
    the file"; the placeholder reads "Say what Claude should do with the file".
  - **AC-419.10** Given a message sent with files, when the chat shows it ("Sending…" or from its record), then its
    files are listed above the bubble with name and size, after a reload too (from the record's markers).
  - **AC-419.11** Given a file chip, when its name is long, then every chip keeps one width, the name is cut with an
    ellipsis (whole in its title) and the size stays on one line beside the remove button, a 24 px target.
  - **AC-419.12** Given `AttachmentList` and `useMessageAttachments` in the shared components, when a screen uses
    them, then it gets the composer's reading, limits, refusals, thumbnails and chips; without remove handlers the
    list is read-only.
- **Accessibility.** No serious or critical axe violation in any state (empty, streaming, waiting, detached, menu
  open, ended). The log keeps `role="log"` and `aria-busy` and has a visually hidden h2; under
  `prefers-reduced-motion` no caret, shimmer or smooth scroll animates.

### Activity and changed files (AGH-265)

- **AC-265.1** Given Claude made calls (and thought between them) between two messages, when the chat renders, then
  they read as one line counting the calls by kind, first seen first, then the time spent thinking ("Ran 3
  commands, read 2 files, thought 12 s"); Grep and Glob count together as searches, an unknown tool by its name.
- **AC-265.2** Given the session runs and the run has a call without a result, when the line renders, then it reads
  that call (name and summary) with a spinner instead of the summary; failed or denied calls add "N failed".
- **AC-265.3** Given an activity line, when it is pressed, then the Activity side panel opens with the run's steps in
  order (each thought and each call, expandable to its input and result); the line again, Close or Esc closes it
  and gives the focus back to the line. A step joining the run keeps the panel and an expanded call in place.
- **AC-265.4** Given a call of the run asks for a permission, when the run renders, then its card stays in the
  conversation under the line, answerable without opening the panel, and the call reads "Waiting for you".
- **AC-265.5** Given the panel opens, then it is a full-height drawer over the right of the page that never moves
  the chat: the free margin beside the centred column (400 to 520 px), the whole width when the chat is narrow;
  it slides in, not under `prefers-reduced-motion`.
- **AC-265.6** Given a session page's "What went wrong" panel, when every problem was dealt with, then it folds into
  one line, "Nothing needs you · the agent dealt with N problems: <count per kind, most frequent first>", with
  "Show N handled"; otherwise the problems that need the owner stay listed ("Needs attention") and the handled ones
  sit behind the same button. A row the agent recovered or continued past shows no badge.

- **AC-265.7** Given the session's calls changed files (Edit, MultiEdit, Write, NotebookEdit, subagents' included),
  when the header's Changed files chip is pressed, then a drawer lists every such file once, by folder like a
  source-control view, with its status (added or modified), lines added and removed and a Viewed mark; a change
  that was denied or failed stays listed but counts no lines.
- **AC-265.8** Given the list, when a file is opened, then it shows alone with every change to it as a diff in order,
  with previous and next file to step through; All files or Esc goes back to the list, and Esc on the list closes
  the drawer. On a wide page the list stays beside the open file.
- **AC-265.9** Given a file marked Viewed, when a later change touches it, then the mark goes; marks are kept per
  session in this browser (`ah.chat.reviewed.<id>`).
- **AC-265.10** Given the session changed files, then the header shows a chip with the file count and the lines added
  and removed in the diff colours, and how many files still wait for review (tinted); once all are viewed it is
  quiet with a check. Its accessible name says all of it.
- **AC-265.11** Given a turn whose calls edited files, then a card under its activity line reads "Edited N files +a
  −r" with a row per file (status, lines, viewed, the first few then "+N more"); a row opens that file in the
  drawer, Review opens the list.
- **AC-265.12** Given a drawer (Activity or Changed files), then its left edge resizes it by mouse, or by ←/→ when
  focused (Home resets, a double click goes back to the default), between 320 px and leaving the chat 280 px, and a
  button widens it to the page and back; the width is kept in this browser (`ah.chat.drawer.width`).
- **AC-265.13** Given one drawer is open, when the other is asked for (a run line, the chip), then it takes its place:
  one drawer at a time.

- **AC-265.14** Given a file tool ran and Claude reported its change (`tool_use_result.structuredPatch`, or a new
  file's content), when the driver maps its result, then the `tool.result` record carries that change as a unified
  `diff` with the file's real line numbers (capped like the call's diff, redacted like every stored string); a
  failed result, a message with several results or a report of another shape carries none, and a result without
  one keeps its body as before.
- **AC-265.15** Given a change with that reported diff, when the review or the activity panel shows it, then it shows
  git's two gutters (old and new line numbers) that stay in view while the code scrolls sideways; a change without
  one keeps the call's snippet diff, without numbers. A file's changes keep their height and its body scrolls
  through all of them.

- **AC-265.16** Given a change open in the review, when + beside a line is pressed (Shift+click another line takes
  the lines between) and a comment is written, then it is sent as a message to the session's own Claude: its first
  line anchors it ("Review comment on `<path>`, change N, lines a-b:"), then the code as a fenced diff, then the
  comment. It is kept in the session's log, reaches Claude and comes back after a reload. Without a way to send
  (an ended session that cannot resume) the review is read-only.
- **AC-265.17** Given a comment, then its thread shows under its last line with the comment, Claude's answers (its text
  after each message, up to your next one) and your replies ("Reply to review comment on …"); it reads as waiting
  for Claude while there is no answer, and Resolve folds it (kept per session in this browser,
  `ah.chat.resolved.<id>`). A thread whose lines left the diff is kept. The file list shows each file's open
  threads.
- **AC-265.18** Given a review comment in the chat, then it reads as one (file, lines, the comment) with a link that
  opens its file in the review.

### Session review: changed files and pull requests (AGH-377)

**Review drawer (Changed files)**

**Kinds of file**

- **AC-377.1** Given a session that changed code, a plan under `~/.claude/plans/`, a brain note and a file in a
  temporary folder, when the review drawer opens, then the changed files are split into tabs `Code`, `Plans`,
  `Learnings` and `Scratch` (each with its count), the code first and Claude's scratch last, and the Code tab lists
  only the code.
- **AC-377.2** Given a markdown file in the review, when it is opened, then it opens rendered with its frontmatter
  apart (labelled "Frontmatter"), and the diff is one click away (`Each change`).
- **AC-377.3** Given a diff was shown for a code file in the drawer, when the next file is a markdown file, then it
  opens rendered (`Preview` pressed), not as a diff.
- **AC-377.4** Given a card in the conversation asks for a file of another kind (a plan), when the drawer opens on it,
  then the drawer is on that file's tab (`Plans` selected) with the file open.
- **AC-377.5** Given a feature's records under `brain/features/` (spec, plan, research, evals, the workflow's spec and
  quality reviews), when the drawer opens, then they have their own tab named `Reviews & specs`, out of the Code tab
  and its review count, and the brain's other notes (decisions, inbox…) are in `Learnings`.
- **AC-377.6** Given the Code tab is shown and git compared the repositories, when the tab's note reads, then it says
  "What the pull request has, whoever changed it (<branch> against <base> · <n> commits)."

**Viewed marks**

- **AC-377.7** Given a session with code and Claude's plans, learnings and scratch, when the drawer lists them, then
  only the code has a `Viewed` checkbox and an "N of M viewed" progress; Claude's files have none, in the list or the
  open file.

**Names, root line and the file list**

- **AC-377.8** Given files in a worktree (`<repo>/.claude/worktrees/<name>/…`), when the list shows its root, then the
  root line shows the repo and the worktree's name in bold, the rest of the path after it, the whole path on hover,
  and a `Copy folder path` button.
- **AC-377.9** Given a session whose folder label is `<repo>` and files under it, when the root line shows, then the
  label is in bold followed by the rest of the path.
- **AC-377.10** Given files outside a worktree and the session's folder, when the root line shows, then it shows the
  full root with the home folder as `~`.
- **AC-377.11** Given a long file or folder name in the list, when it does not fit, then it stays on one line, cut in
  the middle, the file keeping its extension (a folder its last name), and its whole name shows on hover.
- **AC-377.12** Given a file is open, when its header shows, then it shows its whole path (wrapping, not cut) and a
  `Copy file path` button copies the full path.
- **AC-377.13** Given `CopyButton` in its compact form, when it shows, then it shows the icon alone with its label as
  the tooltip, and the same "Copied"/"Copy failed" feedback, announced.
- **AC-377.14** Given the drawer is wide enough for the list beside the open file, when the list's edge is focused and
  → / ← / Home are pressed, then the list widens, narrows, resets to its default, and the width is kept in this
  browser.
- **AC-377.15** Given any drawer width, when the list is resized, then the open file never gets under 360px and the
  list never over 60% of the drawer; when the drawer narrows, the open file gets its room back.

**Files read from git (the pull request)**

- **AC-377.16** Given git read the session's repository, when the Code tab lists files, then it lists every file git
  says the branch changes against the base it forked from (committed or not, untracked included, deleted with `D`),
  whoever changed them, then the session's other files.
- **AC-377.17** Given a file git read, when it opens, then it opens on `Final result`, git's diff "Against <base>:
  every commit and uncommitted change, as the pull request shows it", with Claude's changes still under `Each change
  (n)`.
- **AC-377.18** Given a file git read, when `Commits (n)` is chosen, then it lists "Uncommitted changes" first (when
  there are), then the commits that touched the file newest first, each with its short sha, subject and lines.
- **AC-377.19** Given a comment on git's diff of a file, when it is sent, then it anchors to the file's final diff
  (change 0) with the file's real line numbers.
- **AC-377.20** Given a file the session changed that git lists nowhere, when it opens, then it says the file ends as
  it is on the base; a file with no diff to show reads as binary or too big.
- **AC-377.21** Given a commit row in a file's Commits view, when it is pressed, then it opens on what that commit
  changed in the file, read from git (`repo-changes/commit`), and opening it again does not read it again.

**Repositories and pull requests**

- **AC-377.22** Given git read a repository, when the Code tab shows, then it lists the repository with its branch,
  its base and how many commits (`dem-1 → origin/main · 0 commits`), a link to its pull request (`PR #7`, opens in a
  new tab) and where it stands; the list shows on the Code tab only.
- **AC-377.23** Given a repository's pull request and its state, when the state is read, then it says "In sync with
  the pull request", "N file(s) changed since the pull request", "Commits not in the pull request yet", "N files not
  committed", "Pull request merged", "Pull request closed", "Worktree removed: its recorded commits" or "No pull
  request yet".

**Totals**

- **AC-377.24** Given a session that changed code and Claude's brain notes, feature records or scratch, when the
  drawer's header totals the change, then it counts the code alone ("1 code file · +1−0"), and says "No code changes"
  when there is no code.

**Header chip and sessions list**

- **AC-377.25** Given code and Claude's own files changed, when the header chip reads, then its files and lines are
  the code alone and only the code waits for review ("Review changes: 1 file, 1 lines added, 0 removed, 1 to review").
- **AC-377.26** Given a session's changed files in the sessions list, when it counts what to review, then Claude's
  plans and scratch are neither counted nor waiting for review.

**The turn's files card**

- **AC-377.27** Given a turn that only edits files an earlier turn created, when its files card shows, then it says
  "Edited N file(s)", not created.
- **AC-377.28** Given a turn that changed code, a plan and scratch, when its files card shows, then the code comes
  first labelled as what "goes in the pull request", then Claude's plans, learnings and scratch under their own
  labels, the scratch "not for review" (no review dot).

**Review threads**

- **AC-377.29** Given a review thread with your comment, Claude's answer and a reply being sent, when it shows, then
  it reads like a GitHub conversation: a header with its lines and "N comments", each comment with its avatar, author
  ("You" / "Claude" with an `Agent` badge) and "commented" (first), "replied" or "sending…"/"writing…", and a footer
  with `Reply…` and `Resolve`.
- **AC-377.30** Given an open thread, when `Resolve` is pressed, then it folds to its header "Resolved conversation on
  <lines>", `Show` opens it again (read-only, no reply), and `Reopen` brings back `Resolve`.

**API: repo-changes (`GET /api/v1/agent-sessions/{id}/repo-changes`, `…/repo-changes/commit`)**

- **AC-377.31** Given a session that changed files in a repository's worktree (not the hub), when repo-changes is
  read, then each repository the session worked in is read by git once (its own repo first), the hub never is, and a
  repository git cannot read is named in `warnings`.
- **AC-377.32** Given a checkout on a branch with commits, staged, unstaged and untracked changes, when git reads it,
  then every file that differs from the fork point is listed with its status, lines, final diff, its commits and
  whether it is uncommitted, and each file's fingerprint changes when its diff does.
- **AC-377.33** Given a session whose calls name a listed worktree (a command run there, a subagent sent there) but
  whose file tools changed nothing there, when repo-changes is read, then that worktree is read; a repo's main
  checkout named in passing is not, nor a text that only starts like a worktree path.
- **AC-377.34** Given a worktree started from another branch, when git reads it, then its base is the branch it was
  started from (its reflog's `Created from`, else an upstream that is not its own pushed copy), the remote's default
  only without either, and nothing without any base.
- **AC-377.35** Given a commit diff is asked, when the file is in one of the session's repositories, then git shows
  what the commit (7–40 hex digits) changed in the file and its name before a rename; an empty diff when the commit
  did not touch it.
- **AC-377.36** Given a commit diff is asked, when the file is outside the session's repositories or git does not know
  the commit, then the answer is not found.
- **AC-377.37** Given a commit diff is asked with a ref (`HEAD`, `origin/main`), an option (`--output=x`), fewer than
  7 or more than 40 hex digits, a relative path or no path, when the route reads it, then it answers 400 and never
  calls the session control; given the adapter is called with an option-like sha, then it refuses.
- **AC-377.38** Given repo-changes is read, when git read a repository, then the session records it in
  `review_targets` (repo, folder, branch, base, fork and head commits, pull request number and URL), kept by the
  store.
- **AC-377.39** Given a recorded worktree that is gone, when repo-changes is read, then it is read from its recorded
  commits in the repo's own checkout (else `origin/<branch>`), named under the old folder, its source `recorded`;
  unless the session now works on that repo elsewhere, then it is left out. Recorded commits git no longer has, or
  that read as options, cannot be read.
- **AC-377.40** Given a branch, when its pull request is read, then it comes from GitHub's REST API (`gh api
  repos/<origin>/pulls -f head=<owner>:<branch> -f state=all -f per_page=1`, the repo read from the checkout's
  `origin`; not `gh pr list`, whose GraphQL a cloud session's proxy refuses), asked
  at most once a minute; when GitHub does not answer, the recorded pull request shows (state `UNKNOWN`); a branch that
  reads as an option names no pull request.
- **AC-377.41** Given migration 0007 (after 0006), when the database is upgraded and downgraded, then `agent_sessions`
  gains `review_targets` (`[]` for existing rows) and loses it again, rows kept.
- **AC-377.42** Given the OpenAPI document, when it is built, then the two repo-changes routes are listed with the
  agent-session paths and are behind the same access check as the others.

### Session review: tests apart, diff colours, discarded files and expanding a diff (AGH-424)

**Code and tests**

- **AC-424.1** Given the Code tab holds test files (under a `tests/`, `test/`, `__tests__/`, `spec/`, `specs/` or `e2e/`
  folder, or named `test_x.py`, `x_test.py`, `x_test.go`, `x.test.ts`, `x.spec.tsx` or `conftest.py`) and other code,
  when it shows, then a control "Show the code and its tests" offers `All n`, `Code n` and `Tests n`, `All` first;
  the code or the tests alone list only those, and the choice is kept in this browser for every session.
- **AC-424.2** Given the split shows one side, when a card in the conversation opens a file of the other side, then
  the list shows that side with the file open; given the Code tab has no tests (or only tests), then it offers no
  split.

**A narrow file list**

- **AC-424.3** Given the file list is narrower than 360px, when it shows, then each file and folder stays on one line,
  cut at its end (never in the middle, never over its neighbour): a folder leads with its own name, where it sits
  dimmed after it; the root line shows only the folder's own name (a worktree's, with the branch icon); a file drops
  its line counts (they are on the open file); every whole name or path shows on hover. Wider, the list is as
  AC-377.11 says.

**Diffs in the file's colours**

- **AC-424.4** Given a diff of a file whose extension names a language the highlighter knows (`.py`, `.tsx`, `.mjs`…),
  when the review, an edit in the transcript, a commit's diff or an item's history compare shows it, then each code
  line is coloured in that language, as a pull request shows it: the old side (context and removed lines) and the new
  side (context and added lines) are each highlighted as one text, so a string or comment across lines reads right;
  only the line's ground and its `+`/`-` sign (not selectable) say added or removed, and the number gutters of changed
  lines carry a stronger tint. Hunk headers and notes are not coloured; a file of an unknown language, a diff with no
  file, or a side past the highlight bounds (ADR 0034) stays plain.
- **AC-424.5** Given highlighted code anywhere (diffs and Markdown code blocks), when it is coloured, then the syntax
  tokens use GitHub's palette (keyword red, function and type purple, string navy / light blue, constant blue,
  attribute and key orange, comment grey), light and dark, each still at least 4.5:1 on `code-bg`.

**Discarded files**

- **AC-424.6** Given a file the session created or changed and then deleted or put back (git lists it nowhere in the
  pull request, or, without git, its changes cancel out), when the review drawer opens, then the file is in its own
  `Discarded` tab, right after `Code`, with the note that none of it goes in the pull request; it leaves the Code tab,
  has no `Viewed` checkbox, and is counted neither in the file and line totals nor in what waits for review (drawer
  and header chip).

**Expanding a pull request's diff**

- **AC-424.7** Given a file's final diff read from git against a base commit, of a file the base has (not one the
  branch added or a discarded one), when it shows, then each hunk header and the end of the diff have GitHub's expand
  buttons in the gutter: a gap of 20 lines or fewer opens whole (`Expand all N hidden lines`), a bigger one 20 lines at
  a time (`Expand 20 lines down` from the hunk above, `Expand 20 lines up` from the hunk below). The revealed lines
  join the diff as context with their real numbers, colours and comments; two hunks merge once the gap between them is
  all shown. The base's file is read once (`repo-changes/file`); while it loads, or when it cannot be read, the diff
  shows as it is, without buttons; a newer diff of the file starts closed again.

**API: one file at a commit (`GET /api/v1/agent-sessions/{id}/repo-changes/file?path=&sha=`)**

- **AC-424.8** Given a file of one of the session's repositories (`path` absolute) and a commit, when it is read, then
  git shows the file as that commit has it (`git show <sha>:<path>`): the full sha, the path and its `text`; `text`
  is null when the commit has no such file, the file is past `REPO_DIFF_MAX_BYTES`, or it is binary (`binary`).
- **AC-424.9** Given the file is outside the session's repositories, or git does not know the commit, when it is read,
  then the answer is not found; given a ref (`HEAD`), an option (`--output=x`), a relative path or no path, then it
  answers 400 and never calls the session control (as AC-377.37).
- **AC-424.10** Given the OpenAPI document, when it is built, then the route is listed with the agent-session paths,
  the third repo-changes read, behind the same access check as the others.

### Session review: one repository at a time (AGH-687)

Validated in the playground (snapshot `20261106T092037Z`). For a picked repository, AC-687.1.2 narrows AC-377.22 (the
repository list) and AC-424.1 (the code and tests split); those ACs still hold with `All repos`.

- **AC-687.1.1** Given the Code tab holds code of two or more repositories, when it shows, then a control "Show the
  code of one repository" offers `All repos n` first (the default), then `<name> n` for each repository with code in
  the tab. `<name>` is the repository's folder, without the worktree after it (`demo-web`, not `demo-web/wt`), never a
  logical or; its hover title is `Only <label> (<branch>): what its pull request has`. The pick lasts while the drawer
  is open; it is not stored.
- **AC-687.1.2** Given a repository is picked, when the Code tab shows, then the file list, its progress, the
  repository list (only that repository and its pull request) and the `All/Code/Tests` split count only that
  repository; the split is not offered when that repository has no tests, or only tests.
- **AC-687.1.3** Given a repository is picked, when a card in the conversation opens a file of another repository,
  then the tab shows that file's repository with the file open; when it opens a code file outside every repository,
  then the tab shows `All repos` with the file open. The pick comes back once the file is closed.
- **AC-687.1.4** Given a repository is picked from the control, when it changes, then the open file is closed.
- **AC-687.1.5** Given the code is in one repository only, when the Code tab shows, then there is no control.

Tests: `FilesPanel.test.tsx` "FilesPanel (one repository at a time)" (AC-687.1.1 to .5); `repoChanges.test.ts`
`repoOf` and `repoName`.

### Session review: the whole window for the code (AGH-842)

Validated in the playground (snapshot `20261114T171258Z`).

- **AC-842.2.1** Given the open file's view switch, then it stays on one line: its counts read `Each change 2` and
  `Commits 3`, without brackets, and against a repository the note reads `Against <base>`, its full sentence in the
  hover title.
- **AC-842.2.2** Given the drawer, when Full window (or `f`) is pressed, then it fills the window as a modal layer
  (`role="dialog"`), the keyboard on Exit full window and kept inside; Escape (or `f`) brings it back, the keyboard on
  Full window, without closing the drawer.
- **AC-842.2.3** Given the drawer, when Wrap (or `w`) is pressed, then long lines wrap instead of being cut; the choice
  is kept in this browser (`ah.chat.files.wrap`).
- **AC-842.2.4** Given a wide drawer with a file open, when Hide the file list is pressed, then the list beside the
  file hides and the button reads Show the file list; the choice is kept in this browser (`ah.chat.files.list.hidden`).
  A narrow drawer, where the list and the file take turns, offers no such button.

Tests: `FilesPanel.test.tsx` "Each change 2" and "Commits 3" in the existing view tests (AC-842.2.1), "FilesPanel
(room for the code)" (AC-842.2.2, .3) and "FilesPanel (hidden file list)" (AC-842.2.4).

### Chat: opening, answers, links and the slash menu (AGH-379)

**Chat (agent session)**

**Where the chat opens**

- **AC-379.1** Given a chat that follows the bottom and has nothing waiting for you, when the earlier entries load a
  frame after the first render, then the chat stays at its latest message and is not detached (the position read
  before the stick-to-bottom hook's first write is not restored).
- **AC-379.2** Given a pending card inside an activity group (a settled, contained entry that becomes the card's
  offsetParent), when the chat opens, then it opens on that card, measured against the scroller, not near the top.

**Links in Claude's replies**

- **AC-379.3** Given Claude's reply names a bare URL at the end of a sentence, when it renders, then the URL is a link
  without the sentence's full stop.
- **AC-379.4** Given Claude's reply names `owner/repo#n`, or `repo#n` for a repo of the project, when it renders, then
  each is a link to that pull request on GitHub; `repo#n` for a repo outside the project stays text.
- **AC-379.5** Given Claude's reply names a ticket of the project's tracker teams, when Linear's workspace is known,
  then the ticket links to it in Linear; else it opens its feature's page here; a ticket of another team, or one no
  feature names without Linear, stays text.
- **AC-379.6** Given Claude's reply names a file of the session's review by its full path, or by a tail that names one
  file only, when it is clicked, then the file opens in the review drawer; a path that is not a file of the review
  stays text.
- **AC-379.7** Given a reply with nothing to link (a fraction, `and/or`), when it renders, then it is left as text.
- **AC-379.8** Given Markdown with a refs finder, when the text names a ref in prose, in a whole code span, or inside
  an existing link, then prose and the whole code span become links and the existing link is kept as it is; an action
  ref renders as a button that opens it in the page.
- **AC-379.9** Given a session whose project tracks team `AGH` and whose Linear workspace is known, when Claude's
  reply names `AGH-7` and your own message names it too, then only Claude's mention is a link (to
  `https://linear.app/<workspace>/issue/AGH-7`).

**Slash menu**

- **AC-379.10** Given the CLI's init lists subagents, when the `/` menu opens, then they follow the slash commands and
  skills, each once, as `/agent-<name>`.
- **AC-379.11** Given the CLI's init names `agents`, when the driver maps it, then the init event carries those
  agents.
- **AC-379.12** Given a `/word` at the caret, when it starts the text or follows a space, then the `/` menu opens on
  it; past the start only when something matches, so a path such as `see /tmp/x` keeps its Enter and sends; picking a
  command inserts it in place.
- **AC-379.13** Given the project's hub catalog, when the menu lists options, then the hub's skills a user may call
  show as `/name` and its agents as `/agent-name` (hooks and model-only skills left out), tagged "hub" ("…, from the
  hub"), first; the session's own commands the hub does not offer follow (a plugin-prefixed copy of a hub item is not
  listed twice).
- **AC-379.14** Given a session in a repo or a worktree, when the workdirs are listed, then each such workdir carries
  the hub's plugin folders (those holding `.claude-plugin/`, real path inside the hub); the hub's own workdir carries
  none.
- **AC-379.15** Given a workdir with the hub's plugins, when a session starts there or is reopened by a message, then
  the CLI is started with those plugins (`plugins: [{type: "local", path}]`); with none, no plugin is passed.
- **AC-379.16** Given the session knows a command or agent only by its plugin name, when a message uses the short name
  (`/change`, `/agent-researcher`), then it reaches the CLI as `/hub-workflow:change` and
  `@agent-hub-workflow:researcher`; a name the session knows as is, an ambiguous or unknown name, and `/agent-` not at
  the start or after a space are left as typed (an unknown `/agent-x` still becomes `@agent-x`).
- **AC-379.17** Given the CLI's `initialize` answer, when its names are read, then `commands` and `agents` are taken
  by `name` and anything missing or malformed is ignored.
- **AC-379.18** Given a hub item in the open menu, when its open icon is clicked or Ctrl/Cmd+Enter is pressed on the
  active option, then its skill or agent page opens in a new tab and nothing is inserted.
- **AC-379.19** Given the menu's options, when they render, then the command column keeps one width and the
  description takes the rest, cut with an ellipsis. (CSS only.)

**Feature detail (record approval)**

- **AC-379.20** Given a spec whose open question lists options under it, when it is opened, then its answer is a
  choice of those options, the one marked `(recommended)` tagged Recommended and picked by default, and picking
  another sends it as the answer (`- Q1 (Cache): On disk`).
- **AC-379.21** Given an open question without options, when it is opened, then the choices are Take the
  recommendation (picked when the record recommends one) or Let Claude decide (picked otherwise), and Other, which
  opens a box for a free answer ("Your own answer to Q…") and focuses it.
- **AC-379.22** Given an option list in the record, when it is read, then each nested item gives a label, a
  description and whether it is recommended; a wrapped line continues the last option; the marked option is the
  recommendation when the prose names none, and the prose wins otherwise.
- **AC-379.23** Given the chat's option row moved to the shared components, when a chat question card is answered,
  then it behaves as before (option, Other text, Recommended tag).
- **AC-379.24** Given the requirements analyst's template, when a hub is rendered, then it asks for one list item per
  question and, when the answer is a choice, 2 to 4 options as a nested list with the recommended one marked; the
  rendered goldens and lock hashes match.

### Background agents and session names (AGH-380)

**Sessions engine (core, claude_sessions)**

- **AC-380.1** Given the SDK sends `task_started`, when it is mapped, then it becomes a running task record (task id,
  description, the calling tool use, the CLI's `task_type`).
- **AC-380.2** Given a `task_notification` with completed, failed or stopped, or a `task_updated` with killed, when it
  is mapped, then the task's end is recorded (killed reads stopped); a `task_updated` that is not terminal or names no
  task, and `task_progress`, map to nothing.
- **AC-380.3** Given a `task_updated` saying `running` (a finished agent resumed by a message), when it is mapped,
  then the task runs again.
- **AC-380.4** Given an idle session with a task running, when the idle limit passes, then the session is not ended;
  the idle timeout counts from the last task's end.
- **AC-380.5** Given the live-session limit is reached and the only idle session has a task running, when a new
  session is started, then that session is not ended to free a slot (the start is refused).
- **AC-380.6** Given a running task, when it is stopped, then the CLI is asked to stop it (the SDK's `stop_task`); a
  task not running here is left alone, with no error.

**API**

- **AC-380.7** Given a session, when `POST /agent-sessions/{id}/tasks/{task_id}/stop` is called, then it answers 202
  with the session and calls the control's stop once; an unknown session answers the 404 problem; without session
  control it answers not implemented.
- **AC-380.8** Given the stop route, when it is called without the session cookie, with a wrong cookie or one of
  another port, without the server's own Origin (missing, foreign, cross-site), with a body that is not JSON, or in
  container mode with sessions off, then it is refused before any port is called, as the other session write routes
  are.
- **AC-380.9** Given a task id that is not 1-64 of `[A-Za-z0-9_-]`, when the stop route is called, then it is refused
  and no port is called.
- **AC-380.10** Given the OpenAPI document, when it is built, then the stop route is one of the agent-session paths
  (18).

**Chat (agent session)**

- **AC-380.11** Given an idle session with background tasks running, when the header shows its status, then it reads
  "Background · N agents" (and ", N commands" for commands), not Idle.
- **AC-380.12** Given an idle session with tasks running, when the live bar shows, then it lists them oldest first as
  working in the background ("Running in the background: 1 command"), its timer from the oldest task's start; once
  every task ended, or the process exited, the bar is gone.
- **AC-380.13** Given tasks ran, when the header chip shows, then it reads "Background tasks, N running" (else "N
  done") and is hidden with none; clicking it, or the live bar between turns, opens the Background drawer.
- **AC-380.14** Given the Background drawer, when it opens, then it lists the running tasks (agents with their calls
  so far, commands) and folds the ended ones under Completed with their status; Esc closes it.
- **AC-380.15** Given a running task in the drawer, when Stop is clicked, then `POST …/tasks/{task_id}/stop` is sent
  with an empty JSON body and the button waits for the task's end; a failed stop says "Could not stop it"; without a
  way to stop (cloud, ended) no Stop is offered.
- **AC-380.16** Given a finished agent resumed by a message, when its task runs again, then it reads as running from
  that moment.
- **AC-380.17** Given tasks run, or one ended since the last message, when the conversation ends, then a card after
  the last entry says it ("2 background tasks done, 2 running", "1 background command running") and opens the drawer;
  with nothing new it is hidden.
- **AC-380.18** Given a log without task records, when it holds a background `Agent` call (`run_in_background`) and
  its subagent's calls, then the agent reads as running until its last call is a SubagentHandback (completed), a
  TaskStop of its agent id (stopped) or the process restarts (stopped); a SendMessage to it after its end runs it
  again; a recorded task is counted once.
- **AC-380.19** Given the stream, when task records arrive, then the chat listens for them (every record kind of the
  API is streamed, checked at typecheck).

**Session names (sessions list, session detail, chat header)**

- **AC-380.20** Given a session whose label has a ticket, when it is named, then it reads `<ticket>: <what>`: the
  ticket's title once read, else the hub feature's slug for the ticket, else what the branch or worktree says after
  the whole ticket id, else Claude's title; without a ticket, the title rule is unchanged.
- **AC-380.21** Given the sessions list, when a row is on a ticket a feature works on, then it is named by the
  feature's slug, the feature shows as a label that opens its panel, and the list never reads the feature's tickets
  (no `/tickets` request); a title already in the cache names it.
- **AC-380.22** Given the session detail of a session on a ticket, when it opens, then the feature's tickets are read
  once and the heading reads the ticket's title, with the feature label linking to its panel.
- **AC-380.23** Given a chat whose observed twin is on a ticket, when it opens, then its header and breadcrumb read
  the ticket's name from the twin's label (the title once read) and show the feature label.

### Chat redesign: reading anatomy and composer (AGH-422)

Design: [control-plane/specs/20-chat.md](control-plane/specs/20-chat.md#reading-anatomy). It amends the Layout,
Streaming, Messages and Stop items above where they differ (the column, the caret, the action row, the buttons).

- **AC-422.8 Reading anatomy.** Given a chat, then it reads on `surface` in a 768 px column (`chat-column`, gutters
  24 px, 32 px from a 1600 px container): Claude's prose flows without a bubble or avatar and stops at 68ch (code,
  tables and cards take the column), at `reading` 15/24 when the chat is at least 560 px wide and 14/22 narrower;
  your turn is a `surface-turn` card at `radius-2xl` (16 px), right-aligned, at most 85% of the column (90% narrow);
  turns keep a 12/24/32 rhythm (16/24 narrow). The time and Copy row lies over the gap under its message on hover
  or focus (in flow under `hover: none`); thinking, the recap and the review bubble lose their coloured left bars;
  the review avatar loses its hard-coded colour; no chat text is under 12 px; the transcript's last 24 px fade under
  the composer (a transparency mask, no colour). Text on `surface-turn` reads at 4.5:1 in both themes.
- **AC-422.9 Floating composer.** Given the composer, then it is one card (`surface-overlay`, `radius-2xl`, a soft
  border, the focus shown by an accent-tinted border and halo) that stacks what rides with the message (the Discuss
  references, the images), the message across its full width (one line to start, growing), then one row of
  controls: the round "+" and the mode and model pickers on the left, round Stop and Send on the right, named
  "Stop" / "Send" for screen readers and in their tooltips ("Stop (Esc)"). The send keys show under the card only
  while it has focus (the warnings always).
- **AC-422.10 One loop.** Given a turn running, then the chat's only looping motion is the live pulse at
  `dur-pulse` (2 s): the streaming caret is a breathing dot, the working row, the live bar and the running activity
  line use it, and the running activity line has no spinner.
- **AC-422.11 Pickers sized to their value.** Given the composer's mode and model pickers, then each is as wide as
  the value it shows (the native select lies invisible over it, still the keyboard and screen-reader control), reads
  as quiet text with a caret, and shows focus as the hover capsule, with no ring left after a click.
- **AC-422.12 Tall images.** Given a tall or wide image in the composer or in a sent message, then its thumbnail
  keeps its 72 px tile (cropped, top first), and a sent screenshot shows at most 320 px of its top; the lightbox shows
  it whole.

### Chat redesign: the full chat's header (AGH-422)

Design: [control-plane/specs/20-chat.md](control-plane/specs/20-chat.md#full-chat-header). It amends AC-265.10 (the
chip's wording and shape), AC-380.13 (the Background chip shows only while tasks run) and AC-380.23 (the breadcrumb
no longer repeats the name).

- **AC-422.13 A toolbar on the window, a heading in the column.** Given the full chat, then its header is two parts:
  row 1, on the page's gutters, the breadcrumb by containment (`Portfolio › <project> › Session <short id>`, the
  project a link, the id mono), the folder when it differs from the project, then one quiet set of small buttons;
  under it, in the reading column, the session's title on its own line (20/28, cut with an ellipsis, the whole name
  in its `title`) and under the title, in small text, the status, the feature and the cost. Neither row wraps. The
  mode and model live only on the composer; the todo list sits with the live bar above the composer; the Steps chip
  leaves the header (the live bar and `Ctrl/Cmd+Alt+.` open Steps).
- **AC-422.14 Actions.** Given the header's buttons, then they are, in order: the running background tasks, "Open
  timeline" (a ghost link to the session detail; "No timeline yet" with its reason in a focusable tooltip when the
  hooks never reported the session), Review changes and the session menu. The menu holds links ("Open timeline" when
  the width hides it, "Open cost details" to the session detail's Cost tab) above Fork, Close and Delete. Below a
  1100 px page Review changes drops its line counts and Background its label; below 960 px "Open timeline" moves into
  the menu and the folder hides.
- **AC-422.15 Cost.** Given the header, then the cost reads "Cost $13.24 · estimated", and its focusable tooltip
  holds the precise amount ("$13.2405 · Estimated from transcript"), the tokens and the turns; before a turn finishes
  it reads "Cost —" and says why. The Discuss panel shows the amount only.
- **AC-422.16 Background tasks.** Given background tasks, then the header's button shows only while one runs; once
  all are done, the session menu offers "Background tasks · N done", and the card at the conversation's end hides
  while the live bar already says what runs in the background.
- **AC-422.17 Review changes.** Given changed files, then Review changes is the header's only bordered button while
  files wait ("Review changes +a −r · N to review", or "· N of M to review", only the count tinted), and ghost once
  all are viewed ("· M files" and a check); with Claude's own files only it reads "· No code changes". Its accessible
  name is unchanged.

### Chat redesign: the sessions rail and the side columns (AGH-422)

Design: [control-plane/specs/20-chat.md](control-plane/specs/20-chat.md#sessions-rail).

- **AC-422.18 Sessions rail.** Given the full chat, then a 260 px rail named "Sessions" sits left of it, as chat apps
  list conversations: "Waiting for you", then "Open", then "Recent" (the 20 newest ended), newest first in each, each
  group with its count; each row is the session's status dot (its word for screen readers and in the row's tooltip),
  its name and, under it, chips for its project (across projects), its ticket and the feature that plans it; the
  current session reads as selected (`aria-current="page"`), the others link to their chat; "All" opens Sessions.
  The page never scrolls past its own height: only the transcript and the rail's list scroll.
- **AC-422.19 Filter.** Given the rail's filter, when the owner types, then it narrows the rows by name, project,
  folder, ticket or feature and drops empty groups ("No session matches."); Escape clears it.
- **AC-422.20 Named as the header names it.** Given a session whose observed twin is on a ticket, then its row reads
  the ticket's name (`ACME-12: Export orders as CSV`) as the chat's header does, else Claude Code's title, else its
  last prompt on one line, else "Untitled session"; its ticket and feature chips come from the observed sessions and
  the hub's features (the 200 newest observed sessions, one read).
- **AC-422.21 Folds.** Given the rail, when "Hide sessions" is pressed, then it folds to a 48 px strip of the open
  sessions' status dots (their names for screen readers and in tooltips), and the choice is kept per browser
  (`ah.chat.rail`).
- **AC-422.22 Side columns in the chat's style.** Given the app's sidebar and the rail, then both take the chat's
  vocabulary: soft rounded rows (`radius-xl`), a filled current item instead of an outline, more room, no hard lines;
  the columns step in by tone (the sidebar on `bg`, the rail on `surface-sunken`, the chat on `surface`). The rail's
  filter is a small capsule with the composer's focus halo, and its tags are soft pills.

### New session: the first prompt in the chat's card (AGH-421)

New session (`sessions-list/NewSessionDialog.tsx`, also opened by a shake and by Fork…) writes its first prompt in
the same message card as the chat, so a session starts with what a message can carry. It amends the dialog of AGH-248
(no Options section) and AC-266.3 (the shake's screenshot is a thumbnail in the card, not a checkbox).

```
New session                                                     (x)
Where   [▣ agent-hub ▾] › [⌂ agent-hub-hub (hub)            ▾]
Prompt
+----------------------------------------------------------------+
| [shot] [img] [notes.md 2 KB x]          <- attachments row      |
| What should Claude do? Type / for the folder's skills           |
|                                                                 |
| [+ Attach]  [⛨ Ask before edits ▾] [▣ default ▾]                |
+----------------------------------------------------------------+
Without a prompt the session waits for your first message. Ctrl+Enter or ⌘+Enter starts it.
Ask before edits. Claude asks before each edit or command. Paste or drop images, PDFs and text files.
Skills  [/change] [/review]
                                          [Cancel] [↑ Start session]
```

- **AC-421.1 One card, top to bottom.** Given New session, then it reads Where (the project, then the working folder,
  as pills), then "Prompt" over the chat's message card (`.as-composer`, at the dialog's softer radius, its box at
  least 84 px tall and focused), then the hints, the skills and the actions; the dialog is up to 640 px wide and has
  no Options section. A fork shows what it forks in place of Where.
- **AC-421.2 Images and files with the first prompt.** Given the card, when images, PDFs or text files are pasted in
  the box, dropped anywhere on the card or picked with Attach ("Attach a file"), then they show in the card's
  attachments row ("Attached to the first prompt": thumbnails and chips, each removable, an image opens to be marked
  up) and go with the first prompt as `screenshots[]` and `files[]` (AC-419.5), with the chat's limits and refusals
  (AC-266.6, AC-419.8); the placeholder says what to do with them.
- **AC-421.3 Attachments need a prompt.** Given anything attached and an empty prompt, then Start session is off and
  says "Write a prompt to send the attachments.", the hint under the card warns "The attachments go with the first
  prompt: write one.", and Start waits while a file is still being read ("Wait for the files to be read.").
- **AC-421.4 The folder's skills on `/`.** Given a folder with skills, when `/` is typed in the box, then the chat's
  `/` menu lists them (opening under the card); Enter or Tab inserts the one picked, Esc closes only the menu (the
  dialog stays open) and Enter never starts the session. The skill buttons under the card still put a `/skill` in
  front of the prompt.
- **AC-421.5 Mode and model in the card's bar.** Given the card, then its bar holds Attach and the mode (never
  bypass; Auto in every app, preselected only in the playground, ADR 0059) and model pickers as the chat's pills,
  each as wide as the value it shows (the native select invisible over it, AC-422.11), as is the project pill under
  Where; a line under the card reads
  the mode and what it does ("Plan. Claude plans first and asks you to approve the plan."). "Other model id…" opens
  the Model id field below, and an invalid id says "The model id is not valid." on Start.
- **AC-421.6 The shake's screenshot in the row.** Given a shake opened New session with a capture, then the capture
  leads the attachments row ("Screenshot of the screen you shook"), opens to be marked up (the marked copy is the one
  sent as `screenshot`), and "Remove Screenshot of the screen you shook" drops it, offering "Attach the screenshot
  again"; when the capture failed, the dialog says "No screenshot was taken" and attaches nothing.
- **AC-421.7 The chat shows them.** Given a session started with images, when its chat opens, then the first
  prompt's bubble shows the capture, then the images added (kept by this browser for the log's first record, as
  Discuss does, AC-419.13).

### Chat side panels (AGH-423)

The chat's side drawers (Activity, Steps, Background, the review) close on a click outside them, the Steps drawer
reads as a timeline, and an expanded tool call reads like a terminal. The tool call body's design: what changes is
the Bash input (description above a wrapped `$` line, bash-coloured, Copy) and the text result (JSON reformatted in
the JSON viewer, `path:line:` coloured, wrapped, a line count, Copy, "No output"); the card head, states, the diff
(its gutters keep their sideways scroll), the 10,000-character cut and `StoredCopyLabel` stay. It reuses
`CopyButton compact`, `JsonViewer` and the lazy highlighter of ADR 0034, moved out of `Markdown.tsx` into the shared
`useHighlight(text, lang, enabled)` hook (same bounds, same plain fallback); the hljs colour rules apply to any
`.hljs` element. No new token. The JSON and grep shapes are read from the text itself (a `JSON.parse`, a line
pattern), not by lowlight guessing a language, so ADR 0034's "no auto-detection" rule for code blocks is kept.

**Drawers**

- **AC-423.1** Given a drawer is open (Activity, Steps, Background or the review), when the reader clicks space
  outside it that has no action of its own (a message's text, the empty column), then the drawer closes; Escape and
  its Close button stay the other ways out.
- **AC-423.2** Given a drawer is open, when the click is inside it or on its resize edge, in a dialog or menu over
  the page, on something with its own action (a button, a link, the composer, a tab), or ends a text selection, then
  it stays open.
- **AC-423.3** Given the Steps drawer was closed by a click outside it, when the chat is loaded again, then it stays
  closed (`ah.chat.steps`); before the turn has a step there is no Steps drawer to close.

**Steps drawer**

- **AC-423.4** Given the Steps drawer lists a call, then it shows the tool's icon on the thread, what the call is for
  in Claude's words (a command's `description`, a subagent's task) with its command or path in mono below it, or the
  tool's name and its summary when there is no description; a thought shows a light bulb.
- **AC-423.5** Given a call failed, was denied or runs, then its state reads calmly at the row's end: "Failed" or
  "Denied" with the state's icon in the subtle tone (never red), or a spinner with the running time.
- **AC-423.6** Given a call with output, then the output folds behind one line ("Output · N lines", "Error output ·
  N lines") opened on its first lines for a failed call and closed otherwise; "Show all N lines" shows the rest and
  "Show less" folds it back; a call whose result reads as one digest ("Read 120 lines") shows the digest, no fold.
- **AC-423.7** Given a turn runs, when the Steps drawer shows its live strip, then the strip names the call running
  now beside the headline.

**Tool call body (the Activity drawer's expanded call)**

- **AC-423.8** Given a Bash call is expanded, then its input reads "Command" with its description above (when it has
  one) and a terminal line: a `$ ` the screen reader skips, then the command coloured as bash and wrapped, never
  scrolled sideways; "Copy command" copies the command without the `$`.
- **AC-423.9** Given a call's text result is a JSON object or array (after trimming, it parses, under 64 KiB) and not
  an error, then it shows in the JSON viewer and its label reads "Result · JSON", with no character cut.
- **AC-423.10** Given a text result where at least 80% of the non-empty lines read as grep output (`path:line:text`,
  or `path-line-text` for context lines), then each such line shows its path and line number in their own colours,
  colons kept; other output stays plain.
- **AC-423.11** Given a text result, then it wraps like a terminal, its label carries the line count ("1 line",
  "12 lines") and "Copy result" copies the whole text; an empty one reads "No output"; an error's label carries the
  failed icon before "Error".

### Effort and Ultracode (AGH-681)

A session runs at an effort (`low`, `medium`, `high`, `xhigh`, `max`; none leaves it to the CLI, which picks by
model) and with Ultracode on or off (Claude may run workflows of many agents on its own). Both are chosen at start
(`POST ""`) or while it runs (`POST /{id}/settings`), stored on `agent_sessions` (`effort`, migration 0011;
`ultracode`, migration 0012) and kept when it reopens. Fable joins the model aliases. These are the backend halves;
the menus are the web app's. AC-681.9 and AC-681.10 are for the owner to confirm.

- **AC-681.1 Effort at start.** Given `POST ""` with an effort, then `claude` starts with `--effort <level>` and the
  session shows it; without one, no `--effort` goes and the CLI picks; any other value is a 422 and nothing starts.
  Tests: `test_starts_with_effort_and_ultracode_when_created_with_them`,
  `test_leaves_effort_to_cli_when_created_without_effort` (core `test_control.py`),
  `test_takes_effort_when_level_known` (`test_driver.py`), `test_refuses_settings_and_create_when_effort_unknown`
  (`test_agent_session.py`), `test_passes_effort_only_when_spec_names_it` (`test_options.py`),
  `test_sends_effort_and_ultracode_to_cli_when_started_and_changed` (claude_sessions contract),
  `test_starts_with_effort_and_ultracode_when_create_names_them` and
  `test_refuses_effort_without_driver_call_when_effort_unknown` (api integration).
- **AC-681.2 Effort while it runs.** Given a live session, when `POST /{id}/settings {effort}` is called, then the
  driver sends the CLI's `apply_flag_settings` control request (`effortLevel`), applied from its next request to the
  model, the session stores the effort and a `settings` record logs it; effort alone is a valid body, an empty one is
  not. Tests: `test_passes_effort_to_driver_and_stores_it_when_settings_change`,
  `test_logs_settings_once_when_effort_and_ultracode_changed_together` (core),
  `test_accepts_settings_when_only_effort_or_ultracode_given`, `test_refuses_settings_when_empty_or_bypass`
  (`test_agent_session.py`), `test_answers_success_when_flag_settings_applied` (stub CLI),
  `test_sends_effort_and_ultracode_to_cli_when_started_and_changed`,
  `test_changes_effort_and_ultracode_when_settings_posted` (api).
- **AC-681.3 Effort kept.** Given a session set to an effort, when it ends and a message reopens it, then `claude`
  starts again with the stored effort (`agent_sessions.effort`). Tests:
  `test_reopens_with_stored_effort_and_ultracode_when_message_sent` (core),
  `test_keeps_effort_and_ultracode_when_created_and_updated` (store contract),
  `test_keeps_sessions_when_effort_and_ultracode_added_and_dropped` (migrations).
- **AC-681.8 Upgrade over the playground's columns.** Given a database whose `agent_sessions` already has `effort`, or
  `ultracode`, or both, before `alembic_version` reaches 0011 (made by the playground's copies of the migrations),
  when it upgrades to head, then each migration skips a column that exists and each column is there once; a
  database the playground took to 0012 is already at head (same ids) and stays as it is; downgrading drops both. Offline (`--sql`) the columns are always added.
  Tests: `test_adds_each_column_once_when_effort_already_exists`,
  `test_adds_each_column_once_when_effort_and_ultracode_already_exist`,
  `test_adds_each_column_once_when_ultracode_already_exists`,
  `test_keeps_sessions_when_effort_and_ultracode_added_and_dropped` (`test_migrations.py`).
- **AC-681.9 Ultracode (owner to confirm).** Given `POST ""` with `ultracode: true`, then `claude` starts with
  `--settings {"ultracode": true}` (the CLI has no flag for it); given `POST /{id}/settings {ultracode}`, then the
  driver sends `apply_flag_settings` (`ultracode`), the next turn follows it and a `settings` record logs it; the
  session stores it and a reopened one keeps it; a new session starts with it off unless the request turns it on
  (the server never carries it from one session to another). Tests:
  `test_starts_with_effort_and_ultracode_when_created_with_them`,
  `test_turns_ultracode_off_and_on_through_driver_when_settings_change`,
  `test_reopens_with_stored_effort_and_ultracode_when_message_sent`,
  `test_leaves_effort_to_cli_and_ultracode_off_when_spec_names_neither`,
  `test_passes_ultracode_setting_only_when_spec_turns_it_on`,
  `test_sends_effort_and_ultracode_to_cli_when_started_and_changed`,
  `test_changes_effort_and_ultracode_when_settings_posted`.
- **AC-681.10 Fable (owner to confirm).** Given the model aliases, then they are `default`, `opus`, `fable`,
  `sonnet` and `haiku`, and `fable` is accepted wherever a model is. Tests: `test_offers_fable_when_model_aliases_listed`
  (`test_driver.py`), `test_starts_with_fable_when_create_names_the_alias` (api).

## Invariants

- The platform implements no agent loop and calls no model; the children are the user's own `claude` with its own
  login. No platform code reads a token or opens `~/.claude/.credentials.json`.
- A child's environment is `hub web`'s own plus `AGENT_HUB_WEB_URL` (the bound address) and
  `AGENT_HUB_WEB_SESSION=1`; never the token or the cookie name. Its stderr is discarded; no shell is used anywhere.
- `AGENT_HUB_WEB_SESSION=1` only keeps a guard ask an ask in `auto`: a deny stays a deny and nothing becomes an allow.
  The guard and the deny rules beat the hub's allow rules a session gets. `hub web` never writes `~/.claude.json` (no
  trust entry); a test under `tests/e2e` checks that no source names it.
- A session gets the hub's allow rules from the hub's two settings files only, never from a repo, a worktree or
  `~/.claude`; an investigation or a discovery gets neither those rules nor the workspace folders.
- Never a bypass mode (`bypassPermissions`, `dontAsk`); `auto` is accepted and offered by every app
  ([ADR 0059](../adr/0059-auto-mode-offered-in-every-app.md)), preselected only by the dev app of `make playground`
  ([ADR 0036](../adr/0036-live-playground-and-auto-mode.md)); never a path from the browser.
- A session or subagent that another session starts, or that the server starts for itself, never starts in a mode
  more permissive than `default`: the workflow engine's agent nodes and the Linear MCP client run `claude -p` in
  `dontAsk` (the CLI refuses what is not allowed and never asks), the server's investigation session starts in
  `default`, and the rendered agents set no `permissionMode`, so a subagent takes its parent's mode; `acceptEdits`
  and `auto` reach a `hub web` session only as the user's own choice (the bullet above), and `hub bench` sessions
  (`acceptEdits`, in a benchmark case's throwaway checkout) are outside this rule.
- Stored text is redacted; the live view is not; no log line, problem detail or metric holds conversation text.
- Every request and decision is a record; an unanswered request is a deny, never an allow. A live session ends each
  request with exactly one `permission.decision` (the owner's answer, the deadline, an interrupt, the session's end
  or the CLI cancelling it), `by: server` when `hub web` went down with it open; a later answer is refused
  (`answered`) and never reaches another request, so a reopened session's new request is a new card.
- No `claude` survives `hub web`; session control is off in the container (`AGENT_HUB_IN_CONTAINER=1`). A session busy
  or waiting when `hub web` went down reopens at the next start, at most once per stop and never past
  `--sessions-max`; an idle one stays ended (ADR 0071).
- The token is never on a command line: `--open` hands the browser a mode-0600 `file://` page that redirects to the
  token URL, removed when `hub web` stops.
- A workdir is listed only when its real path is owned by the current user and not group- or world-writable; the hub
  registry writes (`POST`/`DELETE /hubs`) need this server's exact `Origin`.
- "Always allow" applies only an `addRules` suggestion with behaviour `allow` and destination `localSettings`; every
  other suggestion is dropped before it is stored or shown, and refused (422). A guard ask carries no suggestion.
- `claude_agent_sdk` is imported only by `claude_sessions`; core never imports it; `cli` never imports the adapter.

## Decisions

- [ADR 0031](../adr/0031-driving-claude-code-sessions-from-the-app.md): the engine, the token, the data exception,
  the cloud link-out; partially supersedes ADR 0017, 0019 and 0022.
- [ADR 0033](../adr/0033-sessions-and-chat-interaction-model.md): the chat's interaction model and the one Sessions
  screen that lists driven sessions with the observed ones.
- [ADR 0034](../adr/0034-syntax-highlighting-in-the-chat.md): syntax highlighting of completed code blocks with
  lowlight, rendered without an HTML path.
- [ADR 0046](../adr/0046-read-only-discovery-sessions.md) (proposed): the `read_only` tool profile of a discovery
  session.
- [ADR 0070](../adr/0070-hub-web-sessions-guard-asks-and-permissions.md) (proposed): guard asks as owner cards in
  `auto`, and the workspace folders and hub allow rules a session gets.
- [ADR 0071](../adr/0071-sessions-reopen-after-hub-web-restart.md) (proposed): sessions busy or waiting when `hub web`
  went down reopen on their own at the next start; partially supersedes ADR 0031's lifecycle line.
- [ADR 0019](../adr/0019-metadata-only-events-and-redaction.md): the redaction rule set the stored copy uses.
- [ADR 0024](../adr/0024-learning-actions-from-the-app.md): off in the container, as hubs are read-only there.

## Residual risks

- Cookies are not port-scoped on http: another local server on `127.0.0.1` (any port) receives the
  `agent_hub_<port>` cookie from the browser and could replay it here. The cookie lives for one launch only.
- The hook-observed copy of a session (the event store, the Phase 2 routes such as `/sessions/{id}/events` and
  Approvals) is readable without the token, like every route outside `/api/v1/agent-sessions/**`; it is metadata
  only (ADR 0019), never the drive log's conversation text.

## Open questions

- Firefox and WebKit: whether a same-origin `EventSource` sends an `Origin` (only Chromium is verified).
- The cloud follow-up: on once an owner run records the CLI's JSON answer (capability `cloud_followup`).
- The `/skill` list reads `<workdir>/.claude/skills/*/` names until the skills route of AGH-164 can serve it.
