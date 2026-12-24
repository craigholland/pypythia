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

function id(value: unknown) {
  check(
    typeof value === "string" &&
      value.trim() &&
      new TextEncoder().encode(value).length <= 128,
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
  read: (value: Record<string, unknown>, limit: number) => T,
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
      ...read(r, expected.limit),
    };
  });
}

export function parseCatalog(input: unknown, replies: unknown) {
  return pages(object(input).page, replies, undefined, (r, limit) => {
    const entries = rows(r.entries);
    check(entries.length <= limit);
    return {
      entries: entries.map((value) => {
        const entry = object(value);
        return {
          key: key(entry.key),
          development: range(entry.development),
          priceScale: uint(entry.priceScale),
          calendarId: id(entry.calendarId),
          availabilityRule: id(entry.availabilityRule),
        };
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
  return pages(req.page, replies, selected.policyRevision, (r, limit) => {
    same(key(r.key), selected.key);
    same(range(r.range), selected.range);
    const months = rows(r.months);
    check(months.length <= limit);
    return {
      key: selected.key,
      range: selected.range,
      months: months.map((value) => {
        const m = object(value);
        const span = range(m.range);
        check(
          BigInt(span.startUtcUs) >= BigInt(selected.range.startUtcUs) &&
            BigInt(span.endUtcUs) <= BigInt(selected.range.endUtcUs),
        );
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
  });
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

function series(value: unknown, effective: Cursor, limit: number) {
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
      const status = oneOf(b.status, "FINAL", "DEVELOPING");
      const quoteCount = count(b.quoteCount);
      check(quoteCount !== "0" && !after(available, effective));
      check(
        status !== "FINAL" ||
          BigInt(interval.endUtcUs) <= BigInt(available.availableUtcUs),
      );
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
      check(
        !after(knownAt, effective) &&
          BigInt(span.endUtcUs) <= BigInt(effective.availableUtcUs),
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
  return pages(req.page, replies, selected.policyRevision, (r, limit) => {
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
    const clocks = rows(r.series).map((item) => series(item, effective, limit));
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
  });
}

export type BarRead = ReturnType<typeof parseBarRead>;
export type Catalog = ReturnType<typeof parseCatalog>;
export type QualityReport = ReturnType<typeof parseQuality>;
