import { useMemo, useState } from "react";
import { describe, warnings, type Inbox } from "./notifications";
import { Icon } from "./Icon";

const states = {
  waiting: "Waiting for runtime status",
  catching_up: "Catching up",
  current: "Up to date",
  unavailable: "Delivery interrupted",
  unsupported: "Saved history only",
  offline: "Offline · Showing retained history and confirmed transitions",
  invalid: "Update rejected",
};

export type NotificationProps = {
  inbox?: Inbox;
  read: Set<string>;
  busy: boolean;
  acknowledge: (ids: string[]) => Promise<void>;
};

export function InboxPanel({
  inbox,
  read,
  busy,
  acknowledge,
  diagnostics,
}: NotificationProps & { diagnostics: () => void }) {
  const [limit, show] = useState(25);
  const archive = inbox?.history.events;
  const events = useMemo(
    () =>
      (archive ?? [])
        .map((event, position) => ({
          event,
          position,
          at: BigInt(event.occurred_at_unix_ms),
        }))
        .sort((a, b) => {
          if (a.at === b.at) return b.position - a.position;
          return a.at > b.at ? -1 : 1;
        })
        .map(({ event }) => event),
    [archive],
  );
  const rows = events.slice(0, limit);
  const unread = rows
    .filter((row) => !read.has(row.event_id))
    .map((row) => row.event_id);
  const messages = warnings(inbox);
  return (
    <div className="inbox">
      <div className="inbox-actions">
        <span role="status">
          {inbox?.storage_failed
            ? "Delivery paused"
            : inbox?.status === "current" && messages.length
              ? "History incomplete"
              : states[inbox?.status ?? "waiting"]}
        </span>
        <button disabled={busy} onClick={diagnostics}>
          Runtime Diagnostics <Icon name="Arrow" />
        </button>
      </div>
      {messages.length > 0 && (
        <div role="alert" className="history-warning">
          {messages.map((message) => (
            <p key={message}>{message}</p>
          ))}
        </div>
      )}
      {events.length === 0 ? (
        <div className="inbox-empty">
          <Icon name="Notifications" />
          <strong>
            {inbox?.status === "current" && !messages.length
              ? "No recent notifications"
              : "No retained notifications to display"}
          </strong>
          <p>Runtime events are kept for 90 days.</p>
        </div>
      ) : (
        <>
          <div className="inbox-actions">
            <span>
              {rows.length} of {events.length} · Newest first
            </span>
            <button
              className="mark-shown"
              disabled={busy || unread.length === 0}
              onClick={() => void acknowledge(unread)}
            >
              Mark shown as read
            </button>
          </div>
          <ol>
            {rows.map((event) => {
              const { severity, title, impact } = describe(event);
              const date =
                BigInt(event.occurred_at_unix_ms) <= 8640000000000000n
                  ? new Date(Number(event.occurred_at_unix_ms)).toISOString()
                  : null;
              const seen = read.has(event.event_id);
              return (
                <li key={event.event_id} className={seen ? "seen" : "unread"}>
                  <div className="event-heading">
                    <span className="severity" data-level={event.severity}>
                      {severity}
                    </span>
                    <strong>{title}</strong>
                    {!seen && <b>Unread</b>}
                    <time dateTime={date ?? undefined} className="mono">
                      {date
                        ? date.replace("T", " ").replace("Z", " UTC")
                        : event.occurred_at_unix_ms + " ms UTC"}
                    </time>
                  </div>
                  <p>
                    <span className="event-target">
                      {event.component}
                      {event.worker_type && " · " + event.worker_type}
                    </span>{" "}
                    — {impact}
                  </p>
                  <div className="event-context mono">
                    {event.generation === null
                      ? "Confirmed offline · Awaiting journal reconciliation"
                      : "Journal " +
                        event.generation.slice(0, 8) +
                        " · #" +
                        event.sequence}
                    {event.reason_code && " · " + event.reason_code}
                  </div>
                </li>
              );
            })}
          </ol>
          {events.length > limit && (
            <button onClick={() => show(limit + 25)}>
              Show earlier events
            </button>
          )}
        </>
      )}
    </div>
  );
}
