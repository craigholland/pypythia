// @vitest-environment jsdom
import { act, StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { MarketOverview, Markets } from "./Markets";
import { instant, utc, useCatalog } from "./marketReads";
import { running } from "./fixtures.test-data";
import { catalog, reads } from "../../contracts/fixtures/market-reads.json";

const invoke = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
const charts = vi.hoisted(() =>
  vi.fn(() => ({
    remove: vi.fn(),
    subscribeCrosshairMove: vi.fn(),
    timeScale: () => ({ fitContent: vi.fn() }),
    addSeries: () => ({ setData: vi.fn() }),
  })),
);
vi.mock("lightweight-charts", () => ({
  createChart: charts,
  ColorType: { Solid: "solid" },
  CandlestickSeries: {},
}));
const entry = catalog.response.entries[0];
const other = { ...entry, key: { ...entry.key, version: "synthetic-v2" } };
const launch = running.launch;
const select = vi.fn();

function Window({ id = launch, visible = true, subscription = 77 }) {
  const state = useCatalog(
    {
      ...running,
      receivedAt: 0n,
      subscription,
      launch: id,
      features: ["diagnostic", "market_snapshot_v1"],
    },
    visible ? "Markets" : "Overview",
  );
  return (
    <>
      <MarketOverview catalog={state} key={"report" + state.id} />
      <Markets
        catalog={state}
        key={"markets" + state.id}
        timeframe={null}
        select={select}
      />
    </>
  );
}

const view = document.createElement("div");
let root: Root;
function list(page: unknown, entries = [entry, other]) {
  return [
    {
      ...catalog.response,
      entries,
      page: { ...catalog.response.page, request: page },
    },
  ];
}
type Request = typeof reads.six.request;
function reply({ page, query }: Request) {
  const range = {
    ...query.range,
    endUtcUs: String(BigInt(query.range.startUtcUs) + 600000000n),
  };
  return [
    {
      query,
      cursor: query.cursor,
      priceScale: 5,
      page: { ...catalog.response.page, request: page },
      series: reads.six.response.series.map((s) => ({
        ...s,
        coverage: "PARTIAL",
        gaps: [{ reason: "NO_OBSERVATIONS", range, knownAt: query.cursor }],
      })),
    },
  ];
}
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  document.body.append(view);
  root = createRoot(view);
  invoke.mockReset().mockImplementation((command, args) => {
    if (command === "cancel_bars") return Promise.resolve();
    const { kind, request } = args.selection;
    if (kind === "catalog") return list(request.page);
    if (kind === "bars") return reply(request);
    return [
      {
        key: request.key,
        range: request.range,
        page: { ...catalog.response.page, request: request.page },
        months: [{ range: request.range, disposition: "APPROVED_EXCLUSION" }],
      },
    ];
  });
});
afterEach(async () => {
  await act(async () => root.unmount());
  view.remove();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});
async function mount(id = launch, visible = true) {
  await act(async () =>
    root.render(
      <StrictMode>
        <Window id={id} visible={visible} />
      </StrictMode>,
    ),
  );
}
async function click(selector: string) {
  await act(async () =>
    view.querySelector<HTMLButtonElement>(selector)!.click(),
  );
}
async function change(
  node: HTMLInputElement | HTMLSelectElement,
  value: string,
) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(
      Object.getPrototypeOf(node),
      "value",
    )!.set!.call(node, value);
    node.dispatchEvent(
      new Event(node instanceof HTMLInputElement ? "input" : "change", {
        bubbles: true,
      }),
    );
  });
}
async function pick() {
  const [pair, version] = view.querySelectorAll<HTMLSelectElement>(
    ".dataset-picker select",
  );
  await change(pair, entry.key.instrument);
  await change(version, version.options[1].value);
  return version;
}
const load = ".snapshot-form button";
const text = () => view.querySelector(".charts")!.textContent;

