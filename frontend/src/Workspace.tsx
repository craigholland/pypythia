import { gpuStatus } from "./health";
import { services, reading } from "./readings";
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { version } from "../package.json";
import { Icon } from "./Icon";
import { Research } from "./Research";
import { useCatalog } from "./marketReads";
import { InboxPanel, type NotificationProps } from "./InboxPanel";
import { warnings } from "./notifications";
import {
  sections,
  type useProfile,
  type Section,
  type Preferences,
} from "./profile";
import { Clock, Settings } from "./Settings";
import { useDisplays } from "./displays";
import type { Observation } from "./runtime";

type DialogName =
  "Displays" | "Settings" | "Notifications" | "Runtime Diagnostics";

function StatusBar({
  snapshot: s,
  preferences,
  open,
}: {
  snapshot: Observation;
  preferences: Preferences;
  open: () => void;
}) {
  const online = s.state === "running";
  const { provider, database } = services(s);
  const machine = reading(online ? s.resources?.machine : null, s.receivedAt);
  const gpu = reading(online ? s.resources?.gpu : null, s.receivedAt);
  return (
    <footer className="statusbar">
      <button onClick={open}>
        <i className={online ? "good" : "attention"} />
        Backend {s.state}
      </button>
      <button onClick={open}>
        <Icon name="Database" />
        PostgreSQL {database}
      </button>
      <button onClick={open}>Provider {provider}</button>
      <span className="spacer" />
      <button onClick={open}>
        <Icon name="Processor" />
        Machine CPU {machine?.load ?? "Unavailable"}
        {machine?.stale && <span className="attention">Stale</span>}
      </button>
      <button onClick={open}>
        GPU {online ? gpuStatus(s) : "Unavailable"} · Device{" "}
        {gpu?.load ?? "Unavailable"}
        {gpu?.stale && <span className="attention">Stale</span>}
      </button>
      <button onClick={open}>
        Machine RAM {machine?.memory ?? "Unavailable"}
        {machine?.stale && <span className="attention">Stale</span>}
      </button>
      <Clock preferences={preferences} />
      <span className="mono">v{version}</span>
    </footer>
  );
}

function TitleBar({
  primary,
  unread,
  warning,
  dirty,
  section,
  navigate,
  open,
}: {
  primary: boolean;
  unread: number;
  warning: boolean;
  dirty: boolean;
  section: Section;
  navigate: (section: Section) => void;
  open: (name: DialogName) => void;
}) {
  const [failure, setFailure] = useState("");
  function control(action: "minimize" | "toggleMaximize" | "close") {
    void getCurrentWindow()
      [action]()
      .catch((e) => setFailure(String(e)));
  }
  return (
    <header className="titlebar" data-tauri-drag-region="">
      <div className="brand" data-tauri-drag-region="">
        <svg viewBox="0 0 36 32" aria-hidden="true">
          <path
            fill="currentColor"
            d="M0 32 18 0l18 32h-9L18 15 9 32Zm13 0 5-9 5 9Z"
          />
          <path fill="#a2fae9" d="M0 32 18 0l4.4 8L9 32Z" />
        </svg>
        <b>PyPythia</b>
      </div>
      <nav aria-label="Research">
        {sections.map((name) => (
          <button
            key={name}
            aria-current={section === name ? "page" : undefined}
            onClick={() => navigate(name)}
          >
            <Icon name={name} />
            {name}
          </button>
        ))}
      </nav>
      <div className="spacer" data-tauri-drag-region="" />
      {primary && (
        <div className="global">
          <button
            title={dirty ? "Displays · Unsaved layout" : "Displays"}
            aria-label={dirty ? "Displays *" : "Displays"}
            onClick={() => open("Displays")}
          >
            <Icon name="Displays" />
            <span>Displays</span>
            {dirty && <b className="attention">*</b>}
          </button>
          <button
            title="Settings"
            aria-label="Settings"
            onClick={() => open("Settings")}
          >
            <Icon name="Settings" />
          </button>
          <button
            className="bell"
            title={
              "Notifications · " +
              unread +
              " unread" +
              (warning ? " · History warning" : "")
            }
            aria-label="Notifications"
            aria-description={
              unread + " unread" + (warning ? ", history warning" : "")
            }
            onClick={() => open("Notifications")}
          >
            <Icon name="Notifications" />
            {(warning || unread > 0) && (
              <b className={warning ? "attention" : "good"}>
                {warning ? "!" : unread > 99 ? "99+" : unread}
              </b>
            )}
          </button>
        </div>
      )}
      <div className="window-controls">
        <button
          aria-label="Minimize"
          title="Minimize"
          onClick={() => control("minimize")}
        >
          <Icon name="Minimize" />
        </button>
        <button
          aria-label="Maximize or restore"
          title="Maximize or restore"
          onClick={() => control("toggleMaximize")}
        >
          <Icon name="Maximize" />
        </button>
        <button
          aria-label="Close window"
          title="Close window"
          onClick={() => control("close")}
        >
          <Icon name="Close" />
        </button>
      </div>
      {failure && <p role="alert">{failure}</p>}
    </header>
  );
}

function Panel({
  name,
  close,
  busy,
  children,
}: {
  name: DialogName | "Save layout changes?";
  close: () => void;
  busy: boolean;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={name}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) close();
      }}
    >
      <div className="panel-heading">
        <h1>{name}</h1>
        <button aria-label="Close dialog" disabled={busy} onClick={close}>
          <Icon name="Close" />
        </button>
      </div>
      {children}
    </dialog>
  );
}

