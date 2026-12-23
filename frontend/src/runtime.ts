import { useEffect, useState } from "react";
import { Channel, invoke } from "@tauri-apps/api/core";
import { parseRuntimeSnapshot, receiptTime, type Snapshot } from "./health";

export type Observation = (Snapshot | { state: "connecting"; reason: null }) & {
  receivedAt: bigint;
};

// The native application owns startup, transport, polling, and message order.
// This effect only attaches a view and validates observations at the IPC boundary.
export function useRuntime(): Observation {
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
      set({ ...snapshot, receivedAt: receiptTime(value) });
      if (first) {
        first = false;
        void invoke("mounted", { snapshot }).catch(console.error);
      }
    }
    const updates = new Channel<unknown>(receive);
    const registered = invoke("subscribe", { updates });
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
  return observation;
}
