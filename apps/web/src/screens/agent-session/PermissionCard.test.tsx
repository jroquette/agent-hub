import { readFileSync } from "node:fs";
import { join } from "node:path";

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApiProblem } from "../../lib/api";
import { fmtDateTime } from "../../lib/format";
import { AppShell } from "../../shell/AppShell";
import {
  aLogRecord,
  aPage,
  aPermissionRequest,
  aProjectSummary,
  anAgentSession,
  at,
  renderWithApi,
} from "../../testing/builders";
import { seriousViolations } from "../../testing/axe";
import { PermissionCard, type PermissionAnswer } from "./PermissionCard";
import {
  applySnapshot,
  initialTranscript,
  reduceTranscript,
  type StreamItem,
  type PermissionView,
} from "./model";

/** The view of an open request as the reducer builds it from `GET /{id}` (raw, memory). */
function aView(overrides: Parameters<typeof aPermissionRequest>[0] = {}): PermissionView {
  const open = aPermissionRequest(overrides);
  const state = applySnapshot(initialTranscript(), anAgentSession({ open_permission: open }));
  const view = state.permissions[open.request_id];
  if (!view) throw new Error("no view");
  return view;
}

function open(
  request: PermissionView,
  onAnswer = vi.fn<(answer: PermissionAnswer) => Promise<void>>(() => Promise.resolve()),
) {
  const view = render(<PermissionCard request={request} onAnswer={onAnswer} />);
  return { ...view, onAnswer, card: screen.getByRole("region") };
}

