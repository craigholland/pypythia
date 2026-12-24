// @vitest-environment jsdom
import { act, StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { running } from "./fixtures.test-data";
import mixed from "../../contracts/fixtures/health-mixed.json";
import page from "../../contracts/fixtures/runtime-events.json";
import { parseInbox } from "./notifications";
import { App } from "./main";
import { parseProfile, type Edit } from "./profile";
import { parseLayout } from "./displays";

const invoke = vi.hoisted(() => vi.fn());
const controls = vi.hoisted(() => ({
  minimize: vi.fn(),
  toggleMaximize: vi.fn(),
  close: vi.fn(),
  destroy: vi.fn(),
}));
type CloseHandler = (event: { preventDefault: () => void }) => void;
const listeners = new Set<CloseHandler>();
type Listener = (event: { payload: unknown }) => void;
const events = new Map<string, Set<Listener>>();
async function listen(event: string, listener: Listener) {
  const set = events.get(event) ?? new Set<Listener>();
  set.add(listener);
  events.set(event, set);
  return () => set.delete(listener);
}
function emit(event: string, payload: unknown) {
  for (const listener of events.get(event) ?? []) listener({ payload });
}
const rect = { x: 0, y: 0, width: 1920, height: 1080 };
const layout = {
  displays: [
    {
      name: "right",
      bounds: rect,
      work: rect,
      scale: 1.5,
      primary: true,
      usable: true,
    },
  ],
  windows: [
    {
      id: "main",
      display: "right",
      assignment: "right",
      missing: false,
      section: "Overview",
    },
  ],
  dirty: false,
};
const inspect = vi.fn(async (): Promise<unknown> => layout);
const approve = vi.fn(async () => true);
const onCloseRequested =
  vi.fn<(handler: CloseHandler) => Promise<() => void>>();
vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({ ...controls, onCloseRequested, listen }),
}));

// Tauri destroys a window automatically if a listener does not cancel the event.
function nativeClose() {
  expect(listeners.size).toBe(1);
  for (const handler of listeners) {
    const preventDefault = vi.fn();
    handler({ preventDefault });
    expect(preventDefault).toHaveBeenCalledOnce();
  }
}
vi.mock("@grafloria/react", () => ({ GrafloriaFlow: () => null }));
let nextId = 0;
vi.mock("@tauri-apps/api/core", () => ({
  invoke,
  Channel: class {
    id = ++nextId;
    constructor(public onmessage: (value: unknown) => void) {}
  },
}));

const observers = new Map<number, (value: unknown) => void>();
const feeds = new Map<number, (value: unknown) => void>();
const entries = page.events.map((e) => ({
  ...e,
  generation: page.next.generation,
}));
const current = {
  status: "current",
  incomplete: false,
  storage_failed: false,
  history: {
    events: entries,
    expired_at: null,
    replaced_at: null,
    missing: [],
  },
};
async function notify(inbox: unknown) {
  await act(async () => {
    for (const send of feeds.values()) send(inbox);
  });
}
let latest: unknown;
async function publish(snapshot: unknown) {
  latest = snapshot;
  await act(async () => {
    for (const receive of observers.values()) receive(snapshot);
  });
}
const roots = new Map<HTMLElement, Root>();
const defaults = {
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
const desktop = vi.fn<(change: Edit | { action: "load" }) => Promise<unknown>>(
  async (change) => ({ ...defaults, ...change }),
);

async function mount(primary = true) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  roots.set(container, root);
  await act(async () =>
    root.render(
      <StrictMode>
        <App primary={primary} />
      </StrictMode>,
    ),
  );
  return container;
}
function button(container: Element, name: string) {
  return Array.from(container.querySelectorAll("button")).find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent.trim()) === name,
  )!;
}
async function click(target: HTMLButtonElement) {
  await act(async () => {
    target.focus();
    target.click();
  });
}
async function f11(target: Element) {
  const event = new KeyboardEvent("keydown", {
    key: "F11",
    bubbles: true,
    cancelable: true,
  });
  await act(async () => {
    target.dispatchEvent(event);
  });
  expect(event.defaultPrevented).toBe(true);
}

beforeEach(() => {
  latest = running;
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  for (const control of Object.values(controls))
    control.mockReset().mockResolvedValue(undefined);
  onCloseRequested.mockReset().mockImplementation(async (handler) => {
    listeners.add(handler);
    return () => {
      listeners.delete(handler);
    };
  });
  controls.close.mockImplementation(async () => nativeClose());
  inspect.mockReset();
  approve.mockReset();
  invoke.mockReset().mockImplementation(async (cmd, args) => {
    if (cmd === "desktop_layout") return inspect();
    if (cmd === "desktop_close") return approve();
    if (cmd === "desktop_profile") return desktop(args.change);
    if (cmd === "subscribe") {
      feeds.set(args.updates.id, args.notifications.onmessage);
      observers.set(args.updates.id, args.updates.onmessage);
      args.updates.onmessage(latest);
    }
    if (cmd === "unsubscribe") {
      observers.delete(args.id);
      feeds.delete(args.id);
    }
  });
  desktop.mockClear();
});