test("one logical read, exact server sides, shared UTC cutoff and no chart logos", async () => {
  await mount();
  await pick();
  await click(load);
  expect(invoke).toHaveBeenCalledTimes(2);
  const args = invoke.mock.calls[1][1];
  expect(args.launch).toBe(launch);
  expect(args.selection.request.query).toMatchObject({
    key: entry.key,
    timeframes: reads.six.request.query.timeframes,
    cursor: {
      availableUtcUs: String(
        BigInt(entry.development.startUtcUs) + 86400000000n - 1n,
      ),
      sourceSequence: "18446744073709551615",
    },
  });
  expect(view.querySelectorAll(".candles")).toHaveLength(6);
  expect(text()).toContain("Developing");
  expect(text()).toContain("no observations");
  expect(text()).toContain("UTC");
  expect(charts).toHaveBeenCalledWith(
    expect.anything(),
    expect.objectContaining({
      layout: expect.objectContaining({ attributionLogo: false }),
    }),
  );
  const side = view.querySelectorAll<HTMLSelectElement>(
    ".snapshot-form select",
  )[1];
  expect(side.value).toBe("bid");
  const before = text();
  await change(side, "ask");
  expect(text()).not.toBe(before);
  await change(side, "spread");
  expect(text()).toContain("spread");
  expect(view.textContent).not.toContain("TradingView");
  expect(invoke).toHaveBeenCalledTimes(2);
  expect(select).not.toHaveBeenCalled();
});

test("a switch clears every canvas and a late result cannot overwrite a refusal", async () => {
  await mount();
  const version = await pick();
  await click(load);
  let finish!: (value: unknown) => void;
  const pending = new Promise<unknown>((resolve) => {
    finish = resolve;
  });
  invoke.mockReturnValueOnce(pending);
  await click(load);
  const previous = invoke.mock.calls.at(-1)![1].selection.request;
  expect(text()).toContain("Loading");
  expect(view.querySelector("canvas,.quote,.candles")).toBeNull();
  await change(version, version.options[2].value);
  invoke.mockRejectedValueOnce("refused");
  await click(load);
  await act(async () => finish(reply(previous)));
  expect(text()).toContain("Read refused");
  expect(view.querySelector(".quote,.candles,.holes")).toBeNull();
  expect(invoke.mock.calls.at(-1)![1].selection.request.query.key).toEqual(
    other.key,
  );
  invoke.mockRejectedValueOnce(new Error("untrusted detail"));
  await click(load);
  expect(text()).toContain("Read failed");
  expect(text()).not.toContain("untrusted");
  invoke.mockRejectedValueOnce("unavailable");
  await click(load);
  expect(text()).toContain("unavailable");
});

test("a refreshed catalog cannot silently retarget the old version or carry quotes across launches", async () => {
  await mount();
  await pick();
  await click(load);
  await mount();
  expect(invoke).toHaveBeenCalledTimes(2);
  invoke.mockImplementationOnce((_, args) =>
    list(args.selection.request.page, [other]),
  );
  await click(".dataset-picker button");
  expect(view.querySelector(".quote,.snapshot-form")).toBeNull();
  expect(invoke).toHaveBeenCalledTimes(3);
  await pick();
  await click(load);
  expect(text()).toContain("Developing");
  invoke.mockImplementationOnce((_, args) =>
    list(args.selection.request.page, []),
  );
  await mount("b".repeat(32));
  expect(text()).toContain("No published development datasets");
  expect(view.querySelector(".quote,.snapshot-form")).toBeNull();
});

