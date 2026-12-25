import { invoke } from "@tauri-apps/api/core";
import { useLayoutEffect, useRef, useState } from "react";
import type { BarRead } from "./market";
import {
  snapshot,
  type CatalogState,
  type Clock,
  type Cursor,
  type Entry,
  type Ticket,
} from "./marketReads";

// Each WebView has its own JS context. Native cancellation checks both the
// subscription and the increasing order, including after a component remount.
let order = 0;
type Frame = {
  position?: Cursor;
  pages?: BarRead;
  message?: string;
  playing?: boolean;
  loading?: boolean;
};
type Session = { active?: Ticket; next?: number };
export const lastSequence = "18446744073709551615";

function cancel(session: Session) {
  window.clearTimeout(session.next);
  session.next = undefined;
  const ticket = session.active;
  session.active = undefined;
  if (ticket) void invoke("cancel_bars", { ticket }).catch(() => {});
}

export function useReplay(catalog: CatalogState, entry: Entry) {
  const [frame, set] = useState<Frame>({});
  const session = useRef<Session>({});
  function pause() {
    cancel(session.current);
    set((f) => ({ ...f, playing: false, loading: false }));
  }
  function reset() {
    cancel(session.current);
    set({});
  }
  useLayoutEffect(() => {
    const current = session.current;
    if (!catalog.visible) pause();
    return () => cancel(current);
  }, [catalog.visible]);

  function start(
    range: Entry["development"],
    frames: Clock[],
    position: Cursor,
    advance = false,
    play = false,
  ) {
    if (!catalog.visible) return;
    const current = session.current;
    cancel(current);
    set((f) => ({
      position: f.position,
      pages: advance ? f.pages : undefined,
      playing: play,
      loading: true,
    }));
    async function load(cursor: Cursor, step: boolean) {
      const ticket = { view: catalog.view, order: ++order };
      current.active = ticket;
      const started = performance.now();
      try {
        const pages = await snapshot(
          catalog,
          entry,
          range,
          frames,
          cursor,
          step,
          ticket,
        );
        if (current.active !== ticket) return;
        current.active = undefined;
        set({ pages, position: pages[0].cursor, playing: play });
        // Back pressure. Never queue missed steps or infer a quote locally.
        if (play)
          current.next = window.setTimeout(
            () => void load(pages[0].cursor, true),
            Math.max(0, started + 100 - performance.now()),
          );
      } catch (error) {
        if (current.active !== ticket) return;
        current.active = undefined;
        const message =
          error === "refused"
            ? "Read refused. Check the approved development range and full intervals."
            : error === "unavailable"
              ? step
                ? "Next quote unavailable. Check the version and range."
                : "Market data unavailable."
              : "Read failed. Check the range or refresh the catalog.";
        // The service cannot distinguish exhaustion from a withdrawn version.
        // Clear the observations, but never silently restart at the range start.
        set((f) => ({ position: f.position, message }));
      }
    }
    void load(position, advance);
  }
  return { frame, start, pause, reset };
}
