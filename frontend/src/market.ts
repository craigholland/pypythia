// Native replies are complete reads. Only Rust follows tokens or calls the
// backend. Keep the transport's decimal strings intact for replay and IPC.
import { record, uint64 } from "./health";
import type { Observation } from "./runtime";

export function supportsMarkets(s: Observation) {
  return s.state === "running" && s.features.includes("market_snapshot_v1");
}

function check(condition: unknown): asserts condition {
  if (!condition) throw new Error("Invalid market snapshot");
}

function object(value: unknown) {
  check(record(value));
  return value;
}

function rows(value: unknown): unknown[] {
  if (value === undefined) return [];
  check(Array.isArray(value));
  return value;
}

const utf8 = new TextEncoder();

function id(value: unknown) {
  check(
    typeof value === "string" &&
      value.trim() &&
      !/\p{Surrogate}/u.test(value) &&
      utf8.encode(value).length <= 128,
  );
  return value;
}

function uint(value: unknown) {
  check(
    typeof value === "number" &&
      Number.isInteger(value) &&
      value >= 0 &&
      value <= 0xffffffff,
  );
  return value;
}

function signed(value: unknown) {
  check(typeof value === "string" && /^(0|-?[1-9][0-9]{0,18})$/.test(value));
  const n = BigInt(value);
  check(n >= -(1n << 63n) && n < 1n << 63n);
  return value;
}

function count(value: unknown) {
  check(uint64(value));
  return value;
}

function flag(value: unknown = false) {
  check(typeof value === "boolean");
  return value;
}

function oneOf<const T extends string>(value: unknown, ...choices: T[]): T {
  const match = choices.find((choice) => value === choice);
  check(match);
  return match;
}

function key(value: unknown) {
  const k = object(value);
  const instrument = id(k.instrument);
  check(/^[A-Z]{6}$/.test(instrument));
  return { version: id(k.version), instrument };
}

function range(value: unknown) {
  const r = object(value);
  const startUtcUs = signed(r.startUtcUs);
  const endUtcUs = signed(r.endUtcUs);
  check(BigInt(startUtcUs) < BigInt(endUtcUs));
  return { startUtcUs, endUtcUs };
}

function cursor(value: unknown) {
  const c = object(value);
  return {
    availableUtcUs: signed(c.availableUtcUs),
    sourceSequence: count(c.sourceSequence),
  };
}

type Cursor = ReturnType<typeof cursor>;
function after(a: Cursor, b: Cursor) {
  return a.availableUtcUs === b.availableUtcUs
    ? BigInt(a.sourceSequence) > BigInt(b.sourceSequence)
    : BigInt(a.availableUtcUs) > BigInt(b.availableUtcUs);
}

function token(value: unknown = "") {
  check(typeof value === "string" && value.length <= 344);
  const decoded = atob(value);
  check(decoded.length <= 256 && btoa(decoded) === value);
  return value;
}

function header(value: unknown) {
  const p = object(value);
  const limit = uint(p.limit);
  check(limit >= 1 && limit <= 256);
  return {
    requestId: id(p.requestId),
    limit,
    continuation: token(p.continuation),
  };
}

// Compare projections produced by the same decoder, with fixed field order
// and defaults for omitted proto3 scalars.
function same(a: unknown, b: unknown) {
  check(JSON.stringify(a) === JSON.stringify(b));
}

function pages<T>(
  request: unknown,
  replies: unknown,
  policy: string | undefined,
  read: (value: Record<string, unknown>, limit: number, single: boolean) => T,
) {
  const expected = header(request);
  const all = rows(replies);
  check(!expected.continuation && all.length > 0 && all.length <= 256);
  let snapshotId: string | undefined;
  const seen = new Set<string>();
  return all.map((reply, index) => {
    const r = object(reply);
    const p = object(r.page);
    const request = header(p.request);
    same(request, expected);
    snapshotId ??= id(p.snapshotId);
    policy ??= id(p.policyRevision);
    check(snapshotId === p.snapshotId && policy === p.policyRevision);
    const next = token(p.next);
    check(Boolean(next) === index + 1 < all.length && !seen.has(next));
    seen.add(next);
    expected.continuation = next;
    return {
      page: { request, snapshotId, policyRevision: policy, next },
      ...read(r, expected.limit, all.length === 1),
    };
  });
}

