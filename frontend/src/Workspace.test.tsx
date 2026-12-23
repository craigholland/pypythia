// @vitest-environment jsdom
import { act, StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { running } from "./fixtures.test-data";
import { App } from "./main";

const invoke = vi.hoisted(() => vi.fn());
const controls = vi.hoisted(() => ({
  minimize: vi.fn(),
  toggleMaximize: vi.fn(),
  close: vi.fn(),
}));
vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => controls }));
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
const roots = new Map<HTMLElement, Root>();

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
  invoke.mockReset().mockImplementation(async (cmd, args) => {
    if (cmd === "subscribe") {
      observers.set(args.updates.id, args.updates.onmessage);
      args.updates.onmessage(running);
    }
    if (cmd === "unsubscribe") observers.delete(args.id);
  });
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
  expect(
    invoke.mock.calls
      .map(([cmd]) => cmd)
      .every((cmd) => ["subscribe", "unsubscribe", "mounted"].includes(cmd)),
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
      expect(view.textContent).toContain("Memory usageUnavailable");
    } else if (name === "Markets") {
      expect(
        Array.from(view.querySelectorAll(".chart .mono"), (a) => a.textContent),
      ).toEqual(["1W", "1D", "4H", "1H", "15m", "5m"]);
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

test("primary controls expose diagnostics, placeholders and native actions", async () => {
  const main = await mount();
  for (const name of ["Displays", "Notifications"]) {
    await click(button(main, name));
    expect(main.querySelector("dialog[open]")?.textContent).toContain(
      "Under Development",
    );
    await click(button(main, "Close dialog"));
  }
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
