import { invoke } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { useEffect, useRef, useState } from "react";

export const sections = [
  "Overview",
  "Markets",
  "Fundamentals",
  "Indicators",
  "Expression Designer",
  "Experiments",
  "Results",
] as const;
export const timeframes = [
  ["1W", "Weekly"],
  ["1D", "Daily"],
  ["4H", "4 hours"],
  ["1H", "1 hour"],
  ["15m", "15 minutes"],
  ["5m", "5 minutes"],
] as const;
export type Section = (typeof sections)[number];
export type View = {
  section: Section;
  timeframe: (typeof timeframes)[number][0] | null;
};
export type Preferences = {
  twelve_hour: boolean;
  month_first: boolean;
  sunday_first: boolean;
  local_clock: boolean;
};
export type Profile = {
  view: View;
  saved: Section;
  preferences: Preferences;
  warning: string | null;
};
export type Edit =
  | { action: "navigate" | "save"; view: View }
  | { action: "restore" }
  | { action: "defaults"; confirmed: true }
  | { action: "preferences"; preferences: Preferences };

const initial: Profile = {
  view: { section: "Overview", timeframe: null },
  saved: "Overview",
  preferences: {
    twelve_hour: false,
    month_first: false,
    sunday_first: false,
    local_clock: false,
  },
  warning: null,
};

function record(data: unknown): data is Record<string, unknown> {
  return !!data && typeof data === "object" && !Array.isArray(data);
}
function section(value: unknown): value is Section {
  return sections.some((s) => s === value);
}

function validTimeframe(value: unknown): value is View["timeframe"] {
  return value === null || timeframes.some(([code]) => value === code);
}

export function parseProfile(reply: unknown): Profile {
  if (!record(reply) || !record(reply.view) || !record(reply.preferences))
    throw new Error("Invalid desktop profile response.");
  const { view, preferences, saved, warning } = reply;
  const { timeframe } = view;
  const { twelve_hour, month_first, sunday_first, local_clock } = preferences;
  if (
    !section(view.section) ||
    !section(saved) ||
    !validTimeframe(timeframe) ||
    typeof twelve_hour !== "boolean" ||
    typeof month_first !== "boolean" ||
    typeof sunday_first !== "boolean" ||
    typeof local_clock !== "boolean" ||
    (warning !== null && typeof warning !== "string")
  )
    throw new Error("Invalid desktop profile response.");
  return {
    view: { section: view.section, timeframe },
    saved,
    preferences: { twelve_hour, month_first, sunday_first, local_clock },
    warning,
  };
}

async function request(change: Edit | { action: "load" }) {
  return parseProfile(await invoke<unknown>("desktop_profile", { change }));
}

export function useProfile() {
  const [state, set] = useState<Profile>();
  const pending = useRef(Promise.resolve(true));
  const navigationFailure = useRef<string | null>(null);
  const revision = useRef(0);
  const destroying = useRef(false);
  const [guard, setGuard] = useState<"starting" | "ready" | "failed">(
    "starting",
  );
  useEffect(() => {
    let active = true;
    let draining = false;
    let failed: Promise<boolean> | undefined;
    const window = getCurrentWindow();
    function warn(warning: string) {
      set((previous) => ({ ...(previous ?? initial), warning }));
    }
    const registration = window.onCloseRequested(async (event) => {
      // Even a retired listener must cancel Tauri's implicit destroy.
      event.preventDefault();
      if (!active || draining || destroying.current) return;
      draining = true;
      try {
        while (active) {
          const tail = pending.current;
          const saved = await tail;
          if (!active) return;
          if (tail !== pending.current) continue;
          if (
            (!saved || navigationFailure.current !== null) &&
            failed !== tail
          ) {
            failed = tail;
            warn(
              "Changes could not be saved. Retry your edit or close again to leave without saving.",
            );
            return;
          }
          destroying.current = true;
          await window.destroy();
          return;
        }
      } catch {
        destroying.current = false;
        if (active) warn("Could not close this window. Try again.");
      } finally {
        draining = false;
      }
    });
    void registration.then(
      () => {
        if (active) setGuard("ready");
      },
      () => {
        if (active) setGuard("failed");
      },
    );
    void request({ action: "load" }).then(
      (snapshot) => {
        if (active) set(snapshot);
      },
      (error) => {
        if (active) set({ ...initial, warning: String(error) });
      },
    );
    return () => {
      active = false;
      revision.current++;
      void registration
        .then(
          (unlisten) => unlisten(),
          () => {},
        )
        .catch(console.error);
    };
  }, []);

  function commit(change: Edit) {
    if (destroying.current || guard !== "ready") return Promise.resolve(false);
    const id = ++revision.current;
    // Serialize writes per window. A slow acknowledgement cannot undo a newer click.
    const result = pending.current.then(async () => {
      try {
        const next = await request(change);
        // A preference write leaves the session untouched, including failed navigation.
        if (change.action !== "preferences") navigationFailure.current = null;
        const warning = navigationFailure.current ?? next.warning;
        if (id === revision.current)
          set((previous) =>
            change.action === "preferences" && previous
              ? { ...next, view: previous.view, warning }
              : next,
          );
        return true;
      } catch (error) {
        if (change.action === "navigate")
          navigationFailure.current = String(error);
        if (id === revision.current)
          set((previous) => ({
            ...(previous ?? initial),
            warning: String(error),
          }));
        return false;
      }
    });
    pending.current = result;
    return result;
  }

  function navigate(view: View) {
    if (destroying.current || guard !== "ready") return;
    set((previous) => previous && { ...previous, view });
    void commit({ action: "navigate", view });
  }
  return { state, commit, navigate, guard };
}
