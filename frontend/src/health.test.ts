import { expect, test } from "vitest";
import { executors } from "./health";
const connected = { state: "running", database_ready: true };
test("only active and compatible executors are offered", () => {
  expect(executors({ ...connected, provider_ready: true })).toEqual(["cpu"]);
  expect(
    executors({
      ...connected,
      gpu_pid: 5,
      features: ["extension", "extension-gpu"],
      provider_ready: true,
    }),
  ).toEqual(["cpu", "gpu", "extension", "extension-gpu"]);
  expect(
    executors({
      ...connected,
      gpu_pid: 0,
      features: ["extension", "extension-gpu"],
      provider_ready: true,
    }),
  ).toEqual(["cpu", "extension"]);
});
test("unavailable storage and stopped runtimes disable submission", () => {
  expect(executors({ ...connected, database_ready: false })).toEqual([]);
  expect(executors({ ...connected, state: "stopped" })).toEqual([]);
});
