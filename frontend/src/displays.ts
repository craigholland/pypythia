import { useCallback, useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { sections, type Section } from "./profile";

type Rect = { x: number; y: number; width: number; height: number };
type Display = {
  name: string;
  bounds: Rect;
  work: Rect;
  scale: number;
  primary: boolean;
  usable: boolean;
};
type Row = {
  id: string;
  section: Section;
  assignment: string;
  display: string | null;
  missing: boolean;
};
type Layout = { displays: Display[]; windows: Row[]; dirty: boolean };
type Operation =
  | { action: "inspect" }
  | { action: "add"; display: string }
  | { action: "show"; window: string }
  | { action: "move"; window: string; display: string };

function object(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === "object" && !Array.isArray(v);
}
function rect(v: unknown): v is Rect {
  return (
    object(v) &&
    Number.isSafeInteger(v.x) &&
    Number.isSafeInteger(v.y) &&
    typeof v.width === "number" &&
    Number.isSafeInteger(v.width) &&
    v.width > 0 &&
    typeof v.height === "number" &&
    Number.isSafeInteger(v.height) &&
    v.height > 0
  );
}
function screen(d: unknown): d is Display {
  return (
    object(d) &&
    typeof d.name === "string" &&
    d.name.length > 0 &&
    rect(d.bounds) &&
    rect(d.work) &&
    typeof d.scale === "number" &&
    Number.isFinite(d.scale) &&
    d.scale > 0 &&
    typeof d.primary === "boolean" &&
    typeof d.usable === "boolean"
  );
}
function row(w: unknown): w is Row {
  return (
    object(w) &&
    typeof w.id === "string" &&
    w.id.length > 0 &&
    sections.some((s) => s === w.section) &&
    typeof w.assignment === "string" &&
    typeof w.missing === "boolean" &&
    (typeof w.display === "string" || (w.display === null && w.missing))
  );
}

export function parseLayout(reply: unknown): Layout {
  if (
    object(reply) &&
    typeof reply.dirty === "boolean" &&
    Array.isArray(reply.displays) &&
    reply.displays.every(screen) &&
    Array.isArray(reply.windows) &&
    reply.windows.every(row)
  ) {
    const { displays, windows, dirty } = reply;
    const names = new Set(displays.map((d) => d.name));
    const ids = new Set(windows.map((w) => w.id));
    if (
      names.size === displays.length &&
      displays.some((d) => d.usable) &&
      ids.size === windows.length &&
      ids.has("main") &&
      windows.every((w) => w.display === null || names.has(w.display))
    )
      return { displays, windows, dirty };
  }
  throw new Error("Invalid display arrangement.");
}

export function useDisplays(primary: boolean) {
  const [layout, setLayout] = useState<Layout>();
  const [error, report] = useState("");
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const run = useCallback(
    async (operation: Operation = { action: "inspect" }) => {
      const id = ++generation.current;
      const editing = operation.action !== "inspect";
      if (editing) setBusy(true);
      try {
        const data = parseLayout(
          await invoke<unknown>("desktop_layout", { operation }),
        );
        if (id === generation.current) {
          setLayout(data);
          report("");
        }
      } catch (e) {
        if (id === generation.current || editing) report(String(e));
      } finally {
        if (editing) setBusy(false);
      }
    },
    [],
  );
  useEffect(() => {
    if (!primary) return;
    let current = true;
    let timer: number | undefined;
    const listen = getCurrentWindow().listen("desktop-changed", () => {
      if (!current || timer !== undefined) return;
      timer = window.setTimeout(() => {
        timer = undefined;
        void run();
      }, 100);
    });
    void listen
      .then(() => {
        if (current) void run();
      })
      .catch((e) => {
        if (current) report(String(e));
      });
    return () => {
      current = false;
      generation.current++;
      window.clearTimeout(timer);
      void listen.then((stop) => stop()).catch(console.error);
    };
  }, [primary, run]);
  return { layout, error, busy, run };
}
export type DisplaysState = ReturnType<typeof useDisplays>;