afterEach(async () => {
  for (const [container, root] of roots) {
    await act(async () => root.unmount());
    container.remove();
  }
  roots.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  expect(observers.size).toBe(0);
  expect(feeds.size).toBe(0);
  expect(listeners.size).toBe(0);
  for (const set of events.values()) expect(set.size).toBe(0);
  expect(
    invoke.mock.calls
      .map(([cmd]) => cmd)
      .every((cmd) =>
        [
          "subscribe",
          "unsubscribe",
          "mounted",
          "desktop_profile",
          "desktop_layout",
          "desktop_close",
          "desktop_ready",
        ].includes(cmd),
      ),
  ).toBe(true);
});

test("one retained view per destination, with honest empty regions", async () => {
  const main = await mount();
  const nav = main.querySelector("nav")!;
  const destinations = [
    "Overview",
    "Markets",
    "Fundamentals",
    "Indicators",
    "Expression Designer",
    "Experiments",
    "Results",
  ];
  const views = Array.from(main.querySelectorAll<HTMLElement>(".view"));
  expect(
    Array.from(nav.querySelectorAll("button"), (b) => b.textContent),
  ).toEqual(destinations);
  expect(views.map((v) => v.getAttribute("aria-label"))).toEqual(destinations);
  for (const [index, name] of destinations.entries()) {
    await click(button(nav, name));
    expect(nav.querySelector("[aria-current=page]")?.textContent).toBe(name);
    const view = main.querySelector(".view:not([hidden])")!;
    expect(view).toBe(views[index]);
    if (name === "Overview") {
      expect(view.querySelectorAll(".deck .panel")).toHaveLength(6);
      expect(view.textContent).toContain("MachineUnavailable");
      expect(view.textContent).toContain("ProviderDisabled");
      expect(view.textContent).toContain("Requires the optional provider.");
      expect(view.textContent).toContain("No active experiments");
      expect(view.textContent).toContain("No recent research");
      expect(view.textContent).toContain("Market data unavailable");
    } else if (name === "Markets") {
      expect(
        Array.from(view.querySelectorAll(".chart .mono"), (a) => a.textContent),
      ).toEqual(["1W", "1D", "4H", "1H", "15m", "5m"]);
      expect(view.textContent).toContain("Market data unavailable");
      for (const title of ["Tools", "Fundamentals", "Entry check", "Replay"])
        expect(view.textContent).toContain(title);
    } else if (name === "Expression Designer") {
      for (const title of [
        "Node library",
        "Expression canvas",
        "Inspector",
        "Signal preview",
        "Timeline",
      ])
        expect(view.textContent).toContain(title);
    } else {
      expect(view.querySelector("svg")).toBeTruthy();
      expect(view.querySelector("h1")?.textContent).toBe(name);
      expect(view.querySelector("p")?.textContent).toBeTruthy();
      expect(view.textContent).toContain("Under Development");
    }
  }
  await click(button(nav, "Markets"));
  expect(main.querySelector(".view:not([hidden])")).toBe(views[1]);
});

test("simultaneous mounts observe the same runtime without polling or sharing navigation", async () => {
  const main = await mount();
  const other = await mount(false);
  expect(observers.size).toBe(2);
  for (const name of ["Settings", "Displays", "Notifications"]) {
    expect(button(main, name)).toBeTruthy();
    expect(button(other, name)).toBeUndefined();
  }
  await click(button(main, "Open Markets"));
  await click(button(other, "Open Designer"));
  await act(async () => {
    for (const receive of observers.values())
      receive({ state: "stopped", reason: null });
    vi.advanceTimersByTime(20000);
  });
  for (const view of [main, other])
    expect(view.querySelector("footer")?.textContent).toContain(
      "Backend stopped",
    );
  expect(main.querySelector("[aria-current]")?.textContent).toBe("Markets");
  expect(other.querySelector("[aria-current]")?.textContent).toBe(
    "Expression Designer",
  );
  await act(async () => roots.get(other)!.render(null));
  expect(observers.size).toBe(1);
  await act(async () => roots.get(other)!.render(<App primary={false} />));
  expect(observers.size).toBe(2);
  expect(main.querySelector("[aria-current]")?.textContent).toBe("Markets");
});

