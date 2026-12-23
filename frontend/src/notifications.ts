import { record, uint64 } from "./health";

type Entry = {
  generation: string | null;
  sequence: string;
  event_id: string;
  occurred_at_unix_ms: string;
  component: string;
  worker_type: string;
  severity: number;
  kind: number;
  reason_code: string;
};

type Missing = { generation: string; first: string; last: string };
const states = [
  "waiting",
  "offline",
  "unsupported",
  "catching_up",
  "current",
  "unavailable",
] as const;
export type Inbox = {
  status: (typeof states)[number] | "invalid";
  storage_failed: boolean;
  incomplete: boolean;
  history: {
    events: Entry[];
    replaced: boolean;
    expired: boolean;
    missing: Missing[];
  };
};

function id(v: unknown): v is string {
  return typeof v === "string" && /^[a-f0-9]{32}$/.test(v);
}
function code(v: unknown) {
  return (
    typeof v === "string" &&
    (v === "" || /^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$/.test(v))
  );
}
function enumeration(v: unknown) {
  return (
    typeof v === "number" &&
    Number.isInteger(v) &&
    v >= -2147483648 &&
    v <= 2147483647
  );
}
function entry(v: unknown): v is Entry {
  return (
    record(v) &&
    id(v.event_id) &&
    (v.launch === "" || id(v.launch)) &&
    uint64(v.occurred_at_unix_ms) &&
    v.occurred_at_unix_ms !== "0" &&
    BigInt(v.occurred_at_unix_ms) <= 9223372036854775807n &&
    enumeration(v.kind) &&
    enumeration(v.severity) &&
    typeof v.component === "string" &&
    ["supervisor", "backend", "worker", "provider", "journal"].includes(
      v.component,
    ) &&
    code(v.worker_type) &&
    code(v.reason_code) &&
    uint64(v.sequence) &&
    (v.generation === null
      ? v.sequence === "0" &&
        v.component === "supervisor" &&
        (v.kind === 3 || v.kind === 4)
      : id(v.generation) && v.sequence !== "0")
  );
}
function gap(v: unknown): v is Missing {
  return (
    record(v) &&
    id(v.generation) &&
    uint64(v.first) &&
    uint64(v.last) &&
    v.first !== "0" &&
    BigInt(v.first) <= BigInt(v.last)
  );
}

// A broken update must never replace known history or grant an action.
export function parseInbox(value: unknown): Inbox | null {
  if (!record(value) || !record(value.history)) return null;
  const status = states.find((state) => state === value.status);
  const { incomplete, storage_failed } = value;
  const { events, expired_at, replaced_at, missing } = value.history;
  if (
    !status ||
    typeof incomplete !== "boolean" ||
    typeof storage_failed !== "boolean" ||
    !(expired_at === null || uint64(expired_at)) ||
    !(replaced_at === null || uint64(replaced_at)) ||
    !Array.isArray(missing) ||
    !missing.every(gap) ||
    !Array.isArray(events) ||
    !events.every(entry)
  )
    return null;
  const seen = new Set<string>();
  const last = new Map<string, bigint>();
  for (const event of events) {
    if (seen.has(event.event_id)) return null;
    seen.add(event.event_id);
    if (event.generation !== null) {
      const n = BigInt(event.sequence);
      if (n <= (last.get(event.generation) ?? 0n)) return null;
      last.set(event.generation, n);
    }
  }
  return {
    status,
    storage_failed,
    incomplete,
    history: {
      events,
      expired: expired_at !== null,
      replaced: replaced_at !== null,
      missing,
    },
  };
}

export function warnings(inbox?: Inbox) {
  if (!inbox) return [];
  const { history, status, storage_failed, incomplete } = inbox;
  const messages: string[] = [];
  if (storage_failed)
    messages.push(
      "Desktop history storage unavailable. Delivery is paused at the last saved position.",
    );
  if (status === "unavailable")
    messages.push(
      "Event feed unavailable. Retrying from the last saved position.",
    );
  if (status === "unsupported")
    messages.push("This backend does not support event history.");
  if (status === "invalid")
    messages.push(
      "Invalid notification update. Showing the last verified history.",
    );
  if (history.replaced)
    messages.push(
      "Journal replaced. History may have a gap between generations.",
    );
  if (history.expired)
    messages.push("Events expired before delivery. Some history is missing.");
  if (status === "current" && history.events.some((e) => e.generation === null))
    messages.push(
      "A confirmed offline transition has not yet appeared in the journal.",
    );
  for (const g of history.missing)
    messages.push(
      "Missing sequences " +
        g.first +
        "–" +
        g.last +
        " in journal " +
        g.generation +
        ".",
    );
  if (incomplete)
    messages.push("History may be incomplete. Check runtime logs for details.");
  return messages;
}

const descriptions = new Map<number, [string, string]>([
  [1, ["Backend started", "The runtime started a new launch."]],
  [2, ["Backend recovering", "Work may pause during recovery."]],
  [3, ["Backend stopped", "New work requires an explicit start."]],
  [
    4,
    ["Backend failed", "Check the failure in Diagnostics before restarting."],
  ],
  [5, ["Worker lost", "Capacity for this worker type may be reduced."]],
  [6, ["Worker recovered", "A replacement reported ready."]],
  [7, ["Worker unavailable", "New work for this type may have to wait."]],
  [8, ["Provider ready", "The provider connected to the runtime."]],
  [9, ["Provider lost", "Provider work may be interrupted."]],
  [10, ["Provider unavailable", "Provider work is unavailable."]],
  [11, ["History gap", "Some earlier events may be missing."]],
]);

export function describe(event: Entry) {
  const [title, impact] = descriptions.get(event.kind) ?? [
    "Runtime event " + event.kind,
    "Impact unknown. Check Runtime Diagnostics.",
  ];
  const severity =
    ["Unknown", "Information", "Warning", "Error"][event.severity] ?? "Unknown";
  return { title, impact, severity };
}
