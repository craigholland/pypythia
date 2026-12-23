import { Icon, type SymbolName } from "./Icon";
import { timeframes, type Section, type View } from "./profile";
import type { Observation } from "./runtime";

const purposes = {
  Fundamentals:
    "Explore economic releases and the market conditions around them.",
  Indicators: "Compare traditional, custom and discovered indicators.",
  Experiments: "Set up research runs and follow their progress.",
  Results: "Review completed experiments and compare their outcomes.",
};

export function Pending() {
  return <span className="pending">Under Development</span>;
}

function Region({
  name,
  icon,
  area,
}: {
  name: string;
  icon: SymbolName;
  area: string;
}) {
  return (
    <section className={"region " + area} aria-label={name}>
      <h2>
        <Icon name={icon} />
        {name}
      </h2>
      <Pending />
    </section>
  );
}

type ChartSelection = {
  timeframe: View["timeframe"];
  select: (code: View["timeframe"]) => void;
};

function Markets({ timeframe, select }: ChartSelection) {
  return (
    <div className="board markets">
      <Region name="Instrument and layout" icon="Markets" area="tools" />
      <Region name="Tools" icon="Tools" area="rail" />
      <div className="charts">
        {timeframes.map(([code, description]) => (
          <section key={code} className="chart" aria-label={description}>
            <h2>
              <button
                className="mono"
                aria-label={"Select " + description}
                aria-pressed={timeframe === code}
                onClick={() => select(timeframe === code ? null : code)}
              >
                {code}
              </button>
              {description}
            </h2>
            <Pending />
          </section>
        ))}
      </div>
      <div className="context">
        <Region name="Fundamentals" icon="Fundamentals" area="fundamentals" />
        <Region name="Entry check" icon="Expression Designer" area="entry" />
      </div>
      <Region name="Replay" icon="Replay" area="replay" />
    </div>
  );
}

function Designer() {
  return (
    <div className="board designer">
      <Region
        name="Document and actions"
        icon="Expression Designer"
        area="tools"
      />
      <Region name="Node library" icon="Overview" area="library" />
      <Region
        name="Expression canvas"
        icon="Expression Designer"
        area="canvas"
      />
      <Region name="Inspector" icon="Inspector" area="inspector" />
      <Region name="Signal preview" icon="Pulse" area="preview" />
      <Region name="Timeline" icon="Clock" area="timeline" />
    </div>
  );
}

function Overview({
  snapshot: s,
  navigate,
  diagnostics,
}: {
  snapshot: Observation;
  navigate: (section: Section) => void;
  diagnostics: () => void;
}) {
  const online = s.state === "running";
  return (
    <div className="overview">
      <div className="mast">
        <h1>Research Overview</h1>
        <button className="primary" onClick={() => navigate("Markets")}>
          <Icon name="Markets" />
          Open Markets
        </button>
        <button onClick={() => navigate("Expression Designer")}>
          <Icon name="Expression Designer" />
          Open Designer
        </button>
      </div>
      <div className="deck">
        <section className="panel system">
          <h2>
            <Icon name="Pulse" />
            System Status
            <button onClick={diagnostics}>
              Runtime Diagnostics <Icon name="Arrow" />
            </button>
          </h2>
          <dl>
            <div>
              <dt>Backend</dt>
              <dd className={online ? "good" : "attention"}>{s.state}</dd>
            </div>
            <div>
              <dt>PostgreSQL</dt>
              <dd>
                {online
                  ? s.database_ready
                    ? "Ready"
                    : "Offline"
                  : "Unavailable"}
              </dd>
            </div>
            <div>
              <dt>Provider</dt>
              <dd>{online ? s.provider_status : "Unavailable"}</dd>
            </div>
          </dl>
          {!online && s.reason && <p className="attention">{s.reason}</p>}
        </section>
        <section className="panel system">
          <h2>
            <Icon name="Processor" />
            Computational Resources
          </h2>
          <dl>
            <div>
              <dt>CPU workers</dt>
              <dd className="mono">
                {online ? s.cpu_pids.length : "Unavailable"}
              </dd>
            </div>
            <div>
              <dt>GPU worker</dt>
              <dd>
                {online
                  ? s.gpu_pid
                    ? "Active"
                    : s.gpu_enabled
                      ? "Recovering"
                      : s.gpu_configured
                        ? "Idle"
                        : "Unconfigured"
                  : "Unavailable"}
              </dd>
            </div>
            <div>
              <dt>Memory usage</dt>
              <dd>Unavailable</dd>
            </div>
          </dl>
        </section>
        <section className="panel">
          <h2>
            <Icon name="Experiments" />
            Research Activity
          </h2>
          <p>No active experiments</p>
        </section>
        <section className="panel">
          <h2>
            <Icon name="Replay" />
            Recent Work
          </h2>
          <p>No recent research</p>
        </section>
        <section className="panel">
          <h2>
            <Icon name="Database" />
            Market Data
          </h2>
          <p>Historical import is planned for 0.4.0.</p>
        </section>
        <section className="panel">
          <h2>
            <Icon name="Indicators" />
            Recent Discoveries
          </h2>
          <p>
            {online && !s.provider_enabled
              ? "Requires the optional provider."
              : "No discoveries yet"}
          </p>
        </section>
      </div>
    </div>
  );
}

export function Research({
  section,
  timeframe,
  select,
  ...props
}: { section: Section } & ChartSelection & Parameters<typeof Overview>[0]) {
  switch (section) {
    case "Overview":
      return <Overview {...props} />;
    case "Markets":
      return <Markets timeframe={timeframe} select={select} />;
    case "Expression Designer":
      return <Designer />;
    default:
      return (
        <div className="empty">
          <span className="emblem">
            <Icon name={section} />
          </span>
          <h1>{section}</h1>
          <p>{purposes[section]}</p>
          <Pending />
        </div>
      );
  }
}
