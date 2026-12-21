import { expect, test } from "vitest";
import { executors, parseReceipt, parseSnapshot } from "./health";
import { running, receipt } from "./fixtures.test-data";

test("only active and compatible executors are offered", () => {
  const active = {
    ...running,
    provider_enabled: true,
    provider_ready: true,
    features: ["diagnostic", "extension", "extension-gpu"],
  };
  expect(executors(active)).toEqual([
    "cpu",
    "gpu",
    "extension",
    "extension-gpu",
  ]);
  expect(executors({ ...active, gpu_enabled: false, gpu_pid: 0 })).toEqual([
    "cpu",
    "extension",
  ]);
  expect(executors({ ...active, cpu_pids: [], provider_ready: false })).toEqual(
    ["gpu"],
  );
  expect(executors({ ...running, database_ready: false })).toEqual([]);
  expect(executors({ state: "stopped", reason: null })).toEqual([]);
});

test("validates lifecycle variants and every required running field", () => {
  for (const state of ["new", "stopped", "starting"]) {
    const value = { state, reason: null };
    expect(parseSnapshot(value)).toEqual(value);
  }
  for (const state of [
    "failed",
    "recovering",
    "unavailable",
    "stale",
    "conflict",
  ]) {
    const value = { state, reason: "Details" };
    expect(parseSnapshot(value)).toEqual(value);
    expect(() => parseSnapshot({ state, reason: null })).toThrow();
  }
  expect(parseSnapshot(running)).toEqual(running);
  for (const key of Object.keys(running)) {
    expect(() => parseSnapshot({ ...running, [key]: undefined })).toThrow();
  }
});

test("rejects malformed status, PIDs, versions, flags, features and recovery", () => {
  const recovery = {
    worker_type: "cpu",
    reason: "Recovering",
    retry_after_seconds: 0,
    available: true,
  };
  for (const invalid of [
    null,
    [],
    "running",
    { state: "connecting", reason: null },
    { state: "stopped", reason: 42 },
    receipt,
    ...[
      { contract_major: 2 },
      { backend_pid: 0 },
      { supervisor_pid: 2 ** 32 },
      { cpu_pids: [1.5] },
      { gpu_pid: -1 },
      { gpu_enabled: false },
      { gpu_configured: false },
      { provider_enabled: "false" },
      { provider_ready: true },
      { provider_status: {} },
      { features: ["diagnostic", 1] },
      { features: [] },
      { database_ready: 1 },
      { dataset: "B".repeat(64) },
      { launch: " " },
      { worker_recovery: {} },
      ...[
        null,
        {},
        { ...recovery, worker_type: "unknown" },
        { ...recovery, retry_after_seconds: 2 ** 32 },
        { ...recovery, available: "true" },
      ].map((worker) => ({ worker_recovery: [worker] })),
    ].map((change) => ({ ...running, ...change })),
  ])
    expect(() => parseSnapshot(invalid)).toThrow("Invalid backend status");
});

test("only exact canonical uint64 receipt strings reach formatting", () => {
  expect(parseReceipt(receipt)).toEqual(receipt);
  expect(parseReceipt({ ...receipt, checksum: "0" }).checksum).toBe("0");
  for (const field of ["row_count", "checksum"]) {
    for (const invalid of [
      undefined,
      null,
      123,
      "",
      "01",
      "-1",
      "+1",
      "1e2",
      "1.0",
      "42 ",
      "18446744073709551616",
      "9".repeat(21),
    ]) {
      expect(() => parseReceipt({ ...receipt, [field]: invalid })).toThrow();
    }
  }
  for (const invalid of [
    null,
    running,
    {},
    { ...receipt, row_count: "0" },
    { ...receipt, submission_id: "id" },
    { ...receipt, worker_pid: 0 },
    { ...receipt, worker_pid: 2 ** 32 },
  ])
    expect(() => parseReceipt(invalid)).toThrow();
});