test("a later subscriber replays the same scoped samples with the same freshness in every view", async () => {
  const zero = mixed.resources.machine;
  const time = Number(zero.observed_at_unix_ms);
  vi.setSystemTime(time);
  const snapshot = {
    ...running,
    desktop_received_at_unix_ms: String(time),
    resources: {
      machine: zero,
      job: {
        ...mixed.resources.job,
        observed_at_unix_ms: String(time - 3001),
        memory_limit_bytes: "18446744073709551615",
      },
      gpu: {
        ...zero,
        observed_at_unix_ms: String(time - 3000),
        utilization_percent: 12.471655328798185,
      },
    },
  };
  latest = snapshot;
  const main = await mount();
  await act(async () => vi.advanceTimersByTime(3500));
  const other = await mount(false);
  for (const view of [main, other]) {
    const [machine, job, gpu] = view.querySelectorAll(".overview .scope");
    expect(machine.textContent).toContain("CPU0%Physical RAM0 BTotal32 GiB");
    expect(machine.querySelectorAll("meter")).toHaveLength(2);
    expect(job.textContent).toContain("Stale");
    expect(job.textContent).toContain("CommittedUnavailableJob limit16 EiB");
    expect(job.querySelector("meter")).toBeNull();
    expect(gpu.textContent).toContain("Utilization12.5%");
    const footer = view.querySelector("footer")!;
    expect(footer.textContent).toContain("Machine CPU 0%");
    expect(footer.textContent).toContain("Machine RAM 0 B");
    expect(footer.textContent).toContain("GPU Ready · Device 12.5%");
    expect(footer.textContent).not.toMatch(/Stale|experiment/i);
    await click(button(footer, "Machine CPU 0%"));
    expect(view.querySelector("dialog")?.getAttribute("aria-label")).toBe(
      view === main ? "Settings" : "Runtime Diagnostics",
    );
    expect(view.querySelector("dialog")?.textContent).toContain(
      "18446744073709551615 B",
    );
    expect(view.querySelector("dialog")?.textContent).toContain(
      "12.471655328798185%",
    );
    expect(button(view, "Get receipt").disabled).toBe(false);
  }
  await publish({
    ...snapshot,
    desktop_received_at_unix_ms: String(time + 3500),
  });
  for (const view of [main, other])
    expect(view.querySelectorAll("footer .attention")).toHaveLength(3);
  await publish({ ...running, launch: "b".repeat(32) });
  for (const view of [main, other]) {
    expect(view.querySelector("footer")?.textContent).toContain(
      "Machine CPU Unavailable",
    );
    expect(view.querySelector(".scope details")).toBeNull();
  }
});

test("catalog-only GPU follows a newly named worker through cooldown, recovery and provider loss", async () => {
  const main = await mount();
  const other = await mount(false);
  await click(button(main, "Runtime Diagnostics"));
  await click(button(other, "Markets"));
  await click(button(other, "Backend running"));
  const [cpu, gpu, provider] = mixed.worker_catalog.types;
  const type = {
    ...provider,
    requirements: { ...gpu.requirements, worker_type: "render-2" },
    label: "Compute node",
  };
  for (const [ready, lost, expected] of [
    [true, false, "Ready"],
    [false, false, "Recovering"],
    [true, false, "Ready"],
    [false, true, "Unavailable"],
    [true, false, "Ready"],
  ] as const) {
    await publish({
      ...mixed,
      state: "running",
      gpu_pid: 0,
      provider_ready: !lost,
      provider_status: lost ? "disconnected" : "ready",
      worker_catalog: {
        types: [
          cpu,
          {
            ...type,
            available: ready,
            recovery: ready || lost ? null : type.recovery,
          },
        ],
      },
    });
    for (const view of [main, other]) {
      expect(view.querySelector("footer")?.textContent).toContain(
        "GPU " + expected + " · Device Unavailable",
      );
      expect(view.querySelector("footer")?.textContent).toContain(
        lost ? "Provider Disconnected" : "Provider Ready",
      );
      for (const area of view.querySelectorAll(".overview, .diagnostics")) {
        expect(area.querySelector(".worker-title")?.textContent).toContain(
          "GPU readiness · " + expected,
        );
        expect(
          area.querySelectorAll('.workers dt[title="render-2"]'),
        ).toHaveLength(1);
      }
      expect(view.querySelector('option[value="render-2"]')?.textContent).toBe(
        "Compute node",
      );
      expect(
        view.querySelector<HTMLOptionElement>('option[value="render-2"]')
          ?.disabled,
      ).toBe(!ready);
      expect(
        view.textContent?.includes(
          "Compute node (render-2) is unavailable. cooldown. Automatic retry in 30s.",
        ),
      ).toBe(!ready && !lost);
      expect(button(view, "Run check").disabled).toBe(false);
    }
  }
  expect(other.querySelector("nav [aria-current]")?.textContent).toBe(
    "Markets",
  );
});

test("F11 affects only its own window and restores its panels and keyboard focus", async () => {
  const main = await mount();
  const other = await mount(false);
  const tab = button(other, "Expression Designer");
  await click(tab);
  const inspector = other.querySelector(".inspector");
  await f11(tab);
  const exit = other.querySelector(".exit-focus")!;
  expect(document.activeElement).toBe(exit);
  expect(main.querySelector(".focused")).toBeNull();
  expect(other.querySelector(".focused")).toBeTruthy();
  await f11(exit);
  expect(document.activeElement).toBe(tab);
  expect(other.querySelector(".focused")).toBeNull();
  expect(other.querySelector(".inspector")).toBe(inspector);
});

test("F11 is usable from startup and has a visible exit", async () => {
  const main = await mount();
  await f11(document.body);
  await click(main.querySelector<HTMLButtonElement>(".exit-focus")!);
  expect(main.querySelector(".focused")).toBeNull();
});

test("primary controls expose diagnostics, notifications and native actions", async () => {
  const main = await mount();
  await click(button(main, "Notifications"));
  expect(main.querySelector("dialog[open]")?.textContent).toContain(
    "Waiting for runtime status",
  );
  await click(button(main, "Close dialog"));
  await click(button(main, "Settings"));
  await click(button(main.querySelector("dialog")!, "Runtime Diagnostics"));
  expect(button(main, "Run check").disabled).toBe(false);
  await f11(button(main, "Run check"));
  expect(main.querySelector(".focused")).toBeNull();
  await click(button(main, "Close dialog"));
  await click(button(main, "Backend running"));
  expect(button(main, "Get receipt").disabled).toBe(false);
  await click(button(main, "Close dialog"));
  await click(button(main, "Minimize"));
  await click(button(main, "Maximize or restore"));
  await click(button(main, "Close window"));
  for (const control of Object.values(controls))
    expect(control).toHaveBeenCalledTimes(1);
});

