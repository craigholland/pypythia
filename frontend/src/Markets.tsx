import { useState } from "react";
import "./markets.css";
import { MarketChart, type Side } from "./MarketChart";
import {
  inspect,
  instant,
  snapshot,
  useRead,
  utc,
  type CatalogState,
  type Clock,
  type Entry,
} from "./marketReads";
import { timeframes, type View } from "./profile";

function span({ startUtcUs, endUtcUs }: Entry["development"]) {
  return utc(startUtcUs) + " – " + utc(endUtcUs) + " UTC";
}

const day = 86_400_000_000n;
function identity(e: Entry) {
  return JSON.stringify([
    e.key.instrument,
    e.key.version,
    e.development.startUtcUs,
    e.development.endUtcUs,
  ]);
}

function useRange({ development }: Entry, reset: () => void) {
  const first = BigInt(development.startUtcUs);
  const last = BigInt(development.endUtcUs);
  const [from, start] = useState(utc(String(first)));
  const [to, end] = useState(
    utc(String(first + day < last ? first + day : last)),
  );
  const left = instant(from),
    right = instant(to);
  const range =
    left &&
    right &&
    BigInt(left) < BigInt(right) &&
    BigInt(left) >= first &&
    BigInt(right) <= last
      ? { startUtcUs: left, endUtcUs: right }
      : null;
  return {
    range,
    fields: (
      <>
        <label>
          From UTC
          <input
            value={from}
            onChange={(e) => {
              reset();
              start(e.target.value);
            }}
          />
        </label>
        <label>
          Until UTC · exclusive
          <input
            value={to}
            onChange={(e) => {
              reset();
              end(e.target.value);
            }}
          />
        </label>
      </>
    ),
  };
}

function Inspection({
  entry,
  catalog,
}: {
  entry: Entry;
  catalog: CatalogState;
}) {
  const [task, submit] = useState<ReturnType<typeof inspect> | null>(null);
  const { range, fields } = useRange(entry, () => submit(null));
  const valid =
    range && BigInt(range.endUtcUs) - BigInt(range.startUtcUs) <= day;
  const { data, message } = useRead(task);
  const months = data?.flatMap((p) => p.months);
  return (
    <>
      <form
        className="quality"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) submit(() => inspect(catalog, entry, range));
        }}
      >
        {fields}
        <button disabled={!valid || message === "Loading…"}>Read report</button>
      </form>
      <div role="status">
        {valid
          ? "Selected coverage only · may include observations after the chart cursor."
          : "Choose up to 24 hours within development."}
        {message && <p>{message}</p>}
        {months?.length === 0 && <p>No coverage reported.</p>}
        {months?.map((m) => (
          <div key={m.range.startUtcUs}>
            <strong
              className={m.disposition === "IMPORTED" ? "good" : "attention"}
            >
              {
                {
                  IMPORTED: "Imported",
                  APPROVED_EXCLUSION: "Approved exclusion",
                  MISSING: "Missing",
                }[m.disposition]
              }
            </strong>{" "}
            · {span(m.range)}
            <div>
              {m.rows} rows · {m.identicalDuplicates} exact duplicates ·{" "}
              {m.repeatedTimestamps} repeated timestamps ·{" "}
              {m.timestampReversals} reversals · {m.unexplainedGaps} unexplained
              gaps · {m.scheduledClosures} scheduled closures ·{" "}
              {m.outsideSession} outside session
            </div>
          </div>
        ))}
      </div>
    </>
  );
}

export function MarketOverview({ catalog }: { catalog: CatalogState }) {
  const [selected, set] = useState("");
  if (!catalog.launch) return <p>{catalog.message}</p>;
  return (
    <div className="datasets">
      <button onClick={catalog.refresh}>Refresh catalog</button>
      {catalog.message && <p role="status">{catalog.message}</p>}
      {catalog.entries.map((entry) => {
        const id = identity(entry);
        const active = selected === id;
        return (
          <article key={id}>
            <b>{entry.key.instrument}</b> · {entry.key.version}
            <div>Development · {span(entry.development)}</div>
            <button
              aria-expanded={active}
              onClick={() => set(active ? "" : id)}
            >
              {active ? "Close report" : "Inspect quality"}
            </button>
            {active && <Inspection catalog={catalog} entry={entry} />}
          </article>
        );
      })}
    </div>
  );
}

