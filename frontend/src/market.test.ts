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

test("catalog order matches native UTF-8 order, including supplementary characters", () => {
  const { request, response } = catalog;
  const original = response.entries[0];
  const read = (...ids: string[]) =>
    parseCatalog(request, [
      {
        ...response,
        entries: ids.map((version) => ({
          ...original,
          key: { ...original.key, version },
        })),
      },
    ]);
  expect(read("x", "x1", "\uE000", "\u{10000}")[0].entries).toHaveLength(4);
  expect(() => read("\u{10000}", "\uE000")).toThrow();
  expect(() => read("\uD800")).toThrow();
});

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

test("reject out-of-window and pre-availability bars, while retaining calendar boundaries", () => {
  const { request, response } = reads.first;
  const bar = response.series[0].bars[0];
  const decode = (interval: typeof bar.interval) =>
    parseBarRead(request, [
      {
        ...response,
        series: [{ ...response.series[0], bars: [{ ...bar, interval }] }],
      },
    ]);
  const { startUtcUs, endUtcUs } = request.query.range;
  expect(() =>
    decode({ startUtcUs: endUtcUs, endUtcUs: String(BigInt(endUtcUs) + 1n) }),
  ).toThrow();
  expect(() => decode({ startUtcUs: "0", endUtcUs: startUtcUs })).toThrow();
  expect(() =>
    decode({
      startUtcUs: String(BigInt(bar.available.availableUtcUs) + 1n),
      endUtcUs,
    }),
  ).toThrow();
  expect(
    decode({ startUtcUs: String(BigInt(startUtcUs) - 1n), endUtcUs })[0].series,
  ).toHaveLength(1);
  const empty = reads.empty;
  const s = empty.response.series[0];
  const gap = s.gaps[0];
  expect(() =>
    parseBarRead(empty.request, [
      {
        ...empty.response,
        series: [
          {
            ...s,
            gaps: [{ ...gap, range: { ...gap.range, startUtcUs: "0" } }],
          },
        ],
      },
    ]),
  ).toThrow();
});

test("reject duplicate and backward rows within and across pages", () => {
  const { request, response: first } = reads.page1;
  const last = reads.page2.response;
  const [a, b] = first.series[0].bars;
  for (const bars of [
    [a, a],
    [b, a],
  ]) {
    expect(() =>
      parseBarRead(request, [
        { ...first, series: [{ ...first.series[0], bars }] },
        last,
      ]),
    ).toThrow();
  }
  expect(() =>
    parseBarRead(request, [
      first,
      { ...last, series: [{ ...last.series[0], bars: [b] }] },
    ]),
  ).toThrow();
  expect(() =>
    parseBarRead(request, [
      first,
      { ...last, series: [{ ...last.series[0], gaps: [] }] },
    ]),
  ).toThrow();
  const report = quality.response;
  expect(() =>
    parseQuality(quality.request, [
      { ...report, months: [...report.months, ...report.months] },
    ]),
  ).toThrow();
  const withNext = { ...report, page: { ...report.page, next: "AQ==" } };
  const repeated = {
    ...report,
    page: {
      ...report.page,
      request: { ...report.page.request, continuation: "AQ==" },
    },
  };
  expect(() => parseQuality(quality.request, [withNext, repeated])).toThrow();
  const list = catalog.response;
  expect(() =>
    parseCatalog(catalog.request, [
      { ...list, entries: [...list.entries, ...list.entries] },
    ]),
  ).toThrow();
});

test("validate availability and coverage over the whole read", () => {
  const delayed = reads.delayed;
  const series = delayed.response.series[0];
  const bar = series.bars[0];
  const read = (bars: unknown[]) =>
    parseBarRead(delayed.request, [
      {
        ...delayed.response,
        series: [{ ...series, bars }],
      },
    ]);
  expect(() => read([])).toThrow();
  expect(() =>
    read([{ ...bar, available: delayed.response.cursor }]),
  ).toThrow();
  const empty = reads.empty;
  const s = empty.response.series[0];
  const gap = s.gaps[0];
  expect(() =>
    parseBarRead(empty.request, [
      {
        ...empty.response,
        series: [
          {
            ...s,
            gaps: [
              {
                ...gap,
                knownAt: {
                  ...gap.knownAt,
                  availableUtcUs: gap.range.startUtcUs,
                },
              },
            ],
          },
        ],
      },
    ]),
  ).toThrow();
  const { request, response } = reads.page1;
  const next = reads.page2.response;
  const partial = response.series[0];
  const final = next.series[0];
  for (const coverage of ["EMPTY", "OBSERVED"]) {
    expect(() =>
      parseBarRead(request, [
        { ...response, series: [{ ...partial, coverage }] },
        { ...next, series: [{ ...final, coverage }] },
      ]),
    ).toThrow();
  }
  const { request: six, response: all } = reads.six;
  // A clock with no rows on the final page can still have complete coverage.
  const page1 = {
    ...all,
    page: { ...all.page, next: "AQ==" },
    series: all.series.map((s, i) => (i === 0 ? { ...s, bars: [] } : s)),
  };
  const page2 = {
    ...all,
    page: {
      ...all.page,
      request: { ...all.page.request, continuation: "AQ==" },
    },
    series: all.series.map((s, i) => (i === 0 ? s : { ...s, bars: [] })),
  };
  expect(parseBarRead(six, [page1, page2])).toHaveLength(2);
});

test("disjoint catalog ranges keep the same scale, calendar and availability", () => {
  const { request, response } = catalog;
  const entry = response.entries[0];
  const next = {
    ...entry,
    development: {
      startUtcUs: entry.development.endUtcUs,
      endUtcUs: String(BigInt(entry.development.endUtcUs) + 1n),
    },
  };
  const read = (other: unknown) =>
    parseCatalog(request, [{ ...response, entries: [entry, other] }]);
  expect(read(next)).toHaveLength(1);
  for (const patch of [
    { priceScale: 0 },
    { calendarId: "another" },
    { availabilityRule: "another" },
  ])
    expect(() => read({ ...next, ...patch })).toThrow();
});
