import { expect, test } from "vitest";
import events from "../../contracts/fixtures/runtime-events.json";
import health from "../../contracts/fixtures/health-mixed.json";
import { parseRuntimeSnapshot } from "./health";

const { event_id, occurred_at_unix_ms, launch } = events.events[0];
const transition = {
  event_id,
  occurred_at_unix_ms,
  launch,
  kind: "backend_stopped",
};
const offline = {
  state: "stopped",
  reason: null,
  transition,
  history_incomplete: true,
};

test("preserves a confirmed identity for reconciliation, separate from journal order", () => {
  expect(parseRuntimeSnapshot(offline)).toEqual(offline);
  const failed = {
    state: "failed",
    reason: "Unavailable",
    transition: { ...transition, kind: "backend_failed" },
  };
  expect(parseRuntimeSnapshot(failed)).toEqual(failed);
  expect(BigInt(events.next.sequence)).toBe(9007199254740994n);
});

test("retains outage warnings without inventing offline confirmations", () => {
  for (const state of [
    "new",
    "failed",
    "starting",
    "recovering",
    "stale",
    "unavailable",
    "conflict",
  ]) {
    const snapshot = parseRuntimeSnapshot({
      ...offline,
      state,
      reason: "Unavailable",
    });
    expect(snapshot.history_incomplete).toBe(true);
    expect(snapshot).not.toHaveProperty("transition");
  }
  for (const patch of [
    { launch: "old" },
    { event_id: "" },
    { occurred_at_unix_ms: 1 },
    { occurred_at_unix_ms: "9223372036854775808" },
  ]) {
    expect(
      parseRuntimeSnapshot({
        ...offline,
        transition: { ...transition, ...patch },
      }),
    ).not.toHaveProperty("transition");
  }
});

test("absent support, current availability and historical gaps are distinct", () => {
  const current = { ...health, state: "running" };
  const feed = { available: false, history_incomplete: true };
  expect(parseRuntimeSnapshot({ ...current, event_feed: feed })).toMatchObject({
    event_feed: feed,
    history_incomplete: true,
  });
  for (const event_feed of [null, undefined, { available: "yes" }])
    expect(parseRuntimeSnapshot({ ...current, event_feed })).toMatchObject({
      state: "running",
      event_feed: undefined,
    });
});

test("running status never exposes a stale supervisor confirmation", () => {
  const current = { ...health, state: "running", transition };
  expect(parseRuntimeSnapshot(current)).not.toHaveProperty("transition");
});
