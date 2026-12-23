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
  read_ids: string[];
  view: View;
  saved: Section;
  preferences: Preferences;
  warning: string | null;
};
export type Edit =
  | { action: "read"; ids: string[] }
  | { action: "navigate" | "save"; view: View }
  | { action: "restore" }
  | { action: "defaults"; confirmed: true }
  | { action: "preferences"; preferences: Preferences };

const initial: Profile = {
  read_ids: [],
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
  const { view, preferences, saved, warning, read_ids = [] } = reply;
  const { timeframe } = view;
  const { twelve_hour, month_first, sunday_first, local_clock } = preferences;
  if (
    !Array.isArray(read_ids) ||
    !read_ids.every(
      (id) => typeof id === "string" && /^[0-9a-f]{32}$/.test(id),
    ) ||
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
    read_ids,
    view: { section: view.section, timeframe },
    saved,
    preferences: { twelve_hour, month_first, sunday_first, local_clock },
    warning,
  };
}

async function request(change: Edit | { action: "load" }) {
  return parseProfile(await invoke<unknown>("desktop_profile", { change }));
}

type Decision = "check" | "save" | "discard";
export function useProfile(primary: boolean) {
  const [state, set] = useState<Profile>();
  const pending = useRef(Promise.resolve(true));
  const navigationFailure = useRef<string | null>(null);
  const revision = useRef(0);
  const destroying = useRef(false);
  const paused = useRef<string | null>(null);
  const [prompt, showPrompt] = useState(false);
  const [closing, setClosing] = useState(false);
  const decide = useRef<(decision: Decision) => Promise<void>>(async () => {});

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
    let asking = false;
    async function close(decision: Decision) {
      if (
        !active ||
        draining ||
        destroying.current ||
        paused.current ||
        (asking && decision === "check")
      )
        return;
      draining = true;
      setClosing(true);
      try {
        while (active) {
          const tail = pending.current;
          const saved = await tail;
          if (!active || paused.current) return;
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
          if (primary) {
            const approved = await invoke<unknown>("desktop_close", {
              decision,
            });
            if (typeof approved !== "boolean")
              throw new Error("Invalid close response.");
            if (!active) return;
            if (!approved) {
              destroying.current = false;
              asking = true;
              showPrompt(true);
              return;
            }
          }
          await window.destroy();
          return;
        }
      } catch (error) {
        destroying.current = false;
        if (active)
          warn("Could not close this window. Try again. " + String(error));
      } finally {
        draining = false;
        if (active) setClosing(false);
      }
    }
    decide.current = async (decision) => {
      if (decision === "check") {
        asking = false;
        showPrompt(false);
      } else await close(decision);
    };
    const registrations = [
      window.onCloseRequested(async (event) => {
        // Even a retired listener must cancel Tauri's implicit destroy.
        event.preventDefault();
        await close("check");
      }),
    ];
    if (!primary) {
      registrations.push(
        window.listen<unknown>("layout-prepare", async ({ payload }) => {
          if (!active || typeof payload !== "string") return;
          paused.current = payload;
          const saved = await pending.current;
          if (!active || paused.current !== payload) return;
          await invoke("desktop_ready", {
            token: payload,
            saved:
              saved &&
              navigationFailure.current === null &&
              !destroying.current,
          }).catch(console.error);
        }),
        window.listen<unknown>("layout-release", ({ payload }) => {
          if (active && payload === paused.current) paused.current = null;
        }),
        window.listen<unknown>("profile-updated", async ({ payload }) => {
          if (!active || typeof payload !== "boolean") return;
          const id = revision.current;
          try {
            const next = await request({ action: "load" });
            if (!active || revision.current !== id) return;
            if (payload) navigationFailure.current = null;
            set((prev) =>
              payload || !prev
                ? next
                : { ...prev, preferences: next.preferences },
            );
          } catch (error) {
            if (active) warn(String(error));
          }
        }),
      );
    }
    void Promise.all(registrations).then(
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
      for (const registration of registrations)
        void registration
          .then(
            (unlisten) => unlisten(),
            () => {},
          )
          .catch(console.error);
    };
  }, [primary]);

  function commit(change: Edit) {
    if (destroying.current || paused.current || guard !== "ready")
      return Promise.resolve(false);
    const id = ++revision.current;
    // Serialize writes per window. A slow acknowledgement cannot undo a newer click.
    const result = pending.current.then(async () => {
      try {
        const next = await request(change);
        const independent =
          change.action === "preferences" || change.action === "read";
        if (!independent) navigationFailure.current = null;
        const warning = navigationFailure.current ?? next.warning;
        if (id === revision.current)
          set((previous) =>
            independent && previous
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
    if (destroying.current || paused.current || guard !== "ready") return;
    set((previous) => previous && { ...previous, view });
    void commit({ action: "navigate", view });
  }
  return {
    state,
    commit,
    navigate,
    guard,
    prompt,
    closing,
    decide: (choice: Decision) => decide.current(choice),
  };
}
