# 0071. Sessions busy or waiting for the owner reopen on their own when hub web comes back

- Status: proposed
- Date: 2026-12-04
- Deciders: José Henrique Roquette (AGH-904: decisions D8, D14, D17 and amendments A2, A3, 2026-12-04)
- Partially supersedes: [ADR 0031](0031-driving-claude-code-sessions-from-the-app.md), its **Lifecycle** line
  "nothing survives the server; a session left open by a crash is marked ended at the next start and can be resumed"
  and its consequence "sessions live and die with `hub web`; resume is the way back after a restart", for sessions
  that were busy or waiting for the owner when `hub web` went down (0031 is not edited; an idle session keeps it)

## Context and Problem Statement

In AGH-894 the cloud environment killed `hub web` at its 2-hour background-task limit. The session it drove was
running `make check`; it died with `hub web`, and nothing brought it back until the owner noticed and sent a message.
A session waiting for the owner's answer on a card is lost the same way: the answer has nowhere to go.

Today `SessionRuntime.start` first runs `end_unfinished`, which marks every non-terminal row `ended /
server_stopped`; a clean stop (`shutdown`) ends each live session the same way. After either, the row no longer says
whether the session was busy or waiting. A message to an ended local session reopens it in place (AGH-262), so the
mechanism to resume exists; what is missing is the decision to use it without the owner.

Research (R5, R6, verified on claude 2.1.336) found: the CLI child exits when `hub web` is killed; on `--resume` the
CLI replaces a parked request with a synthetic "Tool call interrupted" result and does not ask again; the row keeps
`running` or `waiting_permission` after a SIGKILL until `end_unfinished` runs.

Which sessions reopen on their own after `hub web` comes back, how does `hub web` know them, and how does a session
learn what it lost?

## Decision Drivers

- No owner action for a session that was working or waiting for the owner.
- An idle session with nothing pending stays ended, as today; a message reopens it.
- No database migration (the migrations folder is a guarded path, and the facts already sit in the log).
- An answer applies only to the request it answers; a click on an old card never answers a new one.
- A restart during a reopen does not send the message twice.

## Considered Options

1. **Read who reopens from the rows and the log, with no new column; reopen in place with a message from `hub web`.**
2. A new column on `agent_sessions` (the status before the stop), written by `shutdown` and kept by
   `end_unfinished`.
3. A supervisor process outside `hub web` that keeps the sessions alive across its restarts.

## Decision Outcome

Chosen option: **option 1**, because the log already holds every fact needed and it needs no migration.

- **Which sessions.** A local session is reopened when `hub web` was stopped while it was:
  - **waiting**: a `permission.request` with no `permission.decision`, or a row status `waiting_permission`;
  - **busy**: a row status `running`, or a `task` record started with no end.
  - After a **clean stop**, `shutdown` writes the state before the stop in the `close` record's new field
    `before` (`waiting`, `busy` or `idle`); a session whose last record is that `close` with `before` `waiting` or
    `busy` is reopened at the next start.
  - After a **crash**, `hub web` reads the non-terminal rows and their logs **before** `end_unfinished` ends them.
- **Closing what was open.** Each request left with no decision is closed with a `permission.decision` record
  `by: server`, shown as "Denied: hub web went down". Every request thus ends with exactly one decision record.
- **Reopening.** In place (same id, same log), through the existing reopen path (`--resume`), at most
  `--sessions-max` sessions, waiting ones first, then by latest activity. Each reopened session gets one message from
  `hub web`, logged as `user.message` `by: server` and shown in the chat as from `hub web`, not the owner:
  - busy: "hub web went down at HH:MM; the running command <x> was lost; carry on from there", where `<x>` is the
    last tool call with no result, or "none";
  - waiting: the same first part, then the question or call it was waiting on, and "ask it again". The agent's new
    request is a new card with a new id; the old card stays closed.
- **What cannot reopen stays ended.** A session whose conversation Claude no longer lists, or over the limit, stays
  ended; an `error` record says why (D17).
- **Once only.** A session is a candidate only while its last records are the stop's; the reopen message is the
  first record after them, so a second restart does not send it again.
- **The token.** No change to tokens. Without `--token-file`, `hub web` says at start, in the terminal, that open tabs
  need the new address; the cloud playbook says to run it with `--token-file`.

### Consequences

- Good: a session working or waiting for the owner survives a `hub web` restart or kill with no owner action.
- Good: no migration and no new column; the facts come from records the log already keeps.
- Good: the reopen and the lost command are records in the log (auditable).
- Bad: the command that was running is lost; the agent is told and decides whether to run it again.
- Bad: the agent asking again is model behaviour; the test fixes the message, not the agent's answer.
- Bad: at start `hub web` reads the logs of the sessions a crash left open (bounded by the log caps: 50,000 records a
  session), before it serves.
- Bad: a session reopened by a restart counts against `--sessions-max` like any other.

### Why not the others

- **Option 2.** It writes under the guarded migrations path for a fact the log already holds, and still needs the log
  for "a task with no end".
- **Option 3.** Out of scope in the brief; the playbook documents how to run `hub web` outside the 2-hour limit.

## More Information

- AGH-904 spec (AC-13 to AC-15, D8, D14, D17, A2, A3) and research (R5, R6).
- [ADR 0031](0031-driving-claude-code-sessions-from-the-app.md): the lifecycle line this ADR narrows.
- `docs/design/agent-sessions.md`, "Commands and time" and "Invariants"; `docs/API.md`, "Agent sessions" (the `close`
  body's `before`, `user.message` `by: server`).