// Rust orders version IDs by UTF-8 bytes. JavaScript's UTF-16 comparison
// disagrees for some valid identifiers outside the basic multilingual plane.
function precedes(a: string, b: string) {
  const left = utf8.encode(a);
  const right = utf8.encode(b);
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    if (left[i] !== right[i]) return left[i] < right[i];
  }
  return left.length < right.length;
}

export function parseCatalog(input: unknown, replies: unknown) {
  let previous:
    | { instrument: string; version: string; end: bigint; rules: string }
    | undefined;
  return pages(object(input).page, replies, undefined, (r, limit, single) => {
    const entries = rows(r.entries);
    check(entries.length <= limit && (single || entries.length > 0));
    return {
      entries: entries.map((value) => {
        const entry = object(value);
        const dataset = key(entry.key);
        const development = range(entry.development);
        const start = BigInt(development.startUtcUs);
        const details = {
          priceScale: uint(entry.priceScale),
          calendarId: id(entry.calendarId),
          availabilityRule: id(entry.availabilityRule),
        };
        const rules = JSON.stringify(details);
        if (previous) {
          check(
            dataset.instrument > previous.instrument ||
              (dataset.instrument === previous.instrument &&
                (precedes(previous.version, dataset.version) ||
                  (dataset.version === previous.version &&
                    start >= previous.end &&
                    rules === previous.rules))),
          );
        }
        previous = { ...dataset, end: BigInt(development.endUtcUs), rules };
        return { key: dataset, development, ...details };
      }),
    };
  });
}

function selection(q: Record<string, unknown>) {
  return {
    key: key(q.key),
    range: range(q.range),
    policyRevision: id(q.policyRevision),
  };
}

// Monthly totals are inspection data only. Replay never accepts a report.
export function parseQuality(input: unknown, replies: unknown) {
  const req = object(input);
  const selected = selection(req);
  let earliest = BigInt(selected.range.startUtcUs);
  return pages(
    req.page,
    replies,
    selected.policyRevision,
    (r, limit, single) => {
      same(key(r.key), selected.key);
      same(range(r.range), selected.range);
      const months = rows(r.months);
      check(months.length <= limit && (single || months.length > 0));
      return {
        key: selected.key,
        range: selected.range,
        months: months.map((value) => {
          const m = object(value);
          const span = range(m.range);
          check(
            BigInt(span.startUtcUs) >= earliest &&
              BigInt(span.endUtcUs) <= BigInt(selected.range.endUtcUs),
          );
          earliest = BigInt(span.endUtcUs);
          return {
            range: span,
            disposition: oneOf(
              m.disposition,
              "IMPORTED",
              "APPROVED_EXCLUSION",
              "MISSING",
            ),
            rows: total(m.rows),
            repeatedTimestamps: total(m.repeatedTimestamps),
            identicalDuplicates: total(m.identicalDuplicates),
            timestampReversals: total(m.timestampReversals),
            unexplainedGaps: total(m.unexplainedGaps),
            outsideSession: total(m.outsideSession),
            volumeAvailable: flag(m.volumeAvailable),
            tiedGroups: total(m.tiedGroups),
            differingPriceGroups: total(m.differingPriceGroups),
            scheduledClosures: total(m.scheduledClosures),
          };
        }),
      };
    },
  );
}

function total(value: unknown = "0") {
  return count(value);
}

function clock(value: unknown) {
  return oneOf(
    value,
    "WEEK_1",
    "DAY_1",
    "HOUR_4",
    "HOUR_1",
    "MINUTE_15",
    "MINUTE_5",
  );
}

function query(value: unknown) {
  const q = object(value);
  const timeframes = rows(q.timeframes).map(clock);
  check(
    timeframes.length >= 1 && new Set(timeframes).size === timeframes.length,
  );
  return {
    ...selection(q),
    timeframes,
    cursor: cursor(q.cursor),
    advanceOneQuote: flag(q.advanceOneQuote),
  };
}

function ohlc(value: unknown) {
  const p = object(value);
  return {
    open: signed(p.open),
    high: signed(p.high),
    low: signed(p.low),
    close: signed(p.close),
  };
}

// Retain ordering across pages even when a clock has no rows on one
// page. A bar precedes a gap with the same start.
type Progress = {
  barEnd?: bigint;
  gapEnd?: bigint;
  lastBar?: bigint;
  lastGap?: bigint;
};

