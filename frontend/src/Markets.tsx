import { useState } from "react";
import "./markets.css";
import { MarketChart, type Side } from "./MarketChart";
import {
  inspect,
  instant,
  useRead,
  utc,
  type CatalogState,
  type Clock,
  type Entry,
} from "./marketReads";
import { timeframes, type View } from "./profile";
import { lastSequence, useReplay } from "./replay";
import { uint64 } from "./health";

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
  const [loads, loaded] = useState(0);
  const playback = useReplay(catalog, entry);
  const { pages: data, message, loading } = playback.frame;
  const { range, fields } = useRange(entry, playback.reset);
  const frames = frame === "all" ? all : [frame];
  return (
    <>
      <form
        className="snapshot-form"
        onSubmit={(e) => {
          e.preventDefault();
          loaded((n) => n + 1);
          if (range)
            playback.start(range, frames, {
              availableUtcUs: String(BigInt(range.endUtcUs) - 1n),
              sourceSequence: lastSequence,
            });
        }}
      >
        {fields}
        <label>
          Intervals
          <select
            value={frame}
            onChange={(e) => {
              const next = e.target.value as Clock | "all";
              const position = playback.frame.position;
              if (position && range)
                playback.start(range, next === "all" ? all : [next], position);
              else playback.reset();
              choose(next);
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
        <button className="primary" disabled={!range || loading}>
          Load snapshot
        </button>
        <div className="snapshot-id">
          {entry.key.instrument} · {entry.key.version} ·{" "}
          {span(entry.development)}
        </div>
      </form>
      {range && (
        <ReplayControls
          key={range.startUtcUs + "/" + range.endUtcUs + frame + loads}
          range={range}
          frames={frames}
          playback={playback}
        />
      )}
      <div
        className={"charts" + (frame === "all" ? "" : " single")}
        data-request={data?.[0].page.request.requestId}
      >
        {!data ? (
          <p role="status">
            {loading
              ? "Loading…"
              : message ||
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
              <MarketChart key={side} pages={data} index={i} side={side} />
            </section>
          ))
        )}
      </div>
    </>
  );
}

function ReplayControls({
  range,
  frames,
  playback,
}: {
  range: Entry["development"];
  frames: Clock[];
  playback: ReturnType<typeof useReplay>;
}) {
  const { start, pause, frame } = playback;
  const cursor = frame.position;
  const initial = { availableUtcUs: range.startUtcUs, sourceSequence: "0" };
  const [draft, edit] = useState<{ time: string; sequence: string }>();
  const fields = draft ?? {
    time: utc((cursor ?? initial).availableUtcUs),
    sequence: (cursor ?? initial).sourceSequence,
  };
  const at = instant(fields.time);
  const valid =
    at &&
    BigInt(at) >= BigInt(range.startUtcUs) &&
    BigInt(at) < BigInt(range.endUtcUs) &&
    uint64(fields.sequence);
  const seek = () => {
    if (valid) {
      edit(undefined);
      start(range, frames, {
        availableUtcUs: at,
        sourceSequence: fields.sequence,
      });
    }
  };
  function status() {
    if (!valid)
      return "Enter a UTC instant inside the range and an unsigned sequence.";
    if (draft)
      return cursor
        ? "Seek to apply · paused at " +
            utc(cursor.availableUtcUs) +
            " UTC #" +
            cursor.sourceSequence
        : "Seek to apply";
    if (frame.playing) return "Playing · up to 10 quotes/s";
    if (frame.loading) return "Reading…";
    return cursor ? "Paused" : "Choose From start, Play or Seek";
  }
  return (
    <div className="transport" aria-label="Replay controls" role="group">
      <button
        onClick={() => {
          edit(undefined);
          start(range, frames, initial);
        }}
      >
        From start
      </button>
      <button
        className="primary"
        disabled={!!draft}
        onClick={() =>
          frame.playing
            ? pause()
            : start(range, frames, cursor ?? initial, !!cursor, true)
        }
      >
        {frame.playing ? "Pause" : "Play"}
      </button>
      <button
        disabled={!cursor || frame.playing || !!draft || frame.loading}
        onClick={() => cursor && start(range, frames, cursor, true)}
      >
        Step
      </button>
      <label>
        Cursor UTC
        <input
          value={fields.time}
          onChange={(e) => {
            pause();
            edit({ ...fields, time: e.target.value });
          }}
        />
      </label>
      <label>
        Source sequence
        <input
          value={fields.sequence}
          onChange={(e) => {
            pause();
            edit({ ...fields, sequence: e.target.value });
          }}
        />
      </label>
      <button disabled={!valid} onClick={seek}>
        Seek
      </button>
      {draft && <button onClick={() => edit(undefined)}>Cancel edit</button>}
      <output>{status()}</output>
    </div>
  );
}
