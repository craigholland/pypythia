// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./main";
import type { Snapshot } from "./health";

const invoke = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
vi.mock("@grafloria/react", () => ({ GrafloriaFlow: () => null }));

let view: HTMLDivElement;
let root: Root;
const running: Snapshot = {
  state: "running",
  database_ready: true,
  gpu_pid: 7,
  gpu_configured: true,
};
let snapshot: Snapshot;
function delayedResponse() {
  let resolve!: (value: unknown) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<unknown>((ok, fail) => {
    resolve = ok;
    reject = fail;
  });
  return { promise, resolve, reject };
}
let pending: ReturnType<typeof delayedResponse>;

function button(text: string) {
  return Array.from(view.querySelectorAll("button")).find(
    (b) => b.textContent === text,
  )!;
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.useFakeTimers();
  localStorage.clear();
  view = document.createElement("div");
  document.body.appendChild(view);
  root = createRoot(view);
  snapshot = running;
  pending = delayedResponse();
  invoke
    .mockReset()
    .mockImplementation((_cmd, args) =>
      args.action === "diagnose" ? pending.promise : Promise.resolve(snapshot),
    );
});

afterEach(async () => {
  await act(async () => root.unmount());
  view.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test.each([true, false])(
  "pending request keeps its own inputs, success=%s",
  async (success) => {
    await act(async () => root.render(<App />));
    const input = view.querySelector("input")!;
    const worker = view.querySelector("select")!;
    const original = input.value;
    await act(async () => button("Run check").click());
    for (const control of [
      input,
      worker,
      button("New name"),
      button("Run check"),
    ]) {
      expect(control.disabled).toBe(true);
    }
    await act(async () => button("New name").click());
    await act(async () => {
      if (success)
        pending.resolve({ row_count: 1, checksum: 123, worker_pid: 7 });
      else pending.reject(new Error("lost response"));
    });
    expect(input.value).toBe(original);
    expect(localStorage.getItem("request")).toBe(original);
    expect(view.textContent).toContain(
      success ? "Checksum 123" : "lost response",
    );
    for (const control of [
      input,
      worker,
      button("New name"),
      button("Run check"),
    ]) {
      expect(control.disabled).toBe(false);
    }
    await act(async () => {
      worker.value = "gpu";
      worker.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(view.textContent).not.toContain("Checksum 123");
    await act(async () => button("New name").click());
    expect(input.value).not.toBe(original);
  },
);

test("a failed GPU can be released without disabling other types", async () => {
  snapshot = {
    ...running,
    gpu_enabled: true,
    gpu_pid: 0,
    provider_ready: true,
    features: ["extension-gpu"],
    worker_recovery: [
      {
        worker_type: "gpu",
        reason: "Recovery attempt failed",
        retry_after_seconds: 54,
        available: false,
      },
      {
        worker_type: "cpu",
        reason: "Worker lost",
        retry_after_seconds: 0,
        available: true,
      },
    ],
  };
  await act(async () => root.render(<App />));
  expect(view.textContent).toContain(
    "GPU is unavailable. Recovery attempt failed. Automatic retry in 54s.",
  );
  expect(view.textContent).toContain("CPU has reduced capacity");
  expect(view.textContent).toContain("Waiting for a replacement");
  expect(button("Run check").disabled).toBe(false);
  expect(
    view.querySelector<HTMLOptionElement>('option[value="gpu"]')!.disabled,
  ).toBe(true);
  expect(
    view.querySelector<HTMLOptionElement>('option[value="extension-gpu"]')!
      .disabled,
  ).toBe(false);
  await act(async () => button("Release GPU").click());
  expect(invoke).toHaveBeenCalledWith(
    "operate",
    expect.objectContaining({ action: "gpu-off" }),
  );
});

test("conflict survives refresh, polling and out-of-order responses until corrected", async () => {
  await act(async () => root.render(<App />));
  invoke.mockReturnValueOnce(pending.promise);
  await act(async () => vi.advanceTimersByTime(4000));
  snapshot = {
    ...running,
    state: "conflict",
    reason: "Configuration conflict",
  };
  await act(async () => button("Refresh").click());
  await act(async () => pending.resolve(running));
  for (let i = 0; i < 3; i++) {
    await act(async () => vi.advanceTimersByTime(4000));
    expect(view.textContent).toContain("Configuration conflict");
    expect(button("Run check").disabled).toBe(true);
    expect(button("Release GPU")).toBeUndefined();
    expect(button("Stop backend").disabled).toBe(false);
  }
  snapshot = running;
  await act(async () => vi.advanceTimersByTime(4000));
  expect(button("Run check").disabled).toBe(false);
  expect(view.textContent).not.toContain("Configuration conflict");
});
