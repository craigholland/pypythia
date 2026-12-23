import { gpuStatus, workers, type Running, type Worker } from "./health";
import type { Observation } from "./runtime";
import { reading, services } from "./readings";

function WorkerRow({
  s,
  name,
  worker,
}: {
  s: Running;
  name: string;
  worker: Worker;
}) {
  const incident = s.worker_recovery.find((w) => w.worker_type === name);
  let text = worker.ready ? "Ready" : "Unavailable";
  let tone = worker.ready ? "good" : "";
  if (worker.gpu && !s.gpu_enabled) {
    text = s.gpu_configured ? "Off" : "Unconfigured";
  } else if (incident) {
    tone = "attention";
    text = worker.ready ? "Reduced capacity" : "Recovering";
    if (incident.retry_after_seconds)
      text += " · Retry in " + incident.retry_after_seconds + "s";
  }
  return (
    <div>
      <dt title={name}>
        {worker.label}
        {name === "cpu" && <span className="mono"> × {s.cpu_pids.length}</span>}
      </dt>
      <dd className={tone}>{text}</dd>
    </div>
  );
}

export function SystemStatus({ snapshot: s }: { snapshot: Observation }) {
  const { database, provider } = services(s);
  const online = s.state === "running";
  const types = online ? workers(s) : null;
  return (
    <>
      <dl className="services">
        <div>
          <dt>Backend</dt>
          <dd className={online ? "good" : "attention"}>
            <i />
            {s.state}
          </dd>
        </div>
        <div>
          <dt>PostgreSQL</dt>
          <dd className={database === "Ready" ? "good" : "attention"}>
            <i />
            {database}
          </dd>
        </div>
        <div>
          <dt>Provider</dt>
          <dd
            className={
              provider === "Ready"
                ? "good"
                : provider === "Disabled"
                  ? ""
                  : "attention"
            }
          >
            <i />
            {provider}
          </dd>
        </div>
      </dl>
      {online && s.provider_enabled && !s.provider_ready && (
        <p className="attention">{s.provider_status}</p>
      )}
      <div className="worker-title">
        <b>Workers</b>
        <span>
          GPU readiness ·{" "}
          <strong>{online ? gpuStatus(s) : "Unavailable"}</strong>
        </span>
      </div>
      {online && types?.size ? (
        <dl className="workers">
          {Array.from(types, ([key, worker]) => (
            <WorkerRow key={key} s={s} name={key} worker={worker} />
          ))}
        </dl>
      ) : (
        <p>{online ? "No registered workers" : "Workers unavailable"}</p>
      )}
    </>
  );
}

const scopes = [
  ["machine", "Machine", "CPU", "Physical RAM", "Total"],
  ["job", "Backend job", "CPU · machine share", "Committed", "Job limit"],
  ["gpu", "GPU device", "Utilization", "Device memory", "Total"],
] as const;

export function Resources({
  snapshot: s,
  exact = false,
}: {
  snapshot: Observation;
  exact?: boolean;
}) {
  const resources = s.state === "running" ? s.resources : null;
  return (
    <div className="resources">
      {scopes.map(([key, title, utilization, memory, limit]) => {
        const sample = resources?.[key];
        const value = reading(sample, s.receivedAt);
        return (
          <div className="scope" key={key}>
            <div className="scope-title">
              <b>{title}</b>
              {value && (
                <span
                  className={value.stale ? "attention" : ""}
                  title={value.observed}
                >
                  {value.age}
                </span>
              )}
            </div>
            {sample && value ? (
              <>
                <dl>
                  <div>
                    <dt>{utilization}</dt>
                    <dd>{value.load}</dd>
                    {sample.utilization_percent !== null && (
                      <meter
                        aria-label={title + " " + utilization}
                        max="100"
                        value={sample.utilization_percent}
                      />
                    )}
                  </div>
                  <div>
                    <dt>{memory}</dt>
                    <dd>{value.memory}</dd>
                    {value.share !== null && (
                      <meter
                        aria-label={title + " " + memory}
                        max="100"
                        value={value.share}
                      />
                    )}
                  </div>
                  <div>
                    <dt>{limit}</dt>
                    <dd>{value.capacity}</dd>
                  </div>
                </dl>
                {exact && (
                  <details>
                    <summary>Sample details</summary>
                    <div className="mono">
                      {value.observed} · {sample.observed_at_unix_ms} ms
                      <br />
                      {utilization}{" "}
                      {sample.utilization_percent === null
                        ? "Unavailable"
                        : sample.utilization_percent + "%"}{" "}
                      · {memory}{" "}
                      {sample.memory_used_bytes === null
                        ? "Unavailable"
                        : sample.memory_used_bytes + " B"}{" "}
                      · {limit}{" "}
                      {sample.memory_limit_bytes === null
                        ? "Unavailable"
                        : sample.memory_limit_bytes + " B"}
                    </div>
                  </details>
                )}
              </>
            ) : (
              <span>Unavailable</span>
            )}
          </div>
        );
      })}
    </div>
  );
}
