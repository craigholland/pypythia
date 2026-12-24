import { useEffect, useState } from "react";
import { Channel, invoke } from "@tauri-apps/api/core";
import { parseRuntimeSnapshot, receiptTime, type Snapshot } from "./health";
import { parseInbox, type Inbox } from "./notifications";

export type Observation = (Snapshot | { state: "connecting"; reason: null }) & {
  subscription?: number;
  receivedAt: bigint;
  inbox?: Inbox;
};

// The native application owns startup, transport, polling, and message order.
// This effect only attaches a view and validates observations at the IPC boundary.
export function useRuntime(): Observation {
  const [inbox, update] = useState<Inbox>();
  const [observation, set] = useState<Observation>({
    state: "connecting",
    reason: null,
    receivedAt: 0n,
  });
  useEffect(() => {
    let active = true;
    let first = true;
    function receive(value: unknown) {
      if (!active) return;
      let snapshot: Snapshot;
      try {
        snapshot = parseRuntimeSnapshot(value);
      } catch (error) {
        snapshot = { state: "unavailable", reason: String(error) };
      }
      set({
        ...snapshot,
        receivedAt: receiptTime(value),
        subscription: updates.id,
      });
      if (first) {
        first = false;
        void invoke("mounted", { snapshot }).catch(console.error);
      }
    }
    const updates = new Channel<unknown>(receive);
    const notifications = new Channel<unknown>((value) => {
      if (!active) return;
      const next = parseInbox(value);
      update(
        (previous) =>
          next ?? {
            history: {
              events: [],
              expired: false,
              replaced: false,
              missing: [],
            },
            storage_failed: false,
            ...previous,
            status: "invalid",
            incomplete: true,
          },
      );
    });
    const registered = invoke("subscribe", { updates, notifications });
    registered.catch((error) =>
      receive({ state: "unavailable", reason: String(error) }),
    );
    return () => {
      active = false;
      void registered
        .then(() => invoke("unsubscribe", { id: updates.id }))
        .catch(console.error);
    };
  }, []);
  return { ...observation, inbox };
}
