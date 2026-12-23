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
import { Pending, Research } from "./Research";
import {
  sections,
  type useProfile,
  type Section,
  type Preferences,
} from "./profile";
import { Clock, Settings } from "./Settings";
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
  return (
    <footer className="statusbar">
      <button onClick={open}>
        <i className={online ? "good" : "attention"} />
        Backend {s.state}
      </button>
      <button onClick={open}>
        <Icon name="Database" />
        PostgreSQL{" "}
        {online ? (s.database_ready ? "ready" : "offline") : "unavailable"}
      </button>
      <button onClick={open}>
        Provider {online ? s.provider_status : "unavailable"}
      </button>
      <span className="spacer" />
      <button onClick={open}>
        <Icon name="Processor" />
        CPU workers {online ? s.cpu_pids.length : "—"}
      </button>
      <button onClick={open}>
        GPU{" "}
        {online
          ? s.gpu_pid
            ? "active"
            : s.gpu_enabled
              ? "recovering"
              : s.gpu_configured
                ? "idle"
                : "unconfigured"
          : "—"}
      </button>
      <button onClick={open}>Memory —</button>
      <Clock preferences={preferences} />
      <span className="mono">v{version}</span>
    </footer>
  );
}

function TitleBar({
  primary,
  section,
  navigate,
  open,
}: {
  primary: boolean;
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
            title="Displays"
            aria-label="Displays"
            onClick={() => open("Displays")}
          >
            <Icon name="Displays" />
            <span>Displays</span>
          </button>
          <button
            title="Settings"
            aria-label="Settings"
            onClick={() => open("Settings")}
          >
            <Icon name="Settings" />
          </button>
          <button
            title="Notifications"
            aria-label="Notifications"
            onClick={() => open("Notifications")}
          >
            <Icon name="Notifications" />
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
  name: DialogName;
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
  const [busy, setBusy] = useState(false);
  const [panel, open] = useState<DialogName | null>(null);
  const [focused, focus] = useState(false);
  const workspace = useRef<HTMLDivElement>(null);
  const exit = useRef<HTMLButtonElement>(null);
  const restore = useRef<HTMLElement | null>(null);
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
      if (!event.repeat && !panel) focus((value) => !value);
    }
    view.addEventListener("keydown", keydown);
    return () => view.removeEventListener("keydown", keydown);
  }, [panel, state]);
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
        section={active}
        navigate={navigate}
        open={open}
      />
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
        <Panel name={panel} busy={busy} close={() => open(null)}>
          {state.warning &&
            (panel === "Runtime Diagnostics" || panel === "Notifications") && (
              <div className="attention" role="alert">
                {state.warning}
              </div>
            )}
          {panel === "Runtime Diagnostics" ? (
            children
          ) : panel === "Settings" || panel === "Displays" ? (
            <Settings
              displays={panel === "Displays"}
              profile={state}
              commit={commit}
              busy={busy}
              setBusy={setBusy}
              close={() => open(null)}
            >
              {children}
            </Settings>
          ) : (
            <div className="empty">
              <Icon name={panel} />
              <Pending />
            </div>
          )}
        </Panel>
      )}
    </div>
  );
}