test("ordinary navigation and chart selection resume without a layout save or startup", async () => {
  const main = await mount();
  await click(button(main, "Markets"));
  await click(button(main, "Select Daily"));
  expect(button(main, "Select Daily").getAttribute("aria-pressed")).toBe(
    "true",
  );
  await click(button(main, "Results"));
  await f11(document.body);
  await f11(document.body);
  await click(button(main, "Close window"));
  const view = { section: "Results", timeframe: "1D" };
  expect(desktop).toHaveBeenLastCalledWith({ action: "navigate", view });
  expect(desktop.mock.calls.map(([c]) => c.action)).toEqual([
    "load",
    "load",
    "navigate",
    "navigate",
    "navigate",
  ]);
  expect(controls.close).toHaveBeenCalledOnce();
  await act(async () => roots.get(main)!.render(null));
  desktop.mockResolvedValueOnce({
    ...defaults,
    view,
    saved: "Expression Designer",
  });
  await act(async () => roots.get(main)!.render(<App primary />));
  expect(main.querySelector("[aria-current]")?.textContent).toBe("Results");
  expect(button(main, "Select Daily").getAttribute("aria-pressed")).toBe(
    "true",
  );
  await click(button(main, "Displays"));
  expect(main.querySelector("dialog")?.textContent).toContain(
    "Saved section · Expression Designer",
  );
  desktop.mockResolvedValueOnce({
    ...defaults,
    view: { section: "Expression Designer", timeframe: null },
    saved: "Expression Designer",
  });
  await click(button(main, "Restore Saved Layout"));
  expect(desktop).toHaveBeenLastCalledWith({ action: "restore" });
  expect(main.querySelector("[aria-current]")?.textContent).toBe(
    "Expression Designer",
  );
  expect(observers.size).toBe(1);
});

test("failed save and confirmed reset in the shared Displays controls", async () => {
  const main = await mount();
  await click(button(main, "Open Designer"));
  await click(button(main, "Settings"));
  const dialog = main.querySelector("dialog")!;
  await click(button(dialog, "Displays"));
  desktop.mockRejectedValueOnce(new Error("Disk unavailable"));
  await click(button(dialog, "Save Layout"));
  expect(dialog.querySelector("[role=alert]")?.textContent).toContain(
    "Disk unavailable",
  );
  expect(dialog.textContent).toContain("Current section · Expression Designer");
  expect(dialog.textContent).toContain("Saved section · Overview");
  await click(button(dialog, "Save Layout"));
  expect(desktop).toHaveBeenLastCalledWith({
    action: "save",
    view: { section: "Expression Designer", timeframe: null },
  });
  await click(button(dialog, "Restore Defaults"));
  await click(button(dialog, "Keep layout"));
  expect(desktop.mock.calls.some(([c]) => c.action === "defaults")).toBe(false);
  await click(button(dialog, "Restore Defaults"));
  await click(button(dialog, "Confirm Restore Defaults"));
  expect(desktop).toHaveBeenLastCalledWith({
    action: "defaults",
    confirmed: true,
  });
  expect(main.querySelector("[aria-current]")?.textContent).toBe("Overview");
});

test("settings preview, failed commit, Apply, Cancel and OK never restart the backend", async () => {
  vi.setSystemTime(new Date("2026-12-21T15:05:09Z"));
  const main = await mount();
  const clock = () => main.querySelector("footer time")!.textContent;
  expect(clock()).toBe("2026-12-21 15:05:09 UTC");
  await click(button(main, "Settings"));
  const dialog = main.querySelector("dialog")!;
  expect(
    Array.from(dialog.querySelectorAll("aside button"), (b) => b.textContent),
  ).toEqual([
    "General",
    "Appearance",
    "Displays",
    "Date & Time",
    "Notifications",
    "Runtime Diagnostics",
    "About",
  ]);
  await click(button(dialog, "About"));
  await click(dialog.querySelector(".notices summary")!);
  expect(dialog.querySelector(".notices")?.textContent).toContain(
    "Copyright (с) 2025 TradingView",
  );
  expect(dialog.querySelector(".notices a")?.getAttribute("href")).toBe(
    "https://www.tradingview.com/",
  );
  expect(dialog.querySelectorAll(".notices pre")).toHaveLength(3);
  await click(button(dialog, "Date & Time"));
  for (const select of dialog.querySelectorAll("select")) {
    await act(async () => {
      select.value = "true";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }
  const toggle = async () => {
    await act(async () => dialog.querySelector("input")!.click());
  };
  await toggle();
  expect(dialog.textContent).toContain("Week of 12/20/2026");
  expect(clock()).not.toContain("local");
  desktop.mockRejectedValueOnce("Save failed");
  await click(button(dialog, "OK"));
  expect(dialog.textContent).toContain("Save failed");
  expect(dialog.querySelector("input")?.checked).toBe(true);
  expect(clock()).not.toContain("local");
  await click(button(dialog, "Apply"));
  expect(clock()).toContain("12/21/2026 03:05:09 PM UTC");
  expect(clock()).toContain("local");
  expect(main.querySelector("footer time")?.getAttribute("datetime")).toBe(
    "2026-12-21T15:05:09.000Z",
  );
  await toggle();
  await click(button(dialog, "Cancel"));
  expect(clock()).toContain("local");
  await click(button(main, "Settings"));
  await click(button(main.querySelector("dialog")!, "Date & Time"));
  await act(async () =>
    main
      .querySelector("dialog input")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true })),
  );
  await click(button(main, "OK"));
  expect(main.querySelector("dialog")).toBeNull();
  expect(clock()).not.toContain("local");
  expect(
    desktop.mock.calls.filter(([c]) => c.action === "preferences"),
  ).toHaveLength(3);
});

