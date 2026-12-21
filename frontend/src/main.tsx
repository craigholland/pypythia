import { useEffect, useState, useRef } from "react";
import { createRoot } from "react-dom/client";
import { invoke } from "@tauri-apps/api/core";
import { GrafloriaFlow } from "@grafloria/react";
import { executors, type Snapshot } from "./health";
import "./style.css";

type Receipt = {
  submission_id: string;
  row_count: number;
  checksum: number;
  worker_pid: number;
};
const shortName = () => crypto.randomUUID().slice(0, 8);
const names: Record<string, string> = {
  cpu: "CPU",
  gpu: "GPU",
  extension: "Extension · CPU",
  "extension-gpu": "Extension · GPU",
};
function Diagram({ executor }: { executor: string }) {
  const nodes = ["Parquet", names[executor], "PostgreSQL"].map((label, i) => ({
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
        colorMode="light"
        defaultNodes={nodes}
        defaultEdges={[
          { source: "0", target: "1" },
          { source: "1", target: "2" },
        ]}
      />
    </div>
  );
}

export function App() {
  const [s, set] = useState<Snapshot>({ state: "connecting" });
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
  const available = executors(s);
  const online = s.state === "running";
  const gpuEnabled = s.gpu_enabled || !!s.gpu_pid;
  const submitReady =
    available.includes(selection) && /^[a-zA-Z0-9_-]{1,60}$/.test(label);
  async function act(action: string) {
    if (locked.current || (action === "diagnose" && !submitReady)) return;
    generation.current++;
    locked.current = true;
    working(true);
    showError("");
    try {
      if (action === "diagnose") {
        report(undefined);
        localStorage.setItem("request", label);
        localStorage.setItem("executor", selection);
        report(
          await invoke<Receipt>("operate", {
            action,
            label,
            executor: selection,
          }),
        );
      } else {
        const snapshot = await invoke<Snapshot>("operate", {
          action,
          label: "",
          executor: "",
        });
        set(snapshot);
      }
    } catch (e) {
      showError(String(e));
    } finally {
      locked.current = false;
      working(false);
    }
  }
  useEffect(() => {
    let active = true;
    invoke<Snapshot>("operate", { action: "open", label: "", executor: "" })
      .then(async (snapshot) => {
        if (active) set(snapshot);
        await invoke("mounted", { snapshot });
      })
      .catch(async (e) => {
        if (active) {
          set({ state: "unavailable" });
          showError(String(e));
        }
        await invoke("mounted", { snapshot: { error: String(e) } });
      });
    return () => {
      active = false;
    };
  }, []);
  useEffect(() => {
    const timer = setInterval(() => {
      if (locked.current || s.state === "connecting") return;
      const poll = ++generation.current;
      invoke<Snapshot>("operate", { action: "status", label: "", executor: "" })
        .then((snapshot) => {
          if (poll === generation.current) set(snapshot);
        })
        .catch(() => {
          if (poll === generation.current)
            set({
              state: "unavailable",
              reason:
                "Cannot reach backend. Refresh status or stop the backend.",
            });
        });
    }, 4000);
    return () => clearInterval(timer);
  }, [s.state]);
  const metrics = [
    ["CPU workers", online ? s.cpu_pids?.length : "—"],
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
    <>
      <header className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <svg viewBox="0 0 32 32" width="30" aria-hidden="true">
            <path
              d="M3 26 16 4l13 22H3Zm7-1 6-11 6 11"
              fill="none"
              stroke="#72dfc8"
              strokeWidth="2.7"
              strokeLinejoin="round"
            />
          </svg>
          <strong className="text-xl">PyPythia</strong>
          <span className="divider">Research</span>
        </div>
        <span className="mono text-xs">LOCAL WORKSPACE</span>
      </header>
      <main>
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-3xl font-semibold tracking-tight">Runtime</h1>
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
        {(error || s.reason) && (
          <div role="alert" className="mt-4 rounded-md bg-amber-100 p-3">
            {s.reason} {error}
          </div>
        )}
        {online &&
          s.worker_recovery?.map((worker) => (
            <div
              key={worker.worker_type}
              role="status"
              className="mt-4 rounded-md bg-amber-100 p-3"
            >
              <strong>{names[worker.worker_type] ?? worker.worker_type}</strong>{" "}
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
            Read the synthetic dataset and record its checksum. Reuse a request
            name to retrieve the same result.
          </p>
          <Diagram executor={selection} />
          <form
            className="flex items-end gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              void act("diagnose");
            }}
          >
            <label className="grow">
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
                {Object.keys(names).map((k) => (
                  <option key={k} disabled={!available.includes(k)} value={k}>
                    {names[k]}
                  </option>
                ))}
              </select>
            </label>
            <button disabled={busy || !submitReady} className="primary">
              Run check
            </button>
          </form>
          <div role="status" className="mt-4 text-sm">
            {receipt ? (
              <span>
                Recorded {receipt.row_count.toLocaleString()} rows · Checksum{" "}
                {receipt.checksum} · Worker {receipt.worker_pid}
              </span>
            ) : online ? (
              "Dataset " + s.dataset?.slice(0, 16)
            ) : (
              "Connect to the backend to run a check."
            )}
          </div>
        </section>
        <p className="text-sm">
          Closing this window leaves the backend running. Use Stop backend to
          end supervision.
        </p>
      </main>
    </>
  );
}
const root = document.getElementById("root");
if (root) createRoot(root).render(<App />);
