import { useEffect, useState, type ReactNode } from "react";
import { version } from "../package.json";
import notice from "../third-party/lightweight-charts-NOTICE.txt?raw";
import charts from "../third-party/lightweight-charts-LICENSE.txt?raw";
import canvas from "../third-party/fancy-canvas-LICENSE.txt?raw";
import tslib from "../third-party/tslib-LICENSE.txt?raw";
import { Icon } from "./Icon";
import { MonitorMap } from "./MonitorMap";
import { InboxPanel, type NotificationProps } from "./InboxPanel";
import type { DisplaysState } from "./displays";
import type { Edit, Preferences, Profile } from "./profile";

const pages = [
  "General",
  "Appearance",
  "Displays",
  "Date & Time",
  "Notifications",
  "Runtime Diagnostics",
  "About",
] as const;
type Page = (typeof pages)[number];

function pad(value: number) {
  return String(value).padStart(2, "0");
}
function date(d: Date, p: Preferences) {
  const year = d.getUTCFullYear(),
    month = pad(d.getUTCMonth() + 1),
    day = pad(d.getUTCDate());
  return p.month_first
    ? [month, day, year].join("/")
    : [year, month, day].join("-");
}
function time(d: Date, p: Preferences, local = false) {
  const hour = local ? d.getHours() : d.getUTCHours();
  const minute = local ? d.getMinutes() : d.getUTCMinutes();
  return (
    [p.twelve_hour ? hour % 12 || 12 : hour, minute, d.getUTCSeconds()]
      .map(pad)
      .join(":") + (p.twelve_hour ? (hour < 12 ? " AM" : " PM") : "")
  );
}

export function Clock({ preferences: p }: { preferences: Preferences }) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <time className="mono" dateTime={now.toISOString()}>
      {date(now, p)} {time(now, p)} UTC
      {p.local_clock && (
        <span className="local-time"> · {time(now, p, true)} local</span>
      )}
    </time>
  );
}

function DateSettings({
  draft,
  update,
}: {
  draft: Preferences;
  update: (p: Preferences) => void;
}) {
  const start = new Date();
  start.setUTCDate(
    start.getUTCDate() -
      ((start.getUTCDay() + (draft.sunday_first ? 0 : 6)) % 7),
  );
  const formats = [
    ["twelve_hour", "UTC clock", "24-hour", "12-hour"],
    ["month_first", "Date format", "YYYY-MM-DD", "MM/DD/YYYY"],
    ["sunday_first", "First day of week", "Monday", "Sunday"],
  ] as const;
  return (
    <>
      <div className="clock-preview">
        <Clock preferences={draft} />
        <p>Week of {date(start, draft)}</p>
      </div>
      {formats.map(([name, title, first, second]) => (
        <label key={name}>
          {title}
          <select
            value={String(draft[name])}
            onChange={(event) =>
              update({ ...draft, [name]: event.target.value === "true" })
            }
          >
            <option value="false">{first}</option>
            <option value="true">{second}</option>
          </select>
        </label>
      ))}
      <label>
        <input
          type="checkbox"
          checked={draft.local_clock}
          onChange={(event) =>
            update({ ...draft, local_clock: event.target.checked })
          }
        />{" "}
        Show a secondary local clock
      </label>
      <p>
        Display formats apply immediately after saving. Timestamps stay in UTC.
      </p>
    </>
  );
}

function Displays({
  profile,
  arrangement,
  change,
}: {
  profile: Profile;
  arrangement: DisplaysState;
  change: (edit: Edit, message: string) => void;
}) {
  const [confirming, confirm] = useState(false);
  return (
    <>
      <div className="display-summary">
        <Icon name="Displays" />
        <div>
          <h3>Research · Primary window</h3>
          <p>Current section · {profile.view.section}</p>
          <p>Saved section · {profile.saved}</p>
        </div>
      </div>
      <MonitorMap state={arrangement} />
      <p>
        Navigation is remembered automatically. Save Layout replaces your saved
        starting point. Restoring it clears subsequent navigation and chart
        selections.
      </p>
      <div className="layout-controls">
        <button
          onClick={() =>
            change({ action: "save", view: profile.view }, "Layout saved.")
          }
        >
          Save Layout
        </button>
        <button
          onClick={() =>
            change({ action: "restore" }, "Saved layout restored.")
          }
        >
          Restore Saved Layout
        </button>
      </div>
      {confirming ? (
        <div className="confirm-layout">
          <p>
            Replace your saved layout with one Overview window? Preferences and
            read history will be kept.
          </p>
          <button
            onClick={() => {
              confirm(false);
              change(
                { action: "defaults", confirmed: true },
                "Default layout restored.",
              );
            }}
          >
            Confirm Restore Defaults
          </button>
          <button onClick={() => confirm(false)}>Keep layout</button>
        </div>
      ) : (
        <button className="reset-layout" onClick={() => confirm(true)}>
          Restore Defaults
        </button>
      )}
    </>
  );
}