test.each(["title bar", "Windows"])(
  "%s close waits for the whole queue, including edits during the drain",
  async (route) => {
    const main = await mount();
    let resolve!: (value: unknown) => void;
    desktop.mockReturnValueOnce(
      new Promise((r) => {
        resolve = r;
      }),
    );
    await click(button(main, "Markets"));
    await click(button(main, "Select Daily"));
    if (route === "title bar") await click(button(main, "Close window"));
    else nativeClose();
    nativeClose();
    expect(controls.destroy).not.toHaveBeenCalled();
    await click(button(main, "Results"));
    let finish!: (value: unknown) => void;
    desktop.mockImplementationOnce(async (change) => ({
      ...defaults,
      ...change,
    }));
    desktop.mockReturnValueOnce(
      new Promise((r) => {
        finish = r;
      }),
    );
    await act(async () =>
      resolve({ ...defaults, view: { section: "Markets", timeframe: null } }),
    );
    expect(main.querySelector("[aria-current]")?.textContent).toBe("Results");
    expect(controls.destroy).not.toHaveBeenCalled();
    expect(desktop).toHaveBeenCalledWith({
      action: "navigate",
      view: { section: "Markets", timeframe: "1D" },
    });
    const view = { section: "Results", timeframe: "1D" };
    expect(desktop).toHaveBeenLastCalledWith({ action: "navigate", view });
    await act(async () => {
      finish({ ...defaults, view });
    });
    nativeClose();
    expect(controls.destroy).toHaveBeenCalledOnce();
    expect(controls.close).toHaveBeenCalledTimes(route === "title bar" ? 1 : 0);
  },
);

test("failed navigation stays visible across preferences and requires another close", async () => {
  const main = await mount();
  desktop.mockRejectedValueOnce("Disk unavailable");
  await click(button(main, "Results"));
  await click(button(main, "Settings"));
  const dialog = main.querySelector("dialog")!;
  await click(button(dialog, "Date & Time"));
  await act(async () => dialog.querySelector("input")!.click());
  await click(button(dialog, "OK"));
  expect(desktop).toHaveBeenLastCalledWith(
    expect.objectContaining({ action: "preferences" }),
  );
  expect(main.querySelector("[role=alert]")?.textContent).toContain(
    "Disk unavailable",
  );
  await act(async () => nativeClose());
  expect(controls.destroy).not.toHaveBeenCalled();
  expect(main.querySelector("[role=alert]")?.textContent).toContain(
    "close again",
  );
  expect(main.querySelector("[aria-current]")?.textContent).toBe("Results");
  await act(async () => nativeClose());
  expect(controls.destroy).toHaveBeenCalledOnce();
});

test("a failed write during close and a failed destroy can both be retried", async () => {
  const main = await mount();
  let reject!: () => void;
  desktop.mockReturnValueOnce(
    new Promise((_, fail) => {
      reject = () => fail("Busy");
    }),
  );
  await click(button(main, "Markets"));
  nativeClose();
  nativeClose();
  await act(async () => reject());
  expect(controls.destroy).not.toHaveBeenCalled();
  expect(main.querySelector("[role=alert]")?.textContent).toContain(
    "close again",
  );
  await click(button(main, "Results"));
  controls.destroy.mockRejectedValueOnce("Busy");
  await act(async () => nativeClose());
  expect(main.querySelector("[role=alert]")?.textContent).toContain(
    "Could not close",
  );
  await click(button(main, "Overview"));
  expect(desktop).toHaveBeenLastCalledWith({
    action: "navigate",
    view: defaults.view,
  });
  await act(async () => nativeClose());
  expect(controls.destroy).toHaveBeenCalledTimes(2);
});

test("a retired StrictMode listener cancels implicit destruction and unregisters even if late", async () => {
  let register!: (unlisten: () => void) => void;
  onCloseRequested.mockReturnValueOnce(
    new Promise((resolve) => {
      register = resolve;
    }),
  );
  const main = await mount();
  const preventDefault = vi.fn();
  onCloseRequested.mock.calls[0][0]({ preventDefault });
  expect(preventDefault).toHaveBeenCalledOnce();
  const unlisten = vi.fn();
  await act(async () => register(unlisten));
  expect(unlisten).toHaveBeenCalledOnce();
  let finish!: (value: unknown) => void;
  desktop.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  await click(button(main, "Markets"));
  nativeClose();
  await act(async () => roots.get(main)!.unmount());
  roots.delete(main);
  main.remove();
  await act(async () => finish(defaults));
  expect(controls.destroy).not.toHaveBeenCalled();
});

