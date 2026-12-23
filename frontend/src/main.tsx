import { useEffect, useState, useRef } from "react";
import { createRoot } from "react-dom/client";
import { invoke } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { useRuntime, type Observation } from "./runtime";
import { Workspace } from "./Workspace";
import { useProfile } from "./profile";
import { GrafloriaFlow } from "@grafloria/react";
import { executors, parseReceipt, type Receipt } from "./health";
import "./style.css";

type StatusAction =
  "status" | "start" | "restart" | "stop" | "reset" | "gpu-on" | "gpu-off";

const shortName = () => crypto.randomUUID().slice(0, 8);
const builtins = new Map([
  ["cpu", "CPU"],
  ["gpu", "GPU"],
]);
function Diagram({ executor }: { executor: string }) {
  const nodes = ["Parquet", executor, "PostgreSQL"].map((label, i) => ({
    id: String(i),
    label,
    position: { x: i * 240, y: 30 },
  }));
  return (
    <div className="graph" aria-label="Diagnostic data flow">
      <GrafloriaFlow
        key={executor}
        readonly
        fitView
        enablePan={false}
        enableZoom={false}
        colorMode="dark"
        defaultNodes={nodes}
        defaultEdges={[
          { source: "0", target: "1" },
          { source: "1", target: "2" },
        ]}
      />
    </div>
  );
}

export function App({ primary }: { primary: boolean }) {
  const profile = useProfile(primary);
  // Install the close listener before accepting edits or reporting a smoke mount.
  if (profile.guard === "failed")
    return (
      <div className="empty" role="alert">
        <p>Could not set up desktop close handling.</p>
        <button onClick={() => window.location.reload()}>Retry</button>
        <button onClick={() => void getCurrentWindow().close()}>
          Close window
        </button>
      </div>
    );
  if (profile.guard !== "ready")
    return <div role="status">Opening workspace…</div>;
  return <ConnectedWorkspace primary={primary} profile={profile} />;
}

function ConnectedWorkspace({
  primary,
  profile,
}: {
  primary: boolean;
  profile: ReturnType<typeof useProfile>;
}) {
  const snapshot = useRuntime();
  return (
    <Workspace primary={primary} snapshot={snapshot} profile={profile}>
      <Diagnostics s={snapshot} />
    </Workspace>
  );
}

