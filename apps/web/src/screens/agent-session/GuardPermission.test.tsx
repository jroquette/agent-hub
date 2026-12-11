import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { aLogRecord, aPermissionRequest, anAgentSession } from "../../testing/builders";
import { seriousViolations } from "../../testing/axe";
import { PermissionCard, type PermissionAnswer } from "./PermissionCard";
import { applySnapshot, initialTranscript, reduceTranscript, type PermissionView } from "./model";

const REASON = "[hub guard] docs/adr/ is in guard.ask_before_edit: say yes to each edit";

/** The view of an open guard ask as the reducer builds it from `GET /{id}` (raw, memory). */
function aGuardView(overrides: Parameters<typeof aPermissionRequest>[0] = {}): PermissionView {
  const open = aPermissionRequest({ reason: REASON, ...overrides });
  const state = applySnapshot(initialTranscript(), anAgentSession({ open_permission: open }));
  const view = state.permissions[open.request_id];
  if (!view) throw new Error("no view");
  return view;
}

function open(request: PermissionView) {
  const onAnswer = vi.fn<(answer: PermissionAnswer) => Promise<void>>(() => Promise.resolve());
  const view = render(<PermissionCard request={request} onAnswer={onAnswer} />);
  return { ...view, onAnswer, card: screen.getByRole("region") };
}

describe("guard card shows diff", () => {
  it("shows the guard's reason and the full content a Write would write", () => {
    const { card } = open(
      aGuardView({
        tool: "Write",
        summary: "docs/adr/0099-x.md",
        input: { file_path: "docs/adr/0099-x.md", content: "# ADR 0099\n\nStatus: proposed\n" },
      }),
    );

    expect(within(card).getByText(/docs\/adr\/ is in guard\.ask_before_edit/)).toBeInTheDocument();
    const diff = within(card).getByLabelText("What it will write to docs/adr/0099-x.md");
    expect(diff).toHaveTextContent("+# ADR 0099");
    expect(diff).toHaveTextContent("+Status: proposed");
  });

  it("shows an Edit's old and new text as a diff", () => {
    const { card } = open(
      aGuardView({
        tool: "Edit",
        summary: "docs/adr/0070-x.md",
        input: {
          file_path: "docs/adr/0070-x.md",
          old_string: "Status: proposed",
          new_string: "Status: accepted",
        },
      }),
    );

    const diff = within(card).getByLabelText("Edit of docs/adr/0070-x.md");
    expect(diff).toHaveTextContent("-Status: proposed");
    expect(diff).toHaveTextContent("+Status: accepted");
  });

  it("shows each MultiEdit edit as its own diff", () => {
    const { card } = open(
      aGuardView({
        tool: "MultiEdit",
        summary: "docs/adr/0070-x.md",
        input: {
          file_path: "docs/adr/0070-x.md",
          edits: [
            { old_string: "a = 1", new_string: "a = 2" },
            { old_string: "b = 1", new_string: "b = 2" },
          ],
        },
      }),
    );

    const first = within(card).getByLabelText("Edit 1 of 2 in docs/adr/0070-x.md");
    const second = within(card).getByLabelText("Edit 2 of 2 in docs/adr/0070-x.md");
    expect(first).toHaveTextContent("-a = 1");
    expect(first).toHaveTextContent("+a = 2");
    expect(second).toHaveTextContent("-b = 1");
    expect(second).toHaveTextContent("+b = 2");
  });

  it("shows a Bash call's whole command, not its summary", () => {
    const { card } = open(
      aGuardView({
        tool: "Bash",
        summary: "hub env set …",
        input: { command: "hub env set STAGE=prod && touch ok" },
      }),
    );

    expect(within(card).getByLabelText("What it will run")).toHaveTextContent(
      "hub env set STAGE=prod && touch ok",
    );
  });

  it("marks an input the server clipped as truncated", () => {
    const { card } = open(
      aGuardView({
        tool: "Write",
        summary: "docs/adr/0099-x.md",
        input: { file_path: "docs/adr/0099-x.md", content: "# ADR", truncated: true },
      }),
    );

    expect(
      within(card).getByText("Truncated: the call is longer than shown (64 KiB)."),
    ).toBeInTheDocument();
  });

  it("offers only Allow once and Deny, even when suggestions came along", async () => {
    const { card, onAnswer } = open(aGuardView({ input: { command: "touch ok" } }));

    const buttons = within(card)
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(buttons).toEqual(["Allow onceA", "DenyD"]);
    await userEvent.click(within(card).getByRole("button", { name: "Allow once" }));
    expect(onAnswer).toHaveBeenCalledWith({ decision: "allow" });
  });

  it("keeps the reason of a request read back from the log", () => {
    const state = reduceTranscript(initialTranscript(), {
      type: "record",
      record: aLogRecord("permission.request", {
        body: {
          request_id: "req-9",
          tool: "Bash",
          request_kind: "tool",
          summary: "touch ok",
          input: { command: "touch ok" },
          suggestions: [],
          reason: REASON,
        },
      }),
    });

    expect(state.permissions["req-9"]?.reason).toBe(REASON);
  });

  it("shows a plain card's reason with its Always allow and has no serious violation (a11y)", async () => {
    const guard = open(
      aGuardView({
        tool: "Edit",
        input: { file_path: "src/app.py", old_string: "a = 1", new_string: "a = 2" },
      }),
    );
    expect(await seriousViolations(guard.container)).toEqual([]);
    guard.unmount();

    const { card } = open(aGuardView({ reason: "A hook asks first" }));
    expect(within(card).getByText("A hook asks first")).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: /Always allow/ })).toBeInTheDocument();
  });
});