test("listener failure blocks edits before any window can lose its pending queue", async () => {
  onCloseRequested.mockRejectedValue("Unavailable");
  const main = await mount();
  expect(main.querySelector("[role=alert]")?.textContent).toContain(
    "close handling",
  );
  expect(main.querySelector("nav")).toBeNull();
  expect(button(main, "Retry")).toBeTruthy();
  expect(observers.size).toBe(0);
});

test("a structural close can cancel, remain open on failed save, then discard", async () => {
  inspect.mockResolvedValue({ ...layout, dirty: true });
  approve
    .mockResolvedValueOnce(false)
    .mockResolvedValueOnce(false)
    .mockRejectedValueOnce("Cannot save")
    .mockResolvedValueOnce(true);
  const main = await mount();
  expect(button(main, "Displays *")).toBeTruthy();
  await act(async () => nativeClose());
  expect(controls.destroy).not.toHaveBeenCalled();
  await click(button(main, "Cancel"));
  expect(main.querySelector("dialog")).toBeNull();
  await click(button(main, "Markets"));
  await act(async () => nativeClose());
  await click(button(main.querySelector("dialog")!, "Save"));
  expect(main.querySelector("dialog")?.textContent).toContain("Cannot save");
  expect(controls.destroy).not.toHaveBeenCalled();
  await click(button(main, "Discard"));
  expect(invoke).toHaveBeenCalledWith("desktop_close", { decision: "discard" });
  expect(controls.destroy).toHaveBeenCalledOnce();
});

test("secondary acknowledges only after the queued selection, then resumes after release", async () => {
  const other = await mount(false);
  let finish!: (v: unknown) => void;
  desktop.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  await click(button(other, "Markets"));
  await click(button(other, "Select Daily"));
  emit("layout-prepare", "current");
  expect(invoke.mock.calls.some(([cmd]) => cmd === "desktop_ready")).toBe(
    false,
  );
  await act(async () => finish(defaults));
  expect(desktop).toHaveBeenLastCalledWith({
    action: "navigate",
    view: { section: "Markets", timeframe: "1D" },
  });
  expect(invoke).toHaveBeenCalledWith("desktop_ready", {
    token: "current",
    saved: true,
  });
  emit("layout-release", "old");
  await click(button(other, "Results"));
  expect(other.querySelector("[aria-current]")?.textContent).toBe("Markets");
  emit("layout-release", "current");
  await click(button(other, "Results"));
  expect(other.querySelector("[aria-current]")?.textContent).toBe("Results");
  await act(async () => nativeClose());
  expect(approve).not.toHaveBeenCalled();
  expect(controls.destroy).toHaveBeenCalledOnce();
});