export function Diagnostics({ s }: { s: Observation }) {
  const [error, showError] = useState("");
  const [busy, working] = useState(false);
  const [selection, choose] = useState(
    () => localStorage.getItem("executor") ?? "cpu",
  );
  const [label, rename] = useState(
    () => localStorage.getItem("request") ?? shortName(),
  );
  const [receipt, report] = useState<Receipt>();
  const locked = useRef(false);
  const generation = useRef(0);
  const online = s.state === "running";
  const reason = online ? null : s.reason;
  const available = online ? executors(s) : [];
  const names = (online && s.catalogLabels) || builtins;
  const gpuEnabled = online && s.gpu_enabled;
  const lookupReady =
    online && s.database_ready && /^[a-zA-Z0-9_-]{1,60}$/.test(label);
  const submitReady = lookupReady && available.includes(selection);

  async function act(action: StatusAction | "diagnose" | "receipt") {
    if (
      locked.current ||
      (action === "diagnose" && !submitReady) ||
      (action === "receipt" && !lookupReady)
    )
      return;
    const current = ++generation.current;
    locked.current = true;
    working(true);
    showError("");
    try {
      if (action === "diagnose" || action === "receipt") {
        report(undefined);
        if (action === "diagnose") {
          localStorage.setItem("request", label);
          localStorage.setItem("executor", selection);
        }
        const value = await invoke<unknown>("operate", {
          action,
          label,
          executor: action === "diagnose" ? selection : "",
        });
        if (current === generation.current) report(parseReceipt(value));
      } else {
        await invoke("operate", { action, label: "", executor: "" });
      }
    } catch (e) {
      if (current !== generation.current) return;
      showError(String(e));
    } finally {
      if (current === generation.current) {
        locked.current = false;
        working(false);
      }
    }
  }

  useEffect(
    () => () => {
      generation.current++;
    },
    [],
  );
  const metrics = [
    ["CPU workers", online ? s.cpu_pids.length : "—"],
    [
      "GPU",
      !online
        ? "—"
        : s.gpu_pid
          ? "Active"
          : gpuEnabled
            ? "Recovering"
            : s.gpu_configured
              ? "Idle"
              : "Unconfigured",
    ],
    ["PostgreSQL", !online ? "—" : s.database_ready ? "Ready" : "Offline"],
    ["Provider", online ? s.provider_status : "—"],
  ];
  return (
    <div className="diagnostics">
      <div>
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h2>Backend</h2>
            <div className="mt-2 flex items-center gap-2">
              <i className={online ? "live" : ""} />
              <b className="capitalize">{s.state}</b>
              {online && (
                <span className="mono text-xs">
                  {" "}
                  · PID {s.backend_pid} · API v{s.contract_major}
                </span>
              )}
            </div>
          </div>
          <div className="flex gap-2">
            <button disabled={busy} onClick={() => act("status")}>
              Refresh
            </button>
            {online && (
              <button disabled={busy} onClick={() => act("restart")}>
                Restart
              </button>
            )}
            {[
              "running",
              "stale",
              "conflict",
              "unavailable",
              "starting",
              "recovering",
            ].includes(s.state) && (
              <button disabled={busy} onClick={() => act("stop")}>
                Stop backend
              </button>
            )}
            {["failed", "stale"].includes(s.state) && (
              <button disabled={busy} onClick={() => act("reset")}>
                Reset after repair
              </button>
            )}
            {["new", "stopped"].includes(s.state) && (
              <button
                className="primary"
                disabled={busy}
                onClick={() => act("start")}
              >
                Start backend
              </button>
            )}
          </div>
        </div>
        {(error || reason) && (
          <div role="alert" className="mt-4 rounded-md bg-amber-100 p-3">
            {reason} {error}
          </div>
        )}
        {online &&
          s.worker_recovery.map((worker) => (
            <div
              key={worker.worker_type}
              role="status"
              className="mt-4 rounded-md bg-amber-100 p-3"
            >
              <strong>
                {builtins.get(worker.worker_type) ?? worker.worker_type}
              </strong>{" "}
              {worker.available ? "has reduced capacity" : "is unavailable"}.{" "}
              {worker.reason}.{" "}
              {worker.retry_after_seconds
                ? `Automatic retry in ${worker.retry_after_seconds}s.`
                : "Waiting for a replacement to report ready."}
            </div>
          ))}
        <section className="metrics grid grid-cols-4">
          {metrics.map(([name, value]) => (
            <div key={name}>
              <span className="caption">{name}</span>
              <strong>{value}</strong>
            </div>
          ))}
        </section>
        <section>
          <div className="flex items-center justify-between gap-3">
            <h2>Worker diagnostic</h2>
            {online && s.gpu_configured && (
              <button
                disabled={busy}
                onClick={() => act(gpuEnabled ? "gpu-off" : "gpu-on")}
              >
                {gpuEnabled ? "Release GPU" : "Enable GPU"}
              </button>
            )}
          </div>
          <p>
            Run check uses the selected worker. Get receipt reads the saved
            result by request name.
          </p>
          <Diagram executor={names.get(selection) ?? selection} />
          <form
            className="flex flex-wrap items-end gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              void act("diagnose");
            }}
          >
            <label className="grow basis-32">
              Request name
              <input
                disabled={busy}
                value={label}
                maxLength={60}
                onChange={(e) => {
                  rename(e.target.value);
                  report(undefined);
                }}
              />
            </label>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                rename(shortName());
                report(undefined);
              }}
            >
              New name
            </button>
            <label>
              Worker
              <select
                disabled={busy}
                value={selection}
                onChange={(e) => {
                  choose(e.target.value);
                  report(undefined);
                }}
              >
                {!names.has(selection) && (
                  <option value={selection} disabled>
                    {selection} (unavailable)
                  </option>
                )}
                {Array.from(names, ([k, label]) => (
                  <option key={k} disabled={!available.includes(k)} value={k}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              disabled={busy || !lookupReady}
              onClick={() => act("receipt")}
            >
              Get receipt
            </button>
            <button disabled={busy || !submitReady} className="primary">
              Run check
            </button>
          </form>
          <div role="status" className="mt-4 text-sm">
            {receipt ? (
              <span>
                Recorded {BigInt(receipt.row_count).toLocaleString()} rows ·
                Checksum {receipt.checksum} · Worker {receipt.worker_pid}
              </span>
            ) : online ? (
              "Dataset " + s.dataset.slice(0, 16)
            ) : (
              "Connect to the backend to run a check."
            )}
          </div>
        </section>
        <p className="text-sm">
          Closing this window leaves the backend running. Use Stop backend to
          end supervision.
        </p>
      </div>
    </div>
  );
}
const root = document.getElementById("root");
if (root)
  createRoot(root).render(
    <App primary={getCurrentWindow().label === "main"} />,
  );
