// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import health from "../../contracts/fixtures/health-mixed.json";
import { App } from "./main";
import { running, receipt } from "./fixtures.test-data";

const invoke = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
vi.mock("@grafloria/react", () => ({ GrafloriaFlow: () => null }));

let view: HTMLDivElement;
let root: Root;
let snapshot: unknown;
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
      args.action === "diagnose" || args.action === "receipt"
        ? pending.promise
        : Promise.resolve(snapshot),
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
      button("Get receipt"),
      button("Run check"),
    ]) {
      expect(control.disabled).toBe(true);
    }
    await act(async () => button("New name").click());
    await act(async () => {
      if (success)
        pending.resolve({ ...receipt, row_count: "1", checksum: "123" });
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
      button("Get receipt"),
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

test.each(["__proto__", "constructor", "toString"])(
  "recovery displays the literal key %s without inherited labels",
  async (key) => {
    const batch = health.worker_catalog.types[2];
    const worker = {
      ...batch,
      requirements: { ...batch.requirements, worker_type: key },
    };
    snapshot = {
      ...health,
      state: "running",
      worker_catalog: {
        types: [...health.worker_catalog.types.slice(0, 2), worker],
      },
    };
    await act(async () => root.render(<App />));
    expect(view.textContent).toContain(key + " is unavailable");
    expect(view.textContent).toContain("CPU has reduced capacity");
    expect(button("Run check").disabled).toBe(false);
    expect(view.querySelector("select")!.value).toBe("cpu");
  },
);

test.each([
  ["provider owns a built-in key", { owner: 2 }],
  [
    "disabled GPU required",
    {
      requirements: {
        ...health.worker_catalog.types[1].requirements,
        worker_type: "cpu",
      },
    },
  ],
  ["missing resource declaration", { requirements: { worker_type: "cpu" } }],
  ["unsupported owner", { owner: 91 }],
  ["unsupported input", { accepts_input_ref: true }],
  ["unavailable", { available: false }],
] as const)(
  "cannot submit when the catalog contradicts CPU capability: %s",
  async (_, fields) => {
    const cpu = {
      ...health.worker_catalog.types[0],
      recovery: null,
      ...fields,
    };
    snapshot = {
      ...running,
      gpu_pid: 0,
      gpu_enabled: false,
      worker_catalog: { types: [cpu] },
    };
    await act(async () => root.render(<App />));
    expect(button("Run check").disabled).toBe(true);
    expect(button("Get receipt").disabled).toBe(false);
    await act(async () => button("Run check").click());
    expect(invoke).not.toHaveBeenCalledWith(
      "operate",
      expect.objectContaining({ action: "diagnose" }),
    );
  },
);

test("a failed GPU can be released without disabling other types", async () => {
  snapshot = {
    ...running,
    gpu_enabled: true,
    gpu_pid: 0,
    provider_enabled: true,
    provider_ready: true,
    worker_catalog: {
      types: [
        {
          ...health.worker_catalog.types[0],
          recovery: { reason: "Worker lost", retry_after_seconds: 0 },
        },
        {
          ...health.worker_catalog.types[1],
          available: false,
          recovery: {
            reason: "Recovery attempt failed",
            retry_after_seconds: 54,
          },
        },
        {
          ...health.worker_catalog.types[2],
          available: true,
          label: "Compute node",
          recovery: null,
          requirements: {
            ...health.worker_catalog.types[1].requirements,
            worker_type: "example-device",
          },
        },
      ],
    },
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
    view.querySelector<HTMLOptionElement>('option[value="example-device"]')!
      .disabled,
  ).toBe(false);
  expect(view.textContent).toContain("Compute node");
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

test.each(["cpu", "extension-gpu"])(
  "lookup by name ignores the %s selection and does not change saved choices",
  async (selection) => {
    snapshot = { ...running, gpu_enabled: false, gpu_pid: 0 };
    localStorage.setItem("request", "previous");
    localStorage.setItem("executor", selection);
    await act(async () => root.render(<App />));
    expect(button("Run check").disabled).toBe(selection !== "cpu");
    expect(button("Get receipt").disabled).toBe(false);
    await act(async () => button("Get receipt").click());
    expect(button("Run check").disabled).toBe(true);
    expect(invoke).toHaveBeenLastCalledWith("operate", {
      action: "receipt",
      label: "previous",
      executor: "",
    });
    await act(async () => pending.resolve(receipt));
    expect(view.textContent).toContain(
      BigInt(receipt.row_count).toLocaleString(),
    );
    expect(view.textContent).toContain("Checksum 18446744073709551615");
    expect(localStorage.getItem("executor")).toBe(selection);
    expect(invoke).toHaveBeenCalledTimes(3);
  },
);

test("lookup needs a valid name and reachable storage, but no workers", async () => {
  localStorage.setItem("request", "bad/name");
  snapshot = { ...running, cpu_pids: [], gpu_enabled: false, gpu_pid: 0 };
  await act(async () => root.render(<App />));
  expect(button("Get receipt").disabled).toBe(true);
  await act(async () => button("New name").click());
  expect(button("Get receipt").disabled).toBe(false);
  expect(button("Run check").disabled).toBe(true);
  snapshot = { ...running, database_ready: false };
  await act(async () => button("Refresh").click());
  expect(button("Get receipt").disabled).toBe(true);
  expect(button("Run check").disabled).toBe(true);
});

test.each(["missing", "malformed"])(
  "a %s receipt never falls back to a submission",
  async (kind) => {
    await act(async () => root.render(<App />));
    await act(async () => button("Get receipt").click());
    await act(async () => {
      if (kind === "missing") pending.reject(new Error("No saved request"));
      else pending.resolve({ ...receipt, checksum: "18446744073709551616" });
    });
    expect(view.textContent).toContain(
      kind === "missing" ? "No saved request" : "Invalid diagnostic receipt",
    );
    expect(view.textContent).not.toContain("Checksum");
    expect(localStorage.getItem("request")).toBeNull();
    expect(invoke).toHaveBeenCalledTimes(3);
    expect(invoke).toHaveBeenLastCalledWith(
      "operate",
      expect.objectContaining({ action: "receipt" }),
    );
  },
);

test("a slow poll wins across ticks, then failure and malformed responses recover", async () => {
  await act(async () => root.render(<App />));
  invoke.mockReturnValueOnce(pending.promise);
  await act(async () => vi.advanceTimersByTime(16000));
  expect(invoke).toHaveBeenCalledTimes(3);
  await act(async () => pending.resolve({ ...running, backend_pid: 202 }));
  expect(view.textContent).toContain("PID 202");
  invoke.mockRejectedValueOnce(new Error("offline"));
  await act(async () => vi.advanceTimersByTime(4000));
  expect(view.textContent).toContain("offline");
  expect(button("Get receipt").disabled).toBe(true);
  invoke.mockResolvedValueOnce({ state: "running" });
  await act(async () => vi.advanceTimersByTime(4000));
  expect(view.textContent).toContain("Invalid backend status");
  await act(async () => vi.advanceTimersByTime(4000));
  expect(button("Get receipt").disabled).toBe(false);
  expect(view.textContent).toContain("PID 101");
  expect(view.querySelector('[role="alert"]')).toBeNull();
});

test.each([true, false])(
  "manual refresh supersedes late startup, startup success=%s",
  async (success) => {
    invoke.mockReturnValueOnce(pending.promise);
    await act(async () => root.render(<App />));
    await act(async () => vi.advanceTimersByTime(8000));
    expect(invoke).toHaveBeenCalledTimes(1);
    await act(async () => button("Refresh").click());
    await act(async () => {
      if (success) pending.resolve({ state: "stopped", reason: null });
      else pending.reject(new Error("stale startup"));
    });
    expect(invoke).toHaveBeenCalledTimes(2);
    expect(view.textContent).toContain("PID 101");
    expect(view.textContent).not.toContain("stale startup");
  },
);

test("a failed refresh during startup still allows polling to recover", async () => {
  invoke.mockReturnValueOnce(pending.promise);
  await act(async () => root.render(<App />));
  invoke.mockRejectedValueOnce(new Error("refresh failed"));
  await act(async () => button("Refresh").click());
  await act(async () => pending.resolve(running));
  expect(view.textContent).toContain("refresh failed");
  await act(async () => vi.advanceTimersByTime(4000));
  expect(view.textContent).toContain("PID 101");
});

test("malformed startup reports a safe error and polling resumes", async () => {
  invoke.mockResolvedValueOnce(receipt);
  await act(async () => root.render(<App />));
  expect(invoke).toHaveBeenLastCalledWith("mounted", {
    snapshot: { error: "Error: Invalid backend status" },
  });
  expect(button("Run check").disabled).toBe(true);
  await act(async () => vi.advanceTimersByTime(4000));
  expect(button("Run check").disabled).toBe(false);
});

test.each(["Get receipt", "Run check", "Stop backend"])(
  "%s outranks a late automatic failure",
  async (action) => {
    await act(async () => root.render(<App />));
    const poll = delayedResponse();
    invoke.mockReturnValueOnce(poll.promise);
    await act(async () => vi.advanceTimersByTime(4000));
    snapshot = { state: "stopped", reason: null };
    await act(async () => button(action).click());
    await act(async () => pending.resolve(receipt));
    await act(async () => vi.advanceTimersByTime(8000));
    expect(invoke).toHaveBeenCalledTimes(4);
    await act(async () => poll.reject(new Error("stale failure")));
    expect(view.textContent).not.toContain("stale failure");
    expect(view.textContent).toContain(
      action === "Stop backend" ? "stopped" : "Checksum",
    );
  },
);

test.each(["startup", "poll", "action"])(
  "unmount discards a pending %s and clears the timer",
  async (stage) => {
    if (stage === "startup") invoke.mockReturnValueOnce(pending.promise);
    await act(async () => root.render(<App />));
    if (stage === "poll") {
      invoke.mockReturnValueOnce(pending.promise);
      await act(async () => vi.advanceTimersByTime(4000));
    }
    if (stage === "action")
      await act(async () => button("Get receipt").click());
    const count = invoke.mock.calls.length;
    await act(async () => root.unmount());
    await act(async () =>
      pending.resolve(stage === "action" ? receipt : running),
    );
    await act(async () => vi.advanceTimersByTime(12000));
    expect(invoke).toHaveBeenCalledTimes(count);
    expect(view.textContent).toBe("");
  },
);