test("Displays maps physical monitors, disables small work areas and can recover a missing window", async () => {
  const screen = layout.displays[0];
  const left = { x: -2560, y: 3, width: 2560, height: 1440 };
  const small = { x: -2560, y: 1443, width: 480, height: 720 };
  inspect.mockResolvedValue({
    ...layout,
    displays: [
      {
        ...screen,
        name: "left",
        bounds: left,
        work: { ...left, height: 1392 },
        scale: 1,
        primary: false,
      },
      {
        ...screen,
        name: "portrait",
        bounds: small,
        work: { ...small, height: 672 },
        scale: 1,
        primary: false,
        usable: false,
      },
      {
        ...screen,
        bounds: { ...rect, width: 3840, height: 2160 },
        work: { ...rect, width: 3840, height: 2088 },
      },
    ],
    windows: [
      ...layout.windows,
      {
        id: "research-2",
        section: "Markets",
        display: null,
        assignment: "missing",
        missing: true,
      },
    ],
  });
  const main = await mount();
  await click(button(main, "Review placement"));
  const dialog = main.querySelector("dialog")!;
  expect(
    dialog.querySelector(".monitor-map svg")?.getAttribute("viewBox"),
  ).toBe("-2560 0 6400 2163");
  expect(dialog.textContent).toContain("3840 × 2160 · 150%");
  expect(dialog.textContent).toContain("Usable 480 × 672");
  expect(dialog.textContent).toContain("Choose a temporary display");
  expect(button(dialog, "Add window on display 2").disabled).toBe(true);
  await click(button(dialog, "Add window on display 1"));
  expect(invoke).toHaveBeenCalledWith("desktop_layout", {
    operation: { action: "add", display: "left" },
  });
  const select = dialog.querySelector<HTMLSelectElement>(
    'select[aria-label="Move Secondary 1"]',
  )!;
  await act(async () => {
    select.value = "left";
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(invoke).toHaveBeenCalledWith("desktop_layout", {
    operation: { action: "move", display: "left", window: "research-2" },
  });
});

test("the missing-display action takes focus and only inspects the layout", async () => {
  inspect.mockResolvedValue({
    ...layout,
    windows: [{ ...layout.windows[0], missing: true, assignment: "left" }],
  });
  const main = await mount();
  const warning = main.querySelector('.profile-warning[role="status"]')!;
  const action = button(warning, "Review placement");
  expect(action.type).toBe("button");
  expect(action.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
  expect(action.tabIndex).toBe(0);
  action.focus();
  expect(document.activeElement).toBe(action);

  const calls = invoke.mock.calls.length;
  await click(action);
  expect(
    main.querySelector('dialog[aria-label="Displays"][open]'),
  ).toBeTruthy();
  const requests = invoke.mock.calls.slice(calls);
  expect(requests.length).toBeGreaterThan(0);
  for (const call of requests) {
    expect(call).toEqual([
      "desktop_layout",
      { operation: { action: "inspect" } },
    ]);
  }
});

test("Review placement brings forward the assigned Designer on the occupied display", async () => {
  inspect.mockResolvedValue({
    ...layout,
    windows: [
      {
        ...layout.windows[0],
        section: "Markets",
        missing: true,
        assignment: "left",
      },
      {
        ...layout.windows[0],
        id: "research-right",
        section: "Expression Designer",
      },
    ],
  });
  const main = await mount();
  await click(button(main, "Review placement"));
  const dialog = main.querySelector("dialog")!;
  expect(dialog.textContent).toContain("temporarily sharing a display");
  expect(dialog.textContent).toContain("Saved display left unavailable");
  expect(dialog.textContent).not.toContain("Saved display right unavailable");
  await click(button(dialog, "Show Secondary 1 · Expression Designer"));
  expect(invoke).toHaveBeenCalledWith("desktop_layout", {
    operation: { action: "show", window: "research-right" },
  });
  expect(dialog.textContent).not.toContain("Unsaved layout");
});

test("invalid display and window projections cannot drive placement", () => {
  for (const bad of [
    null,
    { ...layout, dirty: 0 },
    { ...layout, displays: [...layout.displays, ...layout.displays] },
    { ...layout, displays: [{ ...layout.displays[0], scale: Infinity }] },
    { ...layout, windows: [{ ...layout.windows[0], display: "gone" }] },
    { ...layout, windows: [{ ...layout.windows[0], id: "secondary" }] },
    { ...layout, windows: [...layout.windows, ...layout.windows] },
  ]) {
    expect(() => parseLayout(bad)).toThrow("Invalid display");
  }
});

test("typed boundary rejects malformed native state", async () => {
  for (const reply of [
    null,
    { ...defaults, saved: "Missing" },
    { ...defaults, read_ids: ["invalid"] },
    { ...defaults, view: { section: "Results", timeframe: "never" } },
    { ...defaults, preferences: { ...defaults.preferences, local_clock: 1 } },
  ])
    expect(() => parseProfile(reply)).toThrow("Invalid desktop profile");
  desktop.mockResolvedValueOnce(null).mockResolvedValueOnce(null);
  const main = await mount();
  expect(main.querySelector("[role=alert]")?.textContent).toContain(
    "Invalid desktop profile",
  );
  expect(main.querySelector("[aria-current]")?.textContent).toBe("Overview");
  expect(button(main, "Backend running")).toBeTruthy();
});

test("mark shown captures exact IDs, never advances delivery and leaves later arrivals unread", async () => {
  const main = await mount();
  const secondary = await mount(false);
  expect(feeds.size).toBe(2);
  const [first] = entries;
  await notify({
    ...current,
    history: {
      ...current.history,
      events: [{ ...first, sequence: "0", generation: null }],
    },
    status: "offline",
  });
  expect(button(secondary, "Notifications")).toBeUndefined();
  await click(button(main, "Notifications"));
  expect(main.querySelector(".inbox")?.textContent).toContain(
    "Confirmed offline",
  );
  const calls = desktop.mock.calls.length;
  let complete!: (value: unknown) => void;
  desktop.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        complete = resolve;
      }),
  );
  await click(button(main, "Mark shown as read"));
  expect(desktop.mock.calls.slice(calls)).toEqual([
    [{ action: "read", ids: [first.event_id] }],
  ]);
  expect(button(main, "Mark shown as read").disabled).toBe(true);
  await notify(current);
  await act(async () => complete({ ...defaults, read_ids: [first.event_id] }));
  const inbox = main.querySelector(".inbox")!;
  expect(inbox.querySelectorAll("li")).toHaveLength(2);
  expect(inbox.querySelector(".seen")?.textContent).toContain(
    "Backend stopped",
  );
  expect(inbox.querySelector(".unread")?.textContent).toContain(
    "Backend started",
  );
  expect(inbox.querySelector(".seen")?.textContent).toContain(
    "#9007199254740993",
  );
  expect(inbox.querySelector(".unread")?.textContent).toContain(
    "#9007199254740994",
  );
  expect(inbox.textContent).not.toContain("Confirmed offline");
  expect(inbox.querySelector("time")?.textContent).toContain("UTC");
  expect(button(main, "Notifications").getAttribute("aria-description")).toBe(
    "1 unread",
  );
  await click(button(main, "Close dialog"));
  await click(button(main, "Notifications"));
  expect(main.querySelectorAll(".inbox .unread")).toHaveLength(1);
  desktop.mockRejectedValueOnce("Cannot save");
  await click(button(main, "Mark shown as read"));
  expect(main.querySelector("dialog [role=alert]")?.textContent).toContain(
    "Cannot save",
  );
  expect(main.querySelectorAll(".inbox .unread")).toHaveLength(1);
  await click(button(main.querySelector("dialog")!, "Runtime Diagnostics"));
  expect(button(main, "Get receipt")).toBeTruthy();
});