type Selection = {
  timeframe: View["timeframe"];
  select: (code: View["timeframe"]) => void;
};
type Props = Selection & { catalog: CatalogState };
const all = timeframes.map(([code]) => code);

export function Markets({ catalog, ...selection }: Props) {
  const [instrument, pair] = useState("");
  const [selected, version] = useState("");
  const entry = catalog.entries.find((e) => identity(e) === selected);
  const pairs = new Set(catalog.entries.map((e) => e.key.instrument));
  return (
    <div className="board snapshots">
      <div className="dataset-picker tools">
        <label>
          Instrument
          <select
            value={instrument}
            onChange={(e) => {
              pair(e.target.value);
              version("");
            }}
          >
            <option value="">Select pair</option>
            {Array.from(pairs, (p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </label>
        <label>
          Version and range
          <select
            value={selected}
            disabled={!instrument}
            onChange={(e) => version(e.target.value)}
          >
            <option value="">Select version</option>
            {catalog.entries.map(
              (e) =>
                e.key.instrument === instrument && (
                  <option key={identity(e)} value={identity(e)}>
                    {e.key.version} · {span(e.development)}
                  </option>
                ),
            )}
          </select>
        </label>
        <button onClick={catalog.refresh}>Refresh catalog</button>
      </div>
      {entry ? (
        <Snapshot
          key={selected}
          entry={entry}
          catalog={catalog}
          {...selection}
        />
      ) : (
        <div className="charts">
          <p role="status">
            {catalog.message ||
              "Select an instrument and version to load development bars."}
          </p>
        </div>
      )}
    </div>
  );
}

function Snapshot({
  catalog,
  entry,
  timeframe,
  select,
}: Props & { entry: Entry }) {
  const [frame, choose] = useState<Clock | "all">("all");
  const [side, show] = useState<Side>("bid");
  const [task, submit] = useState<ReturnType<typeof snapshot> | null>(null);
  const { data, message } = useRead(task);
  const { range, fields } = useRange(entry, () => submit(null));
  const frames = frame === "all" ? all : [frame];
  return (
    <>
      <form
        className="snapshot-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (range) submit(() => snapshot(catalog, entry, range, frames));
        }}
      >
        {fields}
        <label>
          Intervals
          <select
            value={frame}
            onChange={(e) => {
              submit(null);
              choose(e.target.value as Clock | "all");
            }}
          >
            <option value="all">All six</option>
            {all.map((code) => (
              <option key={code}>{code}</option>
            ))}
          </select>
        </label>
        <label>
          Series
          <select value={side} onChange={(e) => show(e.target.value as Side)}>
            <option value="bid">Bid</option>
            <option value="ask">Ask</option>
            <option value="spread">Spread</option>
          </select>
        </label>
        <button className="primary" disabled={!range || message === "Loading…"}>
          Load snapshot
        </button>
        <div className="snapshot-id">
          {entry.key.instrument} · {entry.key.version} ·{" "}
          {span(entry.development)}
        </div>
      </form>
      <div className={"charts" + (frame === "all" ? "" : " single")}>
        {!data ? (
          <p role="status">
            {message ||
              (range
                ? "Load a snapshot through the last microsecond of this range."
                : "Enter a development range in YYYY-MM-DD HH:mm:ss UTC with up to six fractional digits.")}
          </p>
        ) : (
          frames.map((code, i) => (
            <section
              key={code}
              className="chart"
              aria-label={code + " " + side}
            >
              <h2>
                <button
                  className="mono"
                  aria-pressed={timeframe === code}
                  onClick={() => select(timeframe === code ? null : code)}
                >
                  {code}
                </button>
                <span>
                  {entry.key.instrument} · {side}
                </span>
              </h2>
              <MarketChart
                key={data[0].page.request.requestId + side}
                pages={data}
                index={i}
                side={side}
              />
            </section>
          ))
        )}
      </div>
    </>
  );
}