describe("PermissionCard (permission)", () => {
  it("shows what the call is for above the command and keeps key hints out of button names", () => {
    const { card } = open(
      aView({ input: { command: "git status", description: "Show the working tree" } }),
    );

    expect(within(card).getByText("Show the working tree")).toBeInTheDocument();
    expect(within(card).getByText("Waiting for you")).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Allow once" })).toBeEnabled();
    expect(within(card).getByRole("button", { name: "Deny" })).toBeEnabled();
  });

  it("wraps the command, cuts the Always allow rule to one line and shows the key hints only on focus", () => {
    const { card } = open(aView());
    const css = readFileSync(
      join(process.cwd(), "src/screens/agent-session/agent-session.css"),
      "utf-8",
    );
    /** The declarations of the block whose selector is exactly `selector`. */
    const rule = (selector: string) => {
      const start = css.indexOf(`\n${selector} {`);
      return start < 0 ? "" : css.slice(start, css.indexOf("}", start));
    };

    // The hints are decoration: aria-hidden, and shown by CSS only while the card has focus.
    const hints = card.querySelectorAll("kbd.as-perm-kbd");
    expect([...hints].map((hint) => hint.textContent)).toEqual(["A", "D"]);
    hints.forEach((hint) => {
      expect(hint).toHaveAttribute("aria-hidden", "true");
    });
    expect(rule(".as-perm-kbd")).toMatch(/display: none;/);
    expect(rule(".as-perm:focus .as-perm-kbd")).toMatch(/display: inline-flex;/);
    expect(rule(".as-perm-command")).toMatch(/white-space: pre-wrap;/);
    expect(rule(".as-perm-command")).toMatch(/overflow-wrap: anywhere;/);
    expect(rule(".as-perm-rule")).toMatch(/white-space: nowrap;/);
    expect(rule(".as-perm-rule")).toMatch(/text-overflow: ellipsis;/);
  });

  it("shows tool, summary and only localSettings suggestions and takes focus when it arrives", () => {
    const { card } = open(aView());

    expect(card).toHaveAccessibleName("Claude wants to use Bash");
    expect(card).toHaveFocus();
    expect(within(card).getByLabelText("What it will run")).toHaveTextContent("git status");
    expect(within(card).getByRole("button", { name: "Allow once" })).toBeEnabled();
    expect(
      within(card).getByRole("button", { name: "Always allow Bash(git status)" }),
    ).toBeEnabled();
    expect(within(card).queryByRole("button", { name: /setMode/ })).toBeNull();
    expect(within(card).getByRole("button", { name: "Deny" })).toBeEnabled();
  });

  // AC-596.5.19: a Bash call's command is coloured as shell; another tool's summary stays plain.
  it("colours a Bash command as shell and leaves another tool's summary plain", async () => {
    const { unmount } = open(aView({ summary: 'grep -rn "TODO" src' }));
    const command = screen.getByLabelText("What it will run").querySelector("code");
    await waitFor(() => {
      expect(command).toHaveClass("hljs");
    });
    expect(command?.querySelector("span[class^='hljs-']")).not.toBeNull();
    expect(command?.textContent).toBe('grep -rn "TODO" src');
    unmount();

    open(aView({ tool: "WebFetch", summary: "https://demo.example.com/docs" }));
    const summary = screen.getByLabelText("What it will run").querySelector("code");
    expect(summary).not.toHaveClass("hljs");
    expect(summary?.querySelector("span")).toBeNull();
    expect(summary?.textContent).toBe("https://demo.example.com/docs");
  });

  it("posts once and disables the card when answered", async () => {
    const { card, onAnswer } = open(aView());
    const allow = within(card).getByRole("button", { name: "Allow once" });

    await userEvent.click(allow);
    await userEvent.click(allow);

    expect(onAnswer).toHaveBeenCalledTimes(1);
    expect(onAnswer).toHaveBeenCalledWith({ decision: "allow" });
    expect(allow).toBeDisabled();
    expect(within(card).getByRole("button", { name: "Deny" })).toBeDisabled();
    expect(card).toHaveFocus();
    expect(within(card).getByRole("status")).toHaveTextContent("Sending your answer…");
  });

  it("sends the suggestion index when always allow is chosen", async () => {
    const { card, onAnswer } = open(aView());

    await userEvent.click(within(card).getByRole("button", { name: /Always allow/ }));

    expect(onAnswer).toHaveBeenCalledWith({ decision: "always", suggestion: 0 });
  });

  it("sends the message when denied with one", async () => {
    const { card, onAnswer } = open(aView());

    await userEvent.type(within(card).getByLabelText(/Message to Claude/), "Not on main");
    await userEvent.click(within(card).getByRole("button", { name: "Deny" }));

    expect(onAnswer).toHaveBeenCalledWith({ decision: "deny", message: "Not on main" });
  });

  it("denies with the message when Enter is pressed in it", async () => {
    const { card, onAnswer } = open(aView());

    await userEvent.type(within(card).getByLabelText(/Message to Claude/), "No{Enter}");

    expect(onAnswer).toHaveBeenCalledWith({ decision: "deny", message: "No" });
  });

  it("enables the card again with the problem when the post fails", async () => {
    const onAnswer = vi.fn(() =>
      Promise.reject(new ApiProblem({ status: 409, title: "Already answered" })),
    );
    const { card } = open(aView(), onAnswer);

    await userEvent.click(within(card).getByRole("button", { name: "Allow once" }));

    expect(await within(card).findByRole("alert")).toHaveTextContent("Already answered");
    expect(within(card).getByRole("button", { name: "Allow once" })).toBeEnabled();
  });

  it("shows how it ended and no actions when the request is decided", () => {
    const decided: PermissionView = {
      ...aView(),
      decision: { decision: "deny", by: "timeout", message: null, at: "2026-10-11T14:10:00Z" },
    };
    render(<PermissionCard request={decided} onAnswer={vi.fn()} />);

    expect(screen.getByRole("status")).toHaveTextContent("Denied: no answer before the deadline");
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByRole("region")).not.toHaveFocus();
  });

  it.each([
    [{ decision: "allow", by: "web", message: null }, "Allowed once"],
    [{ decision: "always", by: "web", message: null }, "Always allowed"],
    [{ decision: "deny", by: "closed", message: null }, "Denied: the session closed"],
    [{ decision: "deny", by: "web", message: "Use a branch" }, "Denied: Use a branch"],
    [{ decision: "deny", by: "web", message: null }, "Denied"],
  ] as const)("reads %j as %s", (decision, text) => {
    render(
      <PermissionCard
        request={{ ...aView(), decision: { ...decision, at: "2026-10-11T14:10:00Z" } }}
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent(new RegExp(`^${text}$`));
  });

  it("answers an AskUserQuestion with an option and with Other text", async () => {
    const request = aView({
      request_kind: "ask_user_question",
      tool: "AskUserQuestion",
      summary: "Two questions",
      suggestions: [],
      input: {
        questions: [
          {
            question: "Which database?",
            header: "DB",
            multiSelect: false,
            options: [
              { label: "SQLite", description: "Local file" },
              { label: "Postgres", description: "Server" },
            ],
          },
          {
            question: "Which checks?",
            multiSelect: true,
            options: [{ label: "lint" }, { label: "types" }],
          },
        ],
      },
    });
    const { card, onAnswer } = open(request);
    expect(card).toHaveAccessibleName("Claude has a question");
    expect(within(card).queryByRole("button", { name: "Send answers" })).toBeNull();
    expect(within(card).getByText("0 of 2 answered")).toBeInTheDocument();
    // One page at a time: the second question waits behind its step.
    expect(within(card).queryByRole("group", { name: "Which checks?" })).toBeNull();

    const db = within(card).getByRole("group", { name: "DB Which database?" });
    const sqlite = within(db).getByRole("radio", { name: "SQLite" });
    expect(sqlite).toHaveAccessibleDescription("Local file");
    expect(within(card).getByText("Server")).toBeVisible();
    // A single choice completes the page and moves on to the next question.
    await userEvent.click(sqlite);
    expect(within(card).getByText("1 of 2 answered")).toBeInTheDocument();
    const checks = within(card).getByRole("group", { name: "Which checks?" });
    const dbStep = within(card).getByRole("button", { name: /^DB/ });
    expect(dbStep).not.toHaveAttribute("aria-current");
    expect(dbStep).toHaveAccessibleName("DB (answered)");
    const send = within(card).getByRole("button", { name: "Send answers" });
    expect(send).toBeDisabled();
    await userEvent.click(within(checks).getByRole("checkbox", { name: "lint" }));
    await userEvent.click(within(checks).getByRole("checkbox", { name: "types" }));
    await userEvent.click(within(checks).getByRole("checkbox", { name: "lint" }));

    await userEvent.click(within(card).getByRole("button", { name: "Back" }));
    expect(sqlite).toBeChecked();
    await userEvent.click(within(db).getByRole("radio", { name: "Other" }));
    expect(sqlite).not.toBeChecked();
    await userEvent.type(within(db).getByRole("textbox", { name: "Your answer" }), "DuckDB");
    await userEvent.click(within(card).getByRole("button", { name: "Next" }));
    await userEvent.click(within(card).getByRole("button", { name: "Send answers" }));

    expect(onAnswer).toHaveBeenCalledWith({
      decision: "allow",
      answers: { "Which database?": "DuckDB", "Which checks?": "types" },
    });
  });

  it("tags Claude's recommended option, keeps its label in the answer and skips without a deny message", async () => {
    const request = aView({
      request_kind: "ask_user_question",
      tool: "AskUserQuestion",
      summary: "One question",
      suggestions: [],
      input: {
        questions: [
          {
            question: "Which layout?",
            multiSelect: false,
            options: [{ label: "Tabs (Recommended)" }, { label: "Blocks" }],
          },
        ],
      },
    });
    const { card, onAnswer } = open(request);
    expect(within(card).queryByLabelText(/Message to Claude/)).not.toBeInTheDocument();
    expect(within(card).queryByText(/answered$/)).not.toBeInTheDocument();
    expect(within(card).getByText("Recommended")).toBeInTheDocument();

    await userEvent.click(within(card).getByRole("radio", { name: "Tabs" }));
    await userEvent.click(within(card).getByRole("button", { name: "Send answers" }));
    expect(onAnswer).toHaveBeenCalledWith({
      decision: "allow",
      answers: { "Which layout?": "Tabs (Recommended)" },
    });
  });

  it("skips a question with a plain deny", async () => {
    const request = aView({
      request_kind: "ask_user_question",
      tool: "AskUserQuestion",
      summary: "One question",
      suggestions: [],
      input: { questions: [{ question: "Which?", options: [{ label: "A" }] }] },
    });
    const { card, onAnswer } = open(request);

    await userEvent.click(within(card).getByRole("button", { name: "Skip question" }));
    expect(onAnswer).toHaveBeenCalledWith({ decision: "deny" });
  });

  it("keeps an answered question readable: each question with your answer, read as Answered", () => {
    const request = aView({
      request_kind: "ask_user_question",
      tool: "AskUserQuestion",
      summary: "Two questions",
      suggestions: [],
      input: {
        questions: [
          { question: "Which database?", header: "DB", options: [{ label: "SQLite" }] },
          { question: "Which checks?", options: [{ label: "lint" }] },
        ],
      },
    });
    render(
      <PermissionCard
        request={{
          ...request,
          decision: {
            decision: "allow",
            by: "web",
            message: null,
            at: "2026-10-11T14:10:00Z",
            answers: { "Which database?": "SQLite (Recommended)" },
          },
        }}
      />,
    );

    const [database, checks] = screen.getAllByRole("definition");
    expect(database).toHaveTextContent(/^SQLite$/);
    expect(checks).toHaveTextContent("Not answered");
    expect(screen.getByText("Which checks?")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/^Answered$/);
    expect(screen.queryByText(/Allowed/)).toBeNull();
  });

  it.each([
    ["ask_user_question", { decision: "deny", by: "web", message: null }, "Skipped"],
    [
      "plan_approval",
      { decision: "allow", by: "web", message: null, mode: "acceptEdits" },
      "Plan approved · Accept edits",
    ],
    [
      "plan_approval",
      { decision: "deny", by: "web", message: "Smaller steps" },
      "Kept planning: Smaller steps",
    ],
  ] as const)("reads a %s decided %j as %s", (kind, decision, text) => {
    render(
      <PermissionCard
        request={{
          ...aView({ request_kind: kind, input: null }),
          decision: { ...decision, at: "2026-10-11T14:10:00Z" },
        }}
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent(new RegExp(`^${text}$`));
  });

  it("approves a plan with the mode to continue in, or keeps planning", async () => {
    const request = aView({
      request_kind: "plan_approval",
      tool: "ExitPlanMode",
      summary: "Plan",
      suggestions: [],
      input: { plan: "## Plan\n\n1. Write the **test**" },
    });
    const { card, onAnswer } = open(request);
    expect(card).toHaveAccessibleName("Claude finished a plan");
    expect(within(card).getByRole("heading", { name: "Plan" })).toBeInTheDocument();
    expect(within(card).getByText("test").tagName).toBe("STRONG");

    await userEvent.selectOptions(within(card).getByLabelText("Then continue in"), "acceptEdits");
    await userEvent.click(within(card).getByRole("button", { name: "Approve plan" }));

    expect(onAnswer).toHaveBeenCalledWith({ decision: "allow", mode: "acceptEdits" });
  });

  it("lets the plan be refused with a reason", async () => {
    const { card, onAnswer } = open(
      aView({
        request_kind: "plan_approval",
        tool: "ExitPlanMode",
        suggestions: [],
        input: { plan: "1. Do it" },
      }),
    );

    await userEvent.click(within(card).getByRole("button", { name: "Keep planning" }));

    expect(onAnswer).toHaveBeenCalledWith({ decision: "deny" });
  });

  it("names the automatic deny with its day and has no serious violation (a11y)", async () => {
    const { container } = open(aView({ deadline_at: at(30 + 86_400) }));
    const line = screen.getByText(/Denied automatically at/);

    expect(line).toHaveTextContent(fmtDateTime(at(30 + 86_400), "local"));
    expect(line).toHaveTextContent(/Oct 2026/);
    expect(await seriousViolations(container)).toEqual([]);
  });
});

describe("PermissionCard (g sequence)", () => {
  /** A pending tool card, focused, inside the shell that owns the `g` sequences. */
  function inShell() {
    const onAnswer = vi.fn<(answer: PermissionAnswer) => Promise<void>>(() => Promise.resolve());
    const view = renderWithApi(
      <AppShell>
        <PermissionCard request={aView()} onAnswer={onAnswer} />
      </AppShell>,
      { routes: { "/api/v1/projects": aPage([aProjectSummary()]) } },
    );
    const card = screen.getByRole("region", { name: "Claude wants to use Bash" });
    card.focus();
    return { ...view, onAnswer, card };
  }

  it("leaves g then a over a focused card to the shell, without answering it", async () => {
    const { card, onAnswer, router } = inShell();
    const before = router.state.location.pathname;

    fireEvent.keyDown(card, { key: "g" });
    fireEvent.keyDown(card, { key: "a" });
    fireEvent.keyDown(card, { key: "g" });
    fireEvent.keyDown(card, { key: "d" });
    await act(() => Promise.resolve());

    expect(within(card).queryByText("Sending your answer…")).toBeNull();
    expect(onAnswer).not.toHaveBeenCalled();
    expect(router.state.location.pathname).toBe(before);
  });

  it("still allows on a alone, and the shell leaves the handled key alone", async () => {
    const { card, onAnswer, router } = inShell();

    const notPrevented = fireEvent.keyDown(card, { key: "a" });

    expect(notPrevented).toBe(false);
    await waitFor(() => {
      expect(onAnswer).toHaveBeenCalledWith({ decision: "allow" });
    });
    expect(router.state.location.pathname).toBe("/");
  });
});

describe("PermissionCard (closed permission card)", () => {
  const request: StreamItem = { type: "record", record: aLogRecord("permission.request") };
  const decided = (by: "web" | "timeout" | "closed" | "server", decision = "deny"): StreamItem => ({
    type: "record",
    record: aLogRecord("permission.decision", {
      seq: 2,
      by,
      body: { request_id: "req-1", decision },
    }),
  });
  const ended: StreamItem = {
    type: "status",
    status: { status: "ended", end_reason: "closed" },
  };

  /** The card of `req-1` once `items` are folded, the way the chat builds it. */
  function cardAfter(
    items: StreamItem[],
    then = (state: ReturnType<typeof initialTranscript>) => state,
  ) {
    const state = then(items.reduce(reduceTranscript, initialTranscript()));
    const view = state.permissions["req-1"];
    if (!view) throw new Error("no view");
    render(<PermissionCard request={view} onAnswer={vi.fn()} />);
    return screen.getByRole("region");
  }

  /** A closed card reads its outcome and offers nothing to press or type. */
  function expectClosed(card: HTMLElement, text: string) {
    expect(within(card).getByRole("status")).toHaveTextContent(new RegExp(`^${text}$`));
    expect(within(card).queryByRole("button")).toBeNull();
    expect(within(card).queryByRole("textbox")).toBeNull();
    expect(within(card).queryByText("Waiting for you")).toBeNull();
  }

  it.each([
    ["web", "allow", "Allowed once"],
    ["web", "deny", "Denied"],
    ["timeout", "deny", "Denied: no answer before the deadline"],
    ["closed", "deny", "Denied: the session closed"],
    ["server", "deny", "Denied: hub web went down"],
  ] as const)(
    "reads a decision by %s (%s) as %s, rebuilt from the records",
    (by, decision, text) => {
      expectClosed(cardAfter([request, decided(by, decision)]), text);
    },
  );

  it("drops its buttons when the decision by server arrives live on an open card", () => {
    const fold = (items: StreamItem[]) => {
      const view = items.reduce(reduceTranscript, initialTranscript()).permissions["req-1"];
      if (!view) throw new Error("no view");
      return view;
    };
    const { rerender } = render(<PermissionCard request={fold([request])} onAnswer={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Allow once" })).toBeEnabled();

    rerender(<PermissionCard request={fold([request, decided("server")])} onAnswer={vi.fn()} />);

    expectClosed(screen.getByRole("region"), "Denied: hub web went down");
  });

  it("shows a request with no decision as closed when its session ends live", () => {
    expectClosed(cardAfter([request, ended]), "Denied: the session closed");
  });

  it("shows a request with no decision as closed when an ended session is reloaded", () => {
    expectClosed(
      cardAfter([request], (state) =>
        applySnapshot(state, anAgentSession({ status: "ended", open_permission: null })),
      ),
      "Denied: the session closed",
    );
  });

  it("keeps the decision record over the closed reading when it comes after the end", () => {
    expectClosed(cardAfter([request, ended, decided("server")]), "Denied: hub web went down");
  });
});
