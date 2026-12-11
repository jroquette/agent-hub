import {
  addedFileDiff,
  asArray,
  asObject,
  str,
  unifiedDiff,
  type JsonObject,
  type PermissionView,
} from "./model";
import { DiffText } from "./ToolCallCard";

/** The prefix the hub's guard puts on every reason it gives (ADR 0070, "The guard card"). */
export const GUARD_PREFIX = "[hub guard]";

/** A guard card: the hub's guard asked. It offers Allow once and Deny only. */
export function isGuardAsk(request: PermissionView): boolean {
  return request.reason?.startsWith(GUARD_PREFIX) === true;
}

/** Why the hook asked, on any card that says; the guard's reason under its own name. */
export function PermissionReason({ request }: { request: PermissionView }) {
  const reason = request.reason?.trim();
  if (!reason) return null;
  if (!isGuardAsk(request)) return <p className="as-perm-reason">{reason}</p>;
  return (
    <p className="as-perm-reason">
      <strong>The hub guard asks:</strong> {reason.slice(GUARD_PREFIX.length).trim()}
    </p>
  );
}

/** A guard-asked Bash call's whole command, which the summary may cut; else null. */
export function guardCommand(request: PermissionView): string | null {
  if (!isGuardAsk(request) || request.tool !== "Bash") return null;
  return request.input ? str(request.input, "command") : null;
}

/** One diff of a guard card, its name and the file it changes. */
export interface GuardDiffView {
  diff: string;
  label: string;
  path: string;
}

/**
 * What a guard-asked Write, Edit or MultiEdit would change, as the diffs the transcript shows: a
 * Write's whole content, an Edit's old and new text, each edit of a MultiEdit apart. Null for
 * another tool: the card shows its command or summary.
 */
export function guardDiffs(request: PermissionView): GuardDiffView[] | null {
  const input = request.input;
  if (!isGuardAsk(request) || !input) return null;
  const path = str(input, "file_path") ?? request.summary;
  const edit = (from: JsonObject) =>
    unifiedDiff(path, str(from, "old_string") ?? "", str(from, "new_string") ?? "");
  if (request.tool === "Write") {
    const diff = addedFileDiff(path, str(input, "content") ?? "");
    return [{ diff, label: `What it will write to ${path}`, path }];
  }
  if (request.tool === "Edit") return [{ diff: edit(input), label: `Edit of ${path}`, path }];
  if (request.tool !== "MultiEdit") return null;
  const edits = asArray(input.edits).flatMap((item) => {
    const one = asObject(item);
    return one ? [one] : [];
  });
  return edits.map((one, i) => ({
    diff: edit(one),
    label: `Edit ${String(i + 1)} of ${String(edits.length)} in ${path}`,
    path,
  }));
}

/** The diffs of `guardDiffs`, one after another. */
export function GuardDiffs({ diffs }: { diffs: readonly GuardDiffView[] }) {
  return (
    <div className="ah-stack" style={{ gap: 8 }}>
      {diffs.map(({ diff, label, path }) => (
        <DiffText key={label} diff={diff} label={label} path={path} />
      ))}
    </div>
  );
}

/** The server clipped the call to 64 KiB (`"truncated": true`). */
export function GuardTruncated({ request }: { request: PermissionView }) {
  if (!isGuardAsk(request) || request.input?.truncated !== true) return null;
  return <p className="ah-small ah-subtle">Truncated: the call is longer than shown (64 KiB).</p>;
}
