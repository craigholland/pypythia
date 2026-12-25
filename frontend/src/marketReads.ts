import { invoke } from "@tauri-apps/api/core";
import { useEffect, useMemo, useState } from "react";
import {
  parseBarRead,
  parseCatalog,
  parseQuality,
  supportsMarkets,
  type BarRead,
  type Catalog,
} from "./market";
import type { Observation } from "./runtime";
import type { Section, View } from "./profile";

export type Entry = Catalog[number]["entries"][number];
export type Clock = NonNullable<View["timeframe"]>;
export const clocks: Record<
  Clock,
  BarRead[number]["series"][number]["timeframe"]
> = {
  "1W": "WEEK_1",
  "1D": "DAY_1",
  "4H": "HOUR_4",
  "1H": "HOUR_1",
  "15m": "MINUTE_15",
  "5m": "MINUTE_5",
};

type Task<T> = () => Promise<T>;
type Result<T> =
  { data: T; message?: never } | { message: string; data?: never };

// A render must lose its old points immediately, even before effect cleanup.
// Identity includes the launch and a fresh task on each explicit submission.
export function useRead<T>(task: Task<T> | null): Result<T> {
  const [last, save] = useState<{ task: Task<T>; result: Result<T> }>();
  useEffect(() => {
    if (!task) return;
    let active = true;
    async function read(current: Task<T>) {
      await Promise.resolve();
      if (!active) return;
      try {
        const data = await current();
        if (active) save({ task: current, result: { data } });
      } catch (error) {
        const message =
          error === "unavailable"
            ? "Market data unavailable."
            : error === "refused"
              ? "Read refused. Check the approved development range and full intervals."
              : "Read failed. Check the range or refresh the catalog.";
        if (active) save({ task: current, result: { message } });
      }
    }
    void read(task);
    return () => {
      active = false;
    };
  }, [task]);
  if (!task) return { message: "" };
  return last?.task === task ? last.result : { message: "Loading…" };
}

function page() {
  return { requestId: crypto.randomUUID(), limit: 256 };
}
function read(
  launch: string,
  kind: "catalog" | "bars" | "quality",
  request: unknown,
) {
  return invoke<unknown>("market_read", {
    launch,
    selection: { kind, request },
  });
}

export function useCatalog(s: Observation, section?: Section) {
  const launch = s.state === "running" && supportsMarkets(s) ? s.launch : "";
  const [revision, update] = useState(0);
  const [opened, open] = useState("");
  const enabled =
    launch &&
    (section === "Overview" || section === "Markets" || opened === launch);
  useEffect(() => {
    if (enabled || !launch) open(launch);
  }, [launch, enabled]);
  const task = useMemo(
    () =>
      enabled
        ? async () => {
            const request = { page: page() };
            return parseCatalog(
              request,
              await read(launch, "catalog", request),
            );
          }
        : null,
    [launch, enabled, revision],
  );
  const { data, message } = useRead(task);
  const entries = useMemo(() => data?.flatMap((p) => p.entries) ?? [], [data]);
  return {
    launch,
    visible: section === "Markets",
    view: s.subscription ?? 0,
    id: launch + "/" + revision,
    refresh: () => update((n) => n + 1),
    entries,
    policyRevision: data?.[0]?.page.policyRevision ?? "",
    message: !launch
      ? "Market data unavailable."
      : (message ??
        (entries.length ? "" : "No published development datasets.")),
  };
}

export type CatalogState = ReturnType<typeof useCatalog>;

export function inspect(
  { launch, policyRevision }: CatalogState,
  { key }: Entry,
  range: Entry["development"],
) {
  return async () => {
    const request = { page: page(), key, range, policyRevision };
    return parseQuality(request, await read(launch, "quality", request));
  };
}

export type Cursor = BarRead[number]["cursor"];
export type Ticket = { view: number; order: number };

export async function snapshot(
  { launch, policyRevision }: CatalogState,
  { key, priceScale }: Entry,
  range: Entry["development"],
  frames: Clock[],
  cursor: Cursor,
  advanceOneQuote: boolean,
  ticket: Ticket,
) {
  const request = {
    page: page(),
    query: {
      key,
      range,
      policyRevision,
      timeframes: frames.map((c) => clocks[c]),
      cursor,
      advanceOneQuote,
    },
  };
  const pages = parseBarRead(
    request,
    await invoke<unknown>("market_read", {
      launch,
      ticket,
      selection: { kind: "bars", request },
    }),
  );
  if (pages[0].priceScale !== priceScale || priceScale > 18)
    throw new Error("Invalid precision");
  return pages;
}

// Exact UTC editing. Date is only used for whole seconds.
export function utc(us: string) {
  const value = BigInt(us);
  const micros = ((value % 1000000n) + 1000000n) % 1000000n;
  const date = new Date(Number((value - micros) / 1000n));
  if (!Number.isFinite(date.getTime())) return "";
  return (
    date.toISOString().slice(0, -5).replace("T", " ") +
    (micros ? "." + String(micros).padStart(6, "0") : "")
  );
}

export function instant(input: string) {
  const parts = /^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.(\d{1,6}))?$/.exec(
    input,
  );
  if (!parts) return;
  const ms = Date.parse(parts[1].replace(" ", "T") + "Z");
  if (!Number.isFinite(ms) || utc(String(BigInt(ms) * 1000n)) !== parts[1])
    return;
  return String(BigInt(ms) * 1000n + BigInt((parts[2] ?? "").padEnd(6, "0")));
}
