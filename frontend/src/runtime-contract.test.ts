import { expect, test } from "vitest";
import fixture from "../../contracts/fixtures/health-mixed.json";
import { running } from "./fixtures.test-data";
import {
  executors,
  gpuStatus,
  parseRuntimeSnapshot,
  parseSnapshot,
  receiptTime,
} from "./health";
import { reading } from "./readings";

const mixed = { ...fixture, state: "running" };
const [cpu, gpu, batch] = mixed.worker_catalog.types;

test.each([
  { name: "healthy", cpuLost: false, batchLost: false },
  { name: "built-in", cpuLost: true, batchLost: false },
  { name: "unfamiliar", cpuLost: false, batchLost: true },
  { name: "mixed", cpuLost: true, batchLost: true },
  { name: "restored", cpuLost: false, batchLost: false },
])("$name recovery keeps legacy health usable", ({ cpuLost, batchLost }) => {
  const value = {
    ...mixed,
    worker_recovery: cpuLost ? mixed.worker_recovery : [],
    worker_catalog: {
      types: [
        cpuLost ? cpu : { ...cpu, recovery: null },
        gpu,
        batchLost ? batch : { ...batch, recovery: null, available: true },
      ],
    },
  };
  const legacy = parseSnapshot(value);
  expect(executors(legacy)).toEqual(["cpu", "gpu"]);
  const current = parseRuntimeSnapshot(value);
  if (current.state !== "running") throw new Error("Expected running");
  expect(executors(current)).toEqual(
    batchLost ? ["cpu", "gpu"] : ["cpu", "gpu", "example-batch"],
  );
  expect(current.catalog?.get("example-batch")?.label).toBe("Example batch");
  expect(current.worker_recovery.map((r) => r.worker_type)).toEqual([
    ...(cpuLost ? ["cpu"] : []),
    ...(batchLost ? ["example-batch"] : []),
  ]);
});

test("legacy choices reflect lost capacity, GPU intent and provider readiness", () => {
  const blocked = {
    ...mixed,
    gpu_pid: 0,
    gpu_enabled: false,
    provider_ready: false,
    features: ["diagnostic", "extension", "extension-gpu"],
    worker_recovery: [{ ...mixed.worker_recovery[0], available: false }],
  };
  expect(executors(parseSnapshot(blocked))).toEqual([]);
  expect(
    executors(parseSnapshot({ ...blocked, provider_ready: true })),
  ).toEqual([]);
  expect(executors(parseSnapshot({ ...mixed, cpu_pids: [] }))).toEqual(["gpu"]);
});

test("an unfamiliar key in field 14 rejects the entire legacy snapshot", () => {
  const invalid = { ...mixed.worker_recovery[0], worker_type: "example-batch" };
  for (const list of [[invalid], [...mixed.worker_recovery, invalid]]) {
    expect(() => parseSnapshot({ ...mixed, worker_recovery: list })).toThrow(
      "Invalid backend status",
    );
  }
});

test("absent, null and explicitly empty catalogs are distinct", () => {
  const legacy = { ...running, worker_recovery: mixed.worker_recovery };
  expect(parseRuntimeSnapshot(legacy)).toEqual(legacy);
  expect(
    parseRuntimeSnapshot({ ...legacy, worker_catalog: null }),
  ).toMatchObject(legacy);
  expect(
    parseRuntimeSnapshot({ ...legacy, worker_catalog: { types: [] } }),
  ).toMatchObject({
    worker_recovery: [],
  });
});

test("an authoritative catalog can restrict legacy actions even outside recovery", () => {
  for (const types of [
    [],
    [{ ...cpu, available: false, recovery: null }],
    [{ ...gpu, owner: 99 }],
  ]) {
    const value = { ...mixed, worker_catalog: { types } };
    expect(executors(parseRuntimeSnapshot(value))).toEqual([]);
  }
  expect(executors(parseRuntimeSnapshot(mixed))).toEqual(["cpu", "gpu"]);
});

test("invalid keyed recovery cannot silently override legacy state", () => {
  for (const types of [[batch, batch], [{ ...batch, recovery: {} }], [null]]) {
    expect(() =>
      parseRuntimeSnapshot({ ...mixed, worker_catalog: { types } }),
    ).toThrow();
  }
});

test("only validated requirements can advertise GPU readiness, with built-in fallback on legacy hosts", () => {
  for (const [snapshot, expected] of [
    [running, "Ready"],
    [{ ...running, gpu_pid: 0, gpu_enabled: false }, "Off"],
    [
      { ...running, gpu_pid: 0, gpu_enabled: false, gpu_configured: false },
      "Unconfigured",
    ],
    [
      {
        ...running,
        gpu_pid: 0,
        catalog: { xyz: { ready: true, gpu: true } },
        catalogChoices: ["xyz"],
        unknown: 1,
      },
      "Unavailable",
    ],
    [{ ...mixed, worker_catalog: { types: [] } }, "Unavailable"],
    [
      { ...mixed, worker_catalog: { types: [{ ...gpu, owner: 3 }] } },
      "Unavailable",
    ],
    [
      { ...mixed, worker_catalog: { types: [{ ...cpu, label: "GPU" }] } },
      "Unavailable",
    ],
  ] as const) {
    const value = parseRuntimeSnapshot(snapshot);
    if (value.state !== "running") throw new Error("Expected running");
    expect(gpuStatus(value)).toBe(expected);
    expect(executors(value)).not.toContain("xyz");
  }
});

test("age uses the exact native decimal time, isolates a bad clock and respects the three-second boundary", () => {
  const time = receiptTime({ desktop_received_at_unix_ms: "9007199254740993" });
  const at = (age: bigint) =>
    reading(
      { ...mixed.resources.machine, observed_at_unix_ms: String(time - age) },
      time,
    );
  expect(at(3000n)).toMatchObject({ stale: false, load: "0%", memory: "0 B" });
  expect(at(3001n)?.stale).toBe(true);
  expect(at(-1n)).toMatchObject({ stale: true, age: "Clock mismatch" });
  expect(
    reading(
      {
        ...mixed.resources.machine,
        utilization_percent: 0.001,
        memory_limit_bytes: "0",
      },
      time,
    ),
  ).toMatchObject({ load: "<0.1%", capacity: "0 B", share: null });
});

test("scoped telemetry preserves exact measured zeros and isolates malformed counters", () => {
  const resources = {
    ...mixed.resources,
    machine: {
      ...mixed.resources.machine,
      memory_limit_bytes: "18446744073709551615",
    },
    job: {
      ...mixed.resources.job,
      memory_used_bytes: 9007199254740992,
      utilization_percent: 101,
    },
    gpu: { ...mixed.resources.machine, observed_at_unix_ms: "-1" },
  };
  const decoded = parseRuntimeSnapshot({ ...mixed, resources });
  if (decoded.state !== "running") throw new Error("Expected running");
  expect(decoded.resources?.machine).toEqual(resources.machine);
  expect(decoded.resources?.job).toEqual(mixed.resources.job);
  expect(decoded.resources?.gpu).toBeNull();
  expect(executors(decoded)).toContain("cpu");
});