function series(
  value: unknown,
  effective: Cursor,
  limit: number,
  bounds: ReturnType<typeof range>,
  progress: Progress,
) {
  const { lastBar, lastGap } = progress;
  const left = BigInt(bounds.startUtcUs),
    right = BigInt(bounds.endUtcUs);
  const s = object(value);
  const bars = rows(s.bars),
    gaps = rows(s.gaps);
  check(bars.length + gaps.length <= limit);
  const coverage = oneOf(s.coverage, "EMPTY", "OBSERVED", "PARTIAL");
  check(!bars.length || coverage !== "EMPTY");
  return {
    timeframe: clock(s.timeframe),
    coverage,
    bars: bars.map((item) => {
      const b = object(item);
      const available = cursor(b.available);
      const interval = range(b.interval);
      const start = BigInt(interval.startUtcUs),
        end = BigInt(interval.endUtcUs);
      check(
        start < right &&
          end > left &&
          start <= BigInt(available.availableUtcUs),
      );
      check(progress.barEnd === undefined || progress.barEnd <= start);
      check(lastGap === undefined || lastGap < start);
      progress.lastBar = start;
      progress.barEnd = end;
      const status = oneOf(b.status, "FINAL", "DEVELOPING");
      const quoteCount = count(b.quoteCount);
      check(quoteCount !== "0" && !after(available, effective));
      check((status === "FINAL") === end <= BigInt(available.availableUtcUs));
      return {
        interval,
        available,
        status,
        quoteCount,
        bid: ohlc(b.bid),
        ask: ohlc(b.ask),
        spread: ohlc(b.spread),
      };
    }),
    gaps: gaps.map((item) => {
      const g = object(item);
      const knownAt = cursor(g.knownAt);
      const span = range(g.range);
      const start = BigInt(span.startUtcUs),
        end = BigInt(span.endUtcUs);
      check(start >= left && end <= right);
      check(progress.gapEnd === undefined || progress.gapEnd <= start);
      check(lastBar === undefined || lastBar <= start);
      progress.lastGap = start;
      progress.gapEnd = end;
      check(
        !after(knownAt, effective) && end <= BigInt(knownAt.availableUtcUs),
      );
      return {
        range: span,
        knownAt,
        reason: oneOf(
          g.reason,
          "SESSION_CLOSED",
          "NO_OBSERVATIONS",
          "APPROVED_EXCLUSION",
        ),
      };
    }),
  };
}

export function parseBarRead(input: unknown, replies: unknown) {
  const req = object(input);
  const selected = query(req.query);
  let binding: string | undefined;
  const progress: Progress[] = selected.timeframes.map(() => ({}));
  const result = pages(
    req.page,
    replies,
    selected.policyRevision,
    (r, limit, single) => {
      same(query(r.query), selected);
      const effective = cursor(r.cursor);
      if (selected.advanceOneQuote) {
        check(
          after(effective, selected.cursor) &&
            BigInt(effective.availableUtcUs) >=
              BigInt(selected.range.startUtcUs) &&
            BigInt(effective.availableUtcUs) < BigInt(selected.range.endUtcUs),
        );
      } else same(effective, selected.cursor);
      const priceScale = uint(r.priceScale);
      const all = rows(r.series);
      check(all.length === progress.length);
      const clocks = all.map((item, i) =>
        series(item, effective, limit, selected.range, progress[i]),
      );
      check(single || clocks.some((s) => s.bars.length || s.gaps.length));
      same(
        clocks.map((s) => s.timeframe),
        selected.timeframes,
      );
      const signature = JSON.stringify([
        effective,
        priceScale,
        clocks.map((s) => s.coverage),
      ]);
      binding ??= signature;
      check(binding === signature);
      return { query: selected, priceScale, cursor: effective, series: clocks };
    },
  );
  for (const [i, clock] of result[0].series.entries()) {
    const observed = progress[i].barEnd !== undefined;
    const missing = result.some((p) =>
      p.series[i].gaps.some((g) => g.reason !== "SESSION_CLOSED"),
    );
    check(
      clock.coverage ===
        (!observed ? "EMPTY" : missing ? "PARTIAL" : "OBSERVED"),
    );
  }
  return result;
}

export type BarRead = ReturnType<typeof parseBarRead>;
export type Catalog = ReturnType<typeof parseCatalog>;
export type QualityReport = ReturnType<typeof parseQuality>;