test("delivery warnings override current, persist on a broken update and allow diagnostics", async () => {
  const main = await mount();
  await click(button(main, "Settings"));
  const dialog = main.querySelector("dialog")!;
  await click(button(dialog, "Notifications"));
  for (const [patch, message] of [
    [{ storage_failed: true }, "Delivery paused"],
    [{ incomplete: true }, "History incomplete"],
    [{ status: "unavailable" }, "Event feed unavailable"],
    [{ status: "unsupported" }, "does not support event history"],
    [
      {
        history: {
          ...current.history,
          expired_at: "1800000000000",
          replaced_at: "1800000000100",
          missing: [
            { first: "42", last: "57", generation: page.next.generation },
          ],
        },
      },
      "Missing sequences 42–57",
    ],
  ] as const) {
    await notify({ ...current, ...patch });
    expect(dialog.textContent).toContain(message);
    expect(dialog.textContent).not.toContain("Up to date");
    expect(main.querySelector(".bell b")?.textContent).toBe("!");
  }
  expect(dialog.textContent).toContain("Journal replaced");
  expect(dialog.textContent).toContain("Events expired");
  await notify({ status: "current", history: { events: [] } });
  expect(dialog.textContent).toContain("Invalid notification update");
  expect(dialog.querySelectorAll(".inbox li")).toHaveLength(2);
  await notify(current);
  expect(dialog.textContent).toContain("Up to date");
  await click(button(dialog.querySelector(".inbox")!, "Runtime Diagnostics"));
  expect(button(dialog, "Run check")).toBeTruthy();
});

test("only displayed events enter read state, with textual severity, impact, worker and safe unknown kinds", async () => {
  const main = await mount();
  const events = Array.from({ length: 26 }, (_, i) => ({
    ...entries[0],
    component: "worker",
    worker_type: "azure-curve",
    reason_code: "cooldown",
    severity: i === 25 ? 3 : 2,
    kind: i === 25 ? 999 : i === 24 ? 6 : 5,
    sequence: String(i + 1),
    event_id: (i + 1).toString(16).padStart(32, "0"),
  }));
  await notify({ ...current, history: { ...current.history, events } });
  await click(button(main, "Notifications"));
  const inbox = main.querySelector(".inbox")!;
  expect(inbox.querySelectorAll("li")).toHaveLength(25);
  for (const text of [
    "azure-curve",
    "cooldown",
    "Warning",
    "Error",
    "Worker lost",
    "Worker recovered",
    "replacement reported ready",
    "Impact unknown",
  ])
    expect(inbox.textContent).toContain(text);
  const ids = events
    .slice(1)
    .reverse()
    .map((e) => e.event_id);
  desktop.mockResolvedValueOnce({ ...defaults, read_ids: ids });
  await click(button(inbox, "Mark shown as read"));
  expect(desktop).toHaveBeenLastCalledWith({ action: "read", ids });
  await click(button(inbox, "Show earlier events"));
  expect(inbox.querySelectorAll(".unread")).toHaveLength(1);
});

test("observation time and later archive position determine the 25 shown and acknowledged IDs", async () => {
  const main = await mount();
  // The first two observations are tied, one millisecond newer than the
  // last commit. Converting timestamps to Number would erase that difference.
  const latestTime = 9007199254740993n;
  const events = Object.freeze(
    Array.from({ length: 28 }, (_, i) => ({
      ...entries[0],
      sequence: String(i + 1),
      event_id: (i + 1).toString(16).padStart(32, "0"),
      occurred_at_unix_ms: String(
        i < 2 ? latestTime : latestTime - BigInt(28 - i),
      ),
    })),
  );
  await notify({ ...current, history: { ...current.history, events } });
  await click(button(main, "Notifications"));
  const inbox = main.querySelector(".inbox")!;
  const visible = (selector: string) =>
    Array.from(
      inbox.querySelectorAll(selector + " .event-context"),
      (row) => row.textContent.split("#")[1],
    );
  const expected = [2, 1, ...Array.from({ length: 23 }, (_, i) => 28 - i)];
  expect(visible("li")).toEqual(expected.map(String));
  const ids = expected.map((position) => events[position - 1].event_id);
  desktop.mockResolvedValueOnce({ ...defaults, read_ids: ids });
  await click(button(inbox, "Mark shown as read"));
  expect(desktop).toHaveBeenLastCalledWith({ action: "read", ids });
  await click(button(inbox, "Show earlier events"));
  expect(visible("li.unread")).toEqual(["5", "4", "3"]);
});

test("the notification boundary rejects invalid context, unsafe numeric fields, duplicates and reversed positions", () => {
  const [first, second] = entries;
  const parsed = (events: unknown[]) =>
    parseInbox({ ...current, history: { ...current.history, events } });
  for (const patch of [
    { generation: "bad" },
    { sequence: "0" },
    { sequence: 1 },
    { occurred_at_unix_ms: 100 },
    { reason_code: "a/b" },
    { worker_type: "c:\\input" },
    { severity: Infinity },
    { occurred_at_unix_ms: "9223372036854775808" },
    { sequence: "18446744073709551616" },
  ])
    expect(parsed([{ ...first, ...patch }])).toBeNull();
  expect(parsed([first, first])).toBeNull();
  expect(parsed([second, first])).toBeNull();
  expect(
    parsed([
      { ...first, kind: 991, future: true },
      { ...second, sequence: first.sequence, generation: "f".repeat(32) },
    ]),
  ).not.toBeNull();
});