export function Settings({
  notifications,
  diagnostics,
  displays,
  arrangement,
  profile,
  commit,
  close,
  busy,
  setBusy,
  children,
}: {
  notifications: NotificationProps;
  diagnostics: boolean;
  displays: boolean;
  arrangement: DisplaysState;
  profile: Profile;
  commit: (edit: Edit) => Promise<boolean>;
  close: () => void;
  busy: boolean;
  setBusy: (v: boolean) => void;
  children: ReactNode;
}) {
  const [page, show] = useState<Page>(
    diagnostics ? "Runtime Diagnostics" : displays ? "Displays" : "General",
  );
  const [draft, update] = useState(profile.preferences);
  const [message, report] = useState("");
  const dirty = Object.keys(draft).some(
    (k) =>
      draft[k as keyof Preferences] !==
      profile.preferences[k as keyof Preferences],
  );

  async function change(edit: Edit, message: string, exit = false) {
    if (busy) return;
    setBusy(true);
    report("");
    const ok = await commit(edit);
    setBusy(false);
    if (ok) {
      report(message);
      if (exit) close();
    }
  }
  function apply(exit: boolean) {
    if (!dirty) {
      if (exit) close();
      return;
    }
    void change(
      { action: "preferences", preferences: draft },
      "Preferences applied.",
      exit,
    );
  }
  function content() {
    switch (page) {
      case "General":
        return (
          <>
            <h3>Startup</h3>
            <p>
              Reopen your saved layout and return to the last section in each
              window. Use Displays to save or restore a starting point.
            </p>
            <h3>Backend</h3>
            <p>
              Closing PyPythia leaves the backend running. Start, stop or
              restart it explicitly in Runtime Diagnostics.
            </p>
          </>
        );
      case "Appearance":
        return (
          <>
            <h3>
              <span className="theme-swatch" /> Dark
            </h3>
            <p>Teal highlights your active Research section.</p>
            <h3>Focus mode</h3>
            <p>
              Press <kbd>F11</kbd> to hide or restore surrounding panels in this
              window.
            </p>
          </>
        );
      case "Displays":
        return (
          <Displays
            arrangement={arrangement}
            profile={profile}
            change={change}
          />
        );
      case "Date & Time":
        return (
          <DateSettings
            draft={draft}
            update={(next) => {
              report("");
              update(next);
            }}
          />
        );
      case "Notifications":
        return (
          <InboxPanel
            {...notifications}
            diagnostics={() => show("Runtime Diagnostics")}
          />
        );
      case "Runtime Diagnostics":
        return children;
      case "About":
        return (
          <>
            <h3>PyPythia · v{version}</h3>
            <p>Local research desktop for Windows</p>
            <p>Diagnostic checks use a synthetic dataset.</p>
            <details className="notices">
              <summary>Third-party notices</summary>
              <p>Charts by TradingView</p>
              <p>{notice}</p>
              <a
                href="https://www.tradingview.com/"
                target="_blank"
                rel="noopener noreferrer"
              >
                TradingView
              </a>
              <h4>Lightweight Charts 5.4.0</h4>
              <pre>{charts}</pre>
              <h4>fancy-canvas 2.1.0</h4>
              <pre>{canvas}</pre>
              <h4>tslib</h4>
              <pre>{tslib}</pre>
            </details>
          </>
        );
    }
  }
  return (
    <div className={displays ? "preferences displays-only" : "preferences"}>
      {!displays && (
        <aside aria-label="Settings pages">
          {pages.map((name) => (
            <button
              key={name}
              disabled={busy}
              aria-current={page === name ? "page" : undefined}
              onClick={() => {
                show(name);
                report("");
              }}
            >
              {name}
            </button>
          ))}
        </aside>
      )}
      <fieldset disabled={busy || arrangement.busy} className="settings-page">
        {!displays && <h2>{page}</h2>}
        {content()}
      </fieldset>
      <div className="settings-footer">
        {profile.warning ? (
          <span role="alert" className="attention">
            {profile.warning}
          </span>
        ) : (
          <span role="status">{busy ? "Saving…" : message}</span>
        )}
        <span className="spacer" />
        {displays ? (
          <button disabled={busy} onClick={close}>
            Close
          </button>
        ) : (
          <>
            <button disabled={busy || !dirty} onClick={() => apply(false)}>
              Apply
            </button>
            <button disabled={busy} onClick={close}>
              Cancel
            </button>
            <button
              className="primary"
              disabled={busy}
              onClick={() => apply(true)}
            >
              OK
            </button>
          </>
        )}
      </div>
    </div>
  );
}
