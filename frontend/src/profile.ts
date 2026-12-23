import { invoke } from "@tauri-apps/api/core";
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
  const revision = useRef(0);
  useEffect(() => {
    let active = true;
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
    };
  }, []);

  function commit(change: Edit) {
    const id = ++revision.current;
    // Serialize writes per window. A slow acknowledgement cannot undo a newer click.
    const result = pending.current.then(async () => {
      try {
        const next = await request(change);
        if (id === revision.current)
          set((previous) =>
            change.action === "preferences" && previous
              ? { ...next, view: previous.view }
              : next,
          );
        return true;
      } catch (error) {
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
    set((previous) => previous && { ...previous, view });
    void commit({ action: "navigate", view });
  }
  return { state, commit, navigate, flush: () => pending.current };
}