test("inspection is explicit, bounded and isolated from replay", async () => {
  await mount();
  await pick();
  await click(load);
  const bars = text();
  await click(".datasets article button");
  expect(invoke).toHaveBeenCalledTimes(2);
  await click(".quality button");
  const request = invoke.mock.calls.at(-1)![1].selection.request;
  expect(
    BigInt(request.range.endUtcUs) - BigInt(request.range.startUtcUs),
  ).toBe(86400000000n);
  expect(view.querySelector(".datasets")!.textContent).toContain(
    "Approved exclusion",
  );
  expect(text()).toBe(bars);
  const end = view.querySelectorAll<HTMLInputElement>(".quality input")[1];
  await change(end, utc(entry.development.endUtcUs));
  expect(
    view.querySelector<HTMLButtonElement>(".quality button")!.disabled,
  ).toBe(true);
  expect(view.textContent).not.toContain("Approved exclusion");
  await change(end, "2024-01-07 22:00:00.000001");
  await click(".quality button");
  expect(invoke.mock.calls.at(-1)![1].selection.request.range.endUtcUs).toBe(
    "1704664800000001",
  );
  expect(text()).toBe(bars);
});

test("wrong scale and unsafe coordinates never show rounded quotes", async () => {
  await mount();
  await pick();
  invoke.mockImplementationOnce((_, args) =>
    reply(args.selection.request).map((p) => ({ ...p, priceScale: 4 })),
  );
  await click(load);
  expect(text()).toContain("Read failed");
  invoke.mockImplementationOnce((_, args) => {
    const pages = structuredClone(reply(args.selection.request));
    for (const series of pages[0].series)
      series.bars[0].bid.high = "9007199254740993";
    return pages;
  });
  await click(load);
  expect(text()).toContain("Chart unavailable");
  expect(view.querySelector(".quote,.candles")).toBeNull();
});

test("UTC editing rejects calendar rollover and retains signed microseconds", () => {
  expect(instant("2024-02-30 03:00:00")).toBeUndefined();
  for (const us of ["-1", "0", "1704664800000001", "1704664800123000"])
    expect(instant(utc(us))).toBe(us);
});

const action = (label: string) =>
  act(async () => {
    const button = Array.from(
      view.querySelectorAll<HTMLButtonElement>(".transport button"),
    ).find((b) => b.textContent === label);
    expect(button?.disabled).toBe(false);
    button!.click();
  });
const position = () =>
  Array.from(
    view.querySelectorAll<HTMLInputElement>(".transport input"),
    (i) => i.value,
  );
const where = () => view.querySelector<HTMLElement>(".charts")!.dataset.request;
function stepped(request: Request) {
  const response = reply(request);
  const cursor = request.query.cursor;
  response[0].cursor = {
    ...cursor,
    sourceSequence: String(BigInt(cursor.sourceSequence) + 1n),
  };
  return response;
}

test("one exact seek, tied steps, atomic six-clock updates and exhaustion without rewind", async () => {
  await mount();
  await pick();
  const [time, seq] =
    view.querySelectorAll<HTMLInputElement>(".transport input");
  await change(time, "2024-01-08 10:00:00.000001");
  await change(seq, "18446744073709551616");
  expect(
    view.querySelector<HTMLButtonElement>(".transport button:nth-of-type(4)")!
      .disabled,
  ).toBe(true);
  await change(seq, "9007199254740994");
  await action("Seek");
  expect(position()).toEqual([
    "2024-01-08 10:00:00.000001",
    "9007199254740994",
  ]);
  const canvases = charts.mock.calls.length;
  for (const value of ["9007199254740995", "9007199254740996"]) {
    const before = where();
    invoke.mockImplementationOnce((_, a) => stepped(a.selection.request));
    await action("Step");
    const request = invoke.mock.calls.at(-1)![1].selection.request;
    expect(request.query.advanceOneQuote).toBe(true);
    expect(request.query.cursor.sourceSequence).toBe(
      String(BigInt(value) - 1n),
    );
    expect(position()).toEqual(["2024-01-08 10:00:00.000001", value]);
    expect(where()).toBe(request.page.requestId);
    expect(where()).not.toBe(before);
    expect(view.querySelectorAll(".quote")).toHaveLength(6);
    expect(charts).toHaveBeenCalledTimes(canvases);
  }
  invoke.mockRejectedValueOnce("unavailable");
  await action("Step");
  expect(position()[1]).toBe("9007199254740996");
  expect(text()).toContain("Next quote unavailable");
  expect(view.querySelector(".quote")).toBeNull();
});

