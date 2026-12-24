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

function Window({ id = launch }) {
  const state = useCatalog(
    {
      ...running,
      receivedAt: 0n,
      launch: id,
      features: ["diagnostic", "market_snapshot_v1"],
    },
    "Markets",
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
  invoke
    .mockReset()
    .mockImplementation((_, { selection: { kind, request } }) => {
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
async function mount(id = launch) {
  await act(async () =>
    root.render(
      <StrictMode>
        <Window id={id} />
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
