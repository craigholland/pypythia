import { useEffect } from "react";
import type { DisplaysState } from "./displays";

export function MonitorMap({ state }: { state: DisplaysState }) {
  const { layout, error, busy, run } = state;
  useEffect(() => {
    void run();
  }, [run]);
  if (!layout)
    return (
      <p role="status">
        {error || "Reading displays…"}{" "}
        <button onClick={() => void run()}>Refresh displays</button>
      </p>
    );
  const { windows, displays } = layout;
  const primary = windows.find((w) => w.id === "main");
  const sharing =
    primary?.missing &&
    windows.some((w) => w.id !== "main" && w.display === primary.display);
  const left = Math.min(...displays.map((d) => d.bounds.x));
  const top = Math.min(...displays.map((d) => d.bounds.y));
  const width =
    Math.max(...displays.map((d) => d.bounds.x + d.bounds.width)) - left;
  const height =
    Math.max(...displays.map((d) => d.bounds.y + d.bounds.height)) - top;
  return (
    <fieldset className="monitor-map" disabled={busy}>
      <div className="map-heading">
        <h3>
          Displays{" "}
          {layout.dirty && <span className="attention">* Unsaved layout</span>}
        </h3>
        <button onClick={() => void run()}>Refresh displays</button>
      </div>
      {error && (
        <p className="attention" role="alert">
          {error}
        </p>
      )}
      <svg
        viewBox={[left, top, width, height].join(" ")}
        role="img"
        aria-label="Connected displays in Windows desktop coordinates"
      >
        {displays.map(({ name, bounds }, i) => {
          const { x, y, width, height } = bounds;
          return (
            <g
              key={name}
              className={
                windows.some((w) => w.display === name) ? "assigned" : ""
              }
            >
              <rect {...bounds} vectorEffect="non-scaling-stroke" />
              <text
                x={x + width / 2}
                y={y + height / 2}
                textAnchor="middle"
                dominantBaseline="central"
                fontSize={Math.min(width, height) * 0.34}
              >
                {i + 1}
              </text>
            </g>
          );
        })}
      </svg>
      {displays.map(({ name, primary, usable, work, bounds, scale }, i) => {
        const active = windows.filter((w) => w.display === name);
        return (
          <div className="monitor-row" key={name}>
            <div>
              <strong>Display {i + 1}</strong>
              {primary && " · Windows primary"} ·{" "}
              {active.length ? "Enabled" : "Inactive"}
              <p className="mono">
                {bounds.width} × {bounds.height} · {Math.round(scale * 100)}% ·
                ({bounds.x}, {bounds.y})
              </p>
              <p>
                Usable {work.width} × {work.height}
                {!usable && " · Too small for a Research window"}
              </p>
            </div>
            <button
              disabled={!usable}
              aria-label={"Add window on display " + (i + 1)}
              onClick={() => void run({ action: "add", display: name })}
            >
              Add window
            </button>
          </div>
        );
      })}
      <h3>Research windows</h3>
      {sharing && (
        <p>
          Windows are temporarily sharing a display. Use Show to bring a
          secondary window forward. Reconnecting restores the saved positions.
        </p>
      )}
      {windows.map((w, i) => {
        const role = w.id === "main" ? "Primary" : "Secondary " + i;
        return (
          <div className="monitor-row" key={w.id}>
            <div>
              <strong>{role}</strong> · {w.section}
              {w.missing && (
                <p className="attention">
                  Saved display {w.assignment} unavailable.{" "}
                  {w.display
                    ? "Placement is temporary."
                    : "Choose a temporary display."}{" "}
                  The assignment is preserved.
                </p>
              )}
            </div>
            {w.id !== "main" && w.display && (
              <button
                aria-label={"Show " + role + " · " + w.section}
                onClick={() => void run({ action: "show", window: w.id })}
              >
                Show
              </button>
            )}
            <select
              aria-label={"Move " + role}
              value={w.display ?? ""}
              onChange={(e) =>
                void run({
                  action: "move",
                  window: w.id,
                  display: e.target.value,
                })
              }
            >
              {!w.display && (
                <option value="" disabled>
                  Choose display
                </option>
              )}
              {displays.map((d, n) => (
                <option key={d.name} value={d.name} disabled={!d.usable}>
                  Display {n + 1}
                </option>
              ))}
            </select>
          </div>
        );
      })}
    </fieldset>
  );
}