export function Workspace({
  primary,
  snapshot,
  profile,
  children,
}: {
  primary: boolean;
  snapshot: Observation;
  profile: ReturnType<typeof useProfile>;
  children: ReactNode;
}) {
  const { state, commit, navigate: remember } = profile;
  const displays = useDisplays(primary);
  const catalog = useCatalog(snapshot, state?.view.section);
  const [busy, setBusy] = useState(false);
  const [panel, open] = useState<DialogName | null>(null);
  const [focused, focus] = useState(false);
  const workspace = useRef<HTMLDivElement>(null);
  const exit = useRef<HTMLButtonElement>(null);
  const restore = useRef<HTMLElement | null>(null);
  const direct = !primary && panel === "Runtime Diagnostics";
  const diagnostics = () => open("Runtime Diagnostics");
  useEffect(() => {
    if (!state) return;
    const view = workspace.current!.ownerDocument.defaultView!;
    function keydown(event: KeyboardEvent) {
      if (
        event.key !== "F11" ||
        (event.target instanceof Element &&
          event.target !== view.document.body &&
          !workspace.current?.contains(event.target))
      )
        return;
      event.preventDefault();
      if (!event.repeat && !panel && !profile.prompt) focus((value) => !value);
    }
    view.addEventListener("keydown", keydown);
    return () => view.removeEventListener("keydown", keydown);
  }, [panel, state, profile.prompt]);
  useLayoutEffect(() => {
    if (focused) {
      exit.current?.focus();
    } else {
      restore.current?.focus();
      restore.current = null;
    }
  }, [focused]);
  if (!state)
    return (
      <div role="status" className="empty">
        Opening workspace…
      </div>
    );
  const active = state.view.section;
  const notifications: NotificationProps = {
    inbox: snapshot.inbox,
    read: new Set(state.read_ids),
    busy,
    acknowledge: async (ids) => {
      if (busy) return;
      setBusy(true);
      try {
        await commit({ action: "read", ids });
      } finally {
        setBusy(false);
      }
    },
  };
  const navigate = (section: Section) => remember({ ...state.view, section });
  return (
    <div
      ref={workspace}
      className={focused ? "workspace focused" : "workspace"}
      onFocus={(event) => {
        if (!focused && !panel) restore.current = event.target;
      }}
    >
      <TitleBar
        primary={primary}
        unread={
          snapshot.inbox?.history.events.filter(
            (e) => !notifications.read.has(e.event_id),
          ).length ?? 0
        }
        warning={warnings(snapshot.inbox).length > 0}
        dirty={displays.layout?.dirty ?? false}
        section={active}
        navigate={navigate}
        open={open}
      />
      {primary && !panel && displays.layout?.windows.some((w) => w.missing) && (
        <div
          className="profile-warning placement-warning attention"
          role="status"
        >
          <span>A saved display is unavailable.</span>
          <button type="button" onClick={() => open("Displays")}>
            <Icon name="Displays" />
            Review placement
          </button>
        </div>
      )}
      {state.warning && !panel && (
        <div className="profile-warning attention" role="alert">
          {state.warning}
        </div>
      )}
      <main>
        {sections.map((name) => (
          <div
            className="view"
            role="region"
            key={name}
            aria-label={name}
            hidden={name !== active}
          >
            <Research
              catalog={catalog}
              section={name}
              timeframe={state.view.timeframe}
              select={(timeframe) => remember({ ...state.view, timeframe })}
              snapshot={snapshot}
              navigate={navigate}
              diagnostics={diagnostics}
            />
          </div>
        ))}
      </main>
      <StatusBar
        snapshot={snapshot}
        preferences={state.preferences}
        open={diagnostics}
      />
      {focused && (
        <button ref={exit} className="exit-focus" onClick={() => focus(false)}>
          <Icon name="Focus" />
          Exit focus <kbd>F11</kbd>
        </button>
      )}
      {panel && (
        <Panel
          name={primary && panel === "Runtime Diagnostics" ? "Settings" : panel}
          busy={busy}
          close={() => open(null)}
        >
          {state.warning && (direct || panel === "Notifications") && (
            <div className="attention" role="alert">
              {state.warning}
            </div>
          )}
          {direct ? (
            children
          ) : panel !== "Notifications" ? (
            <Settings
              notifications={notifications}
              diagnostics={panel === "Runtime Diagnostics"}
              displays={panel === "Displays"}
              arrangement={displays}
              profile={state}
              commit={commit}
              busy={busy}
              setBusy={setBusy}
              close={() => open(null)}
            >
              {children}
            </Settings>
          ) : (
            <InboxPanel {...notifications} diagnostics={diagnostics} />
          )}
        </Panel>
      )}
      {profile.prompt && (
        <Panel
          name="Save layout changes?"
          busy={profile.closing}
          close={() => void profile.decide("check")}
        >
          <div className="settings-page">
            <p>
              Save the current window arrangement before closing all windows?
              Discard keeps the previous layout and valid session changes.
            </p>
            {state.warning && (
              <p className="attention" role="alert">
                {state.warning}
              </p>
            )}
            <fieldset disabled={profile.closing} className="layout-controls">
              <button
                className="primary"
                onClick={() => void profile.decide("save")}
              >
                Save
              </button>
              <button onClick={() => void profile.decide("discard")}>
                Discard
              </button>
              <button onClick={() => void profile.decide("check")}>
                Cancel
              </button>
            </fieldset>
          </div>
        </Panel>
      )}
    </div>
  );
}