test("paused, hidden and superseded steps cancel the exact ticket and ignore late completion", async () => {
  await mount();
  await pick();
  await click(load);
  const input = view.querySelectorAll<HTMLInputElement>(".transport input")[1];
  await change(input, "9007199254740995");
  await action("Seek");
  const start = where();
  for (const reason of ["hide", "pause", "seek"]) {
    const pending = deferred();
    invoke.mockReturnValueOnce(pending.promise);
    await action("Play");
    const { ticket, selection } = invoke.mock.calls.at(-1)![1];
    expect(ticket.view).toBe(77);
    if (reason === "hide") {
      await mount(launch, false);
      await mount();
    } else if (reason === "pause") await action("Pause");
    else {
      await change(input, "9007199254740994");
      await action("Seek");
    }
    expect(invoke).toHaveBeenCalledWith("cancel_bars", { ticket });
    await act(async () => pending.resolve(stepped(selection.request)));
    expect(position()[1]).toBe(
      reason === "seek" ? "9007199254740994" : "9007199254740995",
    );
    expect(where() === start).toBe(reason !== "seek");
    expect(view.querySelector(".transport output")?.textContent).toBe("Paused");
  }
});

test("play waits for a complete response before advancing the returned cursor", async () => {
  await mount();
  await pick();
  await click(load);
  await change(
    view.querySelectorAll<HTMLInputElement>(".transport input")[1],
    "9007199254740994",
  );
  await action("Seek");
  vi.useFakeTimers();
  try {
    const pending = deferred();
    invoke.mockReturnValueOnce(pending.promise);
    await action("Play");
    const calls = invoke.mock.calls.length;
    const request = invoke.mock.calls.at(-1)![1].selection.request;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(invoke.mock.calls.length).toBe(calls);
    invoke.mockImplementationOnce((_, a) => stepped(a.selection.request));
    await act(async () => pending.resolve(stepped(request)));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30);
    });
    expect(
      invoke.mock.calls.at(-1)![1].selection.request.query.cursor
        .sourceSequence,
    ).toBe("9007199254740995");
    await action("Pause");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(invoke.mock.calls.length).toBe(calls + 1);
  } finally {
    vi.useRealTimers();
  }
});
function deferred() {
  let resolve!: (value: unknown) => void;
  const promise = new Promise<unknown>((finish) => {
    resolve = finish;
  });
  return { promise, resolve };
}
test("load the inclusive opening position before the first strictly forward step", async () => {
  await mount();
  await pick();
  const step = view.querySelector<HTMLButtonElement>(
    ".transport button:nth-of-type(3)",
  )!;
  expect(step.disabled).toBe(true);
  expect(view.querySelector(".transport output")?.textContent).toContain(
    "Play",
  );
  invoke.mockImplementationOnce((_, a) => {
    const pages = structuredClone(reply(a.selection.request));
    for (const line of pages[0].series) {
      line.gaps = [];
      line.coverage = "OBSERVED";
      line.bars[0].available = pages[0].cursor;
    }
    return pages;
  });
  await action("From start");
  const first = invoke.mock.calls.at(-1)![1].selection.request.query;
  expect(first.advanceOneQuote).toBe(false);
  expect(first.cursor).toEqual({
    availableUtcUs: entry.development.startUtcUs,
    sourceSequence: "0",
  });
  expect(view.querySelectorAll(".quote")).toHaveLength(6);
  expect(step.disabled).toBe(false);
  await action("Step");
  expect(invoke.mock.calls.at(-1)![1].selection.request.query).toMatchObject({
    cursor: first.cursor,
    advanceOneQuote: true,
  });
});
