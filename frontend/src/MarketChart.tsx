import { useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  createChart,
  type CandlestickData,
  type UTCTimestamp,
  type WhitespaceData,
} from "lightweight-charts";
import type { BarRead } from "./market";
import { utc } from "./marketReads";

type Series = BarRead[number]["series"][number];
type Bar = Series["bars"][number];
export type Side = "bid" | "ask" | "spread";

function decimal(value: string, scale: number) {
  if (!scale) return value;
  const digits = value.replace("-", "").padStart(scale + 1, "0");
  return (
    (value.startsWith("-") ? "-" : "") +
    digits.slice(0, -scale) +
    "." +
    digits.slice(-scale)
  );
}

// Only the display coordinates use numbers. Refuse lossy conversions and
// keep exact server integers for the values under the pointer.
function points(bars: Bar[], gaps: Series["gaps"], side: Side) {
  const data = new Map<
    number,
    CandlestickData<UTCTimestamp> | WhitespaceData<UTCTimestamp>
  >();
  const byTime = new Map<number, Bar>();
  for (const gap of gaps) {
    const us = BigInt(gap.range.startUtcUs);
    const time = Number(
      (us - (us < 0n ? 999999n : 0n)) / 1000000n,
    ) as UTCTimestamp;
    data.set(time, { time });
  }
  for (const bar of bars) {
    const us = BigInt(bar.interval.startUtcUs);
    if (us % 1000000n !== 0n) return;
    const time = Number(us / 1000000n) as UTCTimestamp;
    const { open, high, low, close } = bar[side];
    if (
      ![time, ...[open, high, low, close].map(Number)].every(
        Number.isSafeInteger,
      ) ||
      byTime.has(time)
    )
      return;
    byTime.set(time, bar);
    const color = bar.status === "DEVELOPING" ? "#f2bc6b" : undefined;
    data.set(time, {
      time,
      open: Number(open),
      high: Number(high),
      low: Number(low),
      close: Number(close),
      ...(color ? { color, borderColor: color, wickColor: color } : {}),
    });
  }
  return {
    data: Array.from(data.values()).sort((a, b) => a.time - b.time),
    byTime,
  };
}

export function MarketChart({
  pages,
  index,
  side,
}: {
  pages: BarRead;
  index: number;
  side: Side;
}) {
  const target = useRef<HTMLDivElement>(null);
  const view = useRef<ReturnType<typeof createChart> | null>(null);
  const draw = useRef<
    ((data: NonNullable<ReturnType<typeof points>>["data"]) => void) | null
  >(null);
  const [zoomed, zoom] = useState(false);
  const scale = pages[0].priceScale;
  const [hover, setHover] = useState<number>();
  const [failed, fail] = useState(false);
  const { bars, gaps, plot } = useMemo(() => {
    const bars = pages.flatMap((p) => p.series[index].bars);
    const gaps = pages.flatMap((p) => p.series[index].gaps);
    return { bars, gaps, plot: points(bars, gaps, side) };
  }, [pages, index, side]);
  const ready = !!plot?.byTime.size && !failed;
  useLayoutEffect(() => {
    if (!target.current || !ready) return;
    let chart: ReturnType<typeof createChart> | undefined;
    try {
      chart = createChart(target.current, {
        autoSize: true,
        layout: {
          attributionLogo: false,
          background: { type: ColorType.Solid, color: "#0a111c" },
          textColor: "#a1b3ca",
          fontSize: 11,
        },
        grid: {
          vertLines: { color: "#162232" },
          horzLines: { color: "#162232" },
        },
        timeScale: {
          timeVisible: true,
          secondsVisible: false,
          borderColor: "#26364a",
        },
        rightPriceScale: { borderColor: "#26364a" },
      });
      const series = chart.addSeries(CandlestickSeries, {
        priceFormat: {
          type: "custom",
          formatter: (value: number) =>
            decimal(Math.round(value).toString(), scale),
          minMove: 1,
        },
        upColor: "#40e4ca",
        downColor: "#fb7788",
        wickUpColor: "#40e4ca",
        wickDownColor: "#fb7788",
        borderVisible: false,
        priceLineVisible: false,
      });
      let first = true;
      draw.current = (data) => {
        series.setData(data);
        if (first) chart?.timeScale().fitContent();
        first = false;
      };
      view.current = chart;
      chart.subscribeCrosshairMove(({ time }) =>
        setHover(typeof time === "number" ? time : undefined),
      );
    } catch {
      fail(true);
    }
    return () => {
      view.current = null;
      draw.current = null;
      chart?.remove();
    };
  }, [ready, scale]);
  // All panels consume one fully validated frame before React yields to paint.
  useLayoutEffect(() => {
    if (!plot || !ready) {
      zoom(false);
      setHover(undefined);
      return;
    }
    try {
      draw.current?.(plot.data);
    } catch {
      fail(true);
    }
  }, [plot, ready]);
  const bar =
    (hover !== undefined ? plot?.byTime.get(hover) : undefined) ?? bars.at(-1);
  if (!plot || failed)
    return <p role="alert">Chart unavailable for this snapshot.</p>;
  return (
    <>
      {bar ? (
        <>
          <div className="quote">
            {bars.length > 2 && (
              <button
                type="button"
                className="zoom"
                onClick={() => {
                  const axis = view.current?.timeScale();
                  if (!axis) return;
                  if (zoomed) axis.fitContent();
                  else
                    axis.setVisibleLogicalRange({
                      from: Math.floor(plot.data.length / 2),
                      to: plot.data.length - 1,
                    });
                  zoom(!zoomed);
                }}
              >
                {zoomed ? "Fit all" : "Zoom in"}
              </button>
            )}
            <span
              className={bar.status === "DEVELOPING" ? "attention" : "good"}
            >
              {bar.status === "FINAL" ? "Final" : "Developing"}
            </span>{" "}
            {utc(bar.interval.startUtcUs)} – {utc(bar.interval.endUtcUs)} UTC
            <div>
              O {decimal(bar[side].open, scale)} · H{" "}
              {decimal(bar[side].high, scale)} · L{" "}
              {decimal(bar[side].low, scale)} · C{" "}
              {decimal(bar[side].close, scale)}
            </div>
          </div>
          <div className="candles" ref={target} />
        </>
      ) : (
        <p>No observations at this cursor.</p>
      )}
      {gaps.length > 0 && (
        <details className="holes">
          <summary>{gaps.length} gaps or closures · UTC</summary>
          {gaps.map((g) => (
            <p key={g.range.startUtcUs}>
              {g.reason.replaceAll("_", " ").toLowerCase()} ·{" "}
              {utc(g.range.startUtcUs)} – {utc(g.range.endUtcUs)}
            </p>
          ))}
        </details>
      )}
    </>
  );
}
