import { expect, test } from "vitest";
import { running } from "./fixtures.test-data";
import {
  parseBarRead,
  parseCatalog,
  parseQuality,
  supportsMarkets,
} from "./market";
import {
  catalog,
  quality,
  reads,
  errors,
} from "../../contracts/fixtures/market-reads.json";

test("the existing workspace does not require Markets", () => {
  const snapshot = { ...running, receivedAt: 0n };
  expect(supportsMarkets(snapshot)).toBe(false);
  expect(
    supportsMarkets({
      ...snapshot,
      features: ["diagnostic", "market_snapshot_v1"],
    }),
  ).toBe(true);
});

test("catalog and inspection remain separate from synchronized bars", () => {
  const [list] = parseCatalog(catalog.request, [catalog.response]);
  const [report] = parseQuality(quality.request, [quality.response]);
  expect(report.key).toEqual(list.entries[0].key);
  expect(report.months[0].identicalDuplicates).toBe("1");
  expect(() =>
    parseQuality(quality.request, [
      { ...quality.response, key: { ...report.key, version: "another" } },
    ]),
  ).toThrow();
  expect(() => parseBarRead(reads.first.request, [quality.response])).toThrow();
  for (const pair of [
    reads.first,
    reads.step,
    reads.duplicate,
    reads.six,
    reads.delayed,
    reads.final,
    reads.empty,
  ]) {
    const [page] = parseBarRead(pair.request, [pair.response]);
    expect(page.series.map((s) => s.timeframe)).toEqual(
      pair.request.query.timeframes,
    );
    expect(page.cursor).toEqual(pair.response.cursor);
    expect(page.query.key).toEqual(pair.request.query.key);
    expect(JSON.parse(JSON.stringify(page)).cursor).toEqual(
      pair.response.cursor,
    );
  }
  expect(
    parseBarRead(reads.step.request, [reads.step.response])[0].cursor
      .sourceSequence,
  ).toBe("9007199254740993");
});

test("accept exactly one complete, ordered snapshot", () => {
  const { request, response: first } = reads.page1;
  const last = reads.page2.response;
  const pages = parseBarRead(request, [first, last]);
  expect(pages[0].series[0].bars[1].spread.close).toBe("0");
  expect(pages[1].series[0].gaps[0].reason).toBe("NO_OBSERVATIONS");
  for (const values of [
    [],
    [first],
    [last],
    [first, first],
    [first, last, last],
    [first, { ...last, priceScale: 0 }],
    [first, { ...last, page: { ...last.page, snapshotId: "other" } }],
    [
      first,
      {
        ...last,
        page: {
          ...last.page,
          request: { ...last.page.request, continuation: "YQ==" },
        },
      },
    ],
    [first, { ...last, query: errors.stalePolicy.request.query }],
    [first, { ...last, cursor: reads.step.response.cursor }],
    [first, { ...last, query: errors.changedCursor.request.query }],
    [
      first,
      {
        ...last,
        query: { ...last.query, key: errors.unknownVersion.request.query.key },
      },
    ],
  ])
    expect(() => parseBarRead(request, values)).toThrow();
  for (const e of Object.values(errors))
    expect(() => parseBarRead(e.request, [reads.first.response])).toThrow();
  const { request: six, response } = reads.six;
  expect(() =>
    parseBarRead(six, [
      { ...response, series: [...response.series].reverse() },
    ]),
  ).toThrow();
});

test("the WebView rejects unsafe numbers, missing values, overflow and future readiness", () => {
  const { request, response } = reads.first;
  const bar = response.series[0].bars[0];
  const read = (patch: unknown) =>
    parseBarRead(request, [
      { ...response, series: [{ ...response.series[0], bars: [patch] }] },
    ]);
  const wide = {
    ...bar,
    quoteCount: "18446744073709551615",
    bid: {
      ...bar.bid,
      low: "-9223372036854775808",
      high: "9223372036854775807",
    },
  };
  expect(read(wide)[0].series[0].bars[0]).toEqual(wide);
  for (const n of [
    1,
    1.5,
    "-0",
    "+1",
    "01",
    "9223372036854775808",
    "-9223372036854775809",
    null,
    undefined,
  ])
    expect(() => read({ ...bar, ask: { ...bar.ask, close: n } })).toThrow();
  for (const n of [0, "0", "18446744073709551616", "-1", "01"])
    expect(() => read({ ...bar, quoteCount: n })).toThrow();
  expect(() =>
    read({ ...bar, available: reads.step.response.cursor }),
  ).toThrow();
  expect(() => read({ ...bar, status: "FINAL" })).toThrow();
  expect(() =>
    parseBarRead(request, [
      {
        ...response,
        cursor: { ...response.cursor, sourceSequence: 9007199254740992 },
      },
    ]),
  ).toThrow();
});
