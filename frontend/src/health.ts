type WorkerRecovery = {
  worker_type: string;
  reason: string;
  retry_after_seconds: number;
  available: boolean;
};

export type ResourceSample = {
  observed_at_unix_ms: string;
  utilization_percent: number | null;
  memory_used_bytes: string | null;
  memory_limit_bytes: string | null;
};

type Confirmation = {
  event_id: string;
  occurred_at_unix_ms: string;
  launch: string;
  kind: "backend_stopped" | "backend_failed";
};

export type Worker = { label: string; ready: boolean; gpu: boolean };

export type Running = {
  event_feed?: { available: boolean; history_incomplete: boolean } | null;
  state: "running";
  contract_major: 1;
  launch: string;
  backend_pid: number;
  supervisor_pid: number;
  cpu_pids: number[];
  gpu_pid: number;
  gpu_configured: boolean;
  gpu_enabled: boolean;
  worker_recovery: WorkerRecovery[];
  catalog?: Map<string, Worker>;
  provider_enabled: boolean;
  provider_ready: boolean;
  provider_status: string;
  database_ready: boolean;
  features: string[];
  dataset: string;
  resources?: Record<"machine" | "job" | "gpu", ResourceSample | null> | null;
};

export type Snapshot = { history_incomplete?: boolean } & (
  | Running
  | {
      state: "new" | "starting" | "stopped";
      reason: string | null;
      transition?: Confirmation;
    }
  | {
      state: "failed" | "stale" | "recovering" | "unavailable" | "conflict";
      reason: string;
      transition?: Confirmation;
    }
);

export type Receipt = {
  submission_id: string;
  row_count: string;
  checksum: string;
  worker_pid: number;
};

export function record(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function text(v: unknown): v is string {
  return typeof v === "string" && v.trim().length > 0;
}

function uint32(v: unknown): v is number {
  return (
    typeof v === "number" && Number.isInteger(v) && v >= 0 && v <= 0xffffffff
  );
}

function pid(v: unknown): v is number {
  return uint32(v) && v > 0;
}

function recovery(v: unknown): v is WorkerRecovery {
  return (
    record(v) &&
    text(v.worker_type) &&
    /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/.test(v.worker_type) &&
    text(v.reason) &&
    uint32(v.retry_after_seconds) &&
    typeof v.available === "boolean"
  );
}

function running(v: unknown): v is Omit<
  Running,
  "resources" | "event_feed" | "catalog"
> & {
  history_incomplete?: unknown;
  event_feed?: unknown;
} {
  return (
    record(v) &&
    v.state === "running" &&
    v.contract_major === 1 &&
    text(v.launch) &&
    /^[0-9a-f]{32}$/.test(v.launch) &&
    pid(v.backend_pid) &&
    pid(v.supervisor_pid) &&
    Array.isArray(v.cpu_pids) &&
    v.cpu_pids.every(pid) &&
    uint32(v.gpu_pid) &&
    typeof v.gpu_configured === "boolean" &&
    typeof v.gpu_enabled === "boolean" &&
    (!v.gpu_enabled || v.gpu_configured) &&
    (!v.gpu_pid || v.gpu_enabled) &&
    Array.isArray(v.worker_recovery) &&
    v.worker_recovery.every(recovery) &&
    typeof v.provider_enabled === "boolean" &&
    typeof v.provider_ready === "boolean" &&
    (!v.provider_ready || v.provider_enabled) &&
    text(v.provider_status) &&
    typeof v.database_ready === "boolean" &&
    Array.isArray(v.features) &&
    v.features.every(text) &&
    v.features.includes("diagnostic") &&
    v.worker_recovery.every(
      (w) =>
        w.worker_type === "cpu" ||
        w.worker_type === "gpu" ||
        (v.provider_enabled &&
          (!v.provider_ready ||
            (Array.isArray(v.features) && v.features.includes(w.worker_type)))),
    ) &&
    text(v.dataset) &&
    /^[0-9a-f]{64}$/.test(v.dataset)
  );
}

function sample(value: unknown): ResourceSample | null {
  if (!record(value)) return null;
  const {
    observed_at_unix_ms: time,
    utilization_percent: percent,
    memory_used_bytes: used,
    memory_limit_bytes: limit,
  } = value;
  if (!uint64(time) || time === "0" || BigInt(time) > 9223372036854775807n)
    return null;
  return {
    observed_at_unix_ms: time,
    utilization_percent:
      typeof percent === "number" && percent >= 0 && percent <= 100
        ? percent
        : null,
    memory_used_bytes: uint64(used) ? used : null,
    memory_limit_bytes: uint64(limit) ? limit : null,
  };
}

function confirmation(state: unknown, item: unknown): Confirmation | undefined {
  if (!record(item)) return;
  const { event_id, occurred_at_unix_ms, launch, kind } = item;
  const id = (s: unknown): s is string => text(s) && /^[0-9a-f]{32}$/.test(s);
  if (
    ((state === "stopped" && kind === "backend_stopped") ||
      (state === "failed" && kind === "backend_failed")) &&
    id(event_id) &&
    (id(launch) || (state === "stopped" && launch === "")) &&
    uint64(occurred_at_unix_ms) &&
    occurred_at_unix_ms !== "0" &&
    BigInt(occurred_at_unix_ms) <= 9223372036854775807n
  )
    return { event_id, occurred_at_unix_ms, launch, kind };
}

export function parseSnapshot(value: unknown): Snapshot {
  if (running(value)) {
    const feed = value.event_feed;
    const status = {
      ...value,
      event_feed:
        record(feed) &&
        typeof feed.available === "boolean" &&
        typeof feed.history_incomplete === "boolean"
          ? {
              available: feed.available,
              history_incomplete: feed.history_incomplete,
            }
          : undefined,
      history_incomplete:
        value.history_incomplete === true ||
        (record(feed) && feed.history_incomplete === true) ||
        undefined,
    };
    // Ignore any stale offline identity on a live health response.
    if ("transition" in status) delete status.transition;
    // The projected map is client-owned. Never trust a similarly named extension.
    if ("catalog" in status) delete status.catalog;
    if (!("resources" in value)) return status;
    const r = value.resources;
    return {
      ...status,
      resources: record(r)
        ? {
            machine: sample(r.machine),
            job: sample(r.job),
            gpu: sample(r.gpu),
          }
        : null,
    };
  }
  if (record(value)) {
    const { state, reason } = value;
    const transition = confirmation(state, value.transition);
    const history = {
      ...(transition && { transition }),
      ...(value.history_incomplete === true && { history_incomplete: true }),
    };
    if (
      (state === "new" || state === "starting" || state === "stopped") &&
      (reason === null || text(reason))
    )
      return { state, reason, ...history };
    if (
      (state === "failed" ||
        state === "stale" ||
        state === "recovering" ||
        state === "unavailable" ||
        state === "conflict") &&
      text(reason)
    )
      return { state, reason, ...history };
  }
  throw new Error("Invalid backend status");
}

// A new action needs a complete, consistent registration and current capacity.
function supportedControl(
  item: Record<string, unknown>,
  req: Record<string, unknown>,
  snapshot: Running,
) {
  if (
    item.available !== true ||
    typeof item.accepts_input_ref !== "boolean" ||
    !text(item.label) ||
    req.cpu_slots !== 1 ||
    !uint32(req.memory_mib) ||
    req.memory_mib === 0
  )
    return false;
  const gpu =
    req.gpu_slots === 1 &&
    uint32(req.vram_mib) &&
    req.vram_mib > 0 &&
    snapshot.gpu_enabled;
  const cpu = req.gpu_slots === 0 && req.vram_mib === 0;
  if (req.worker_type === "cpu" || req.worker_type === "gpu") {
    return (
      item.owner === 1 &&
      !item.accepts_input_ref &&
      (req.worker_type === "cpu"
        ? cpu && snapshot.cpu_pids.length > 0
        : gpu && !!snapshot.gpu_pid)
    );
  }
  return item.owner === 2 && snapshot.provider_ready && (cpu || gpu);
}

// An advertised catalog replaces the legacy recovery projection, even if empty.
export function parseRuntimeSnapshot(value: unknown): Snapshot {
  const snapshot = parseSnapshot(value);
  if (snapshot.state !== "running" || !record(value)) return snapshot;
  const catalog = value.worker_catalog;
  if (catalog == null) return snapshot;
  if (!record(catalog) || !Array.isArray(catalog.types))
    throw new Error("Invalid worker catalog");

  const types = new Map<string, Worker>();
  const entries: WorkerRecovery[] = [];
  for (const item of catalog.types) {
    if (!record(item) || !record(item.requirements))
      throw new Error("Invalid worker requirements");
    const key = item.requirements.worker_type;
    if (
      !text(key) ||
      !/^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/.test(key) ||
      types.has(key) ||
      typeof item.available !== "boolean"
    )
      throw new Error("Invalid worker entry");
    types.set(key, {
      label: text(item.label) ? item.label : key,
      ready: supportedControl(item, item.requirements, snapshot),
      gpu: item.requirements.gpu_slots === 1,
    });
    const detail = item.recovery;
    if (detail == null) continue;
    if (
      !record(detail) ||
      !text(detail.reason) ||
      !uint32(detail.retry_after_seconds)
    )
      throw new Error("Invalid worker recovery");
    entries.push({
      worker_type: key,
      available: item.available,
      reason: detail.reason,
      retry_after_seconds: detail.retry_after_seconds,
    });
  }
  return {
    ...snapshot,
    worker_recovery: entries,
    catalog: types,
  };
}

export function uint64(v: unknown): v is string {
  return (
    typeof v === "string" &&
    /^(0|[1-9][0-9]{0,19})$/.test(v) &&
    BigInt(v) <= 18446744073709551615n
  );
}

export function parseReceipt(value: unknown): Receipt {
  if (record(value)) {
    const { submission_id, row_count, checksum, worker_pid } = value;
    if (
      text(submission_id) &&
      /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(submission_id) &&
      uint64(row_count) &&
      row_count !== "0" &&
      uint64(checksum) &&
      pid(worker_pid)
    ) {
      return { submission_id, row_count, checksum, worker_pid };
    }
  }
  throw new Error("Invalid diagnostic receipt");
}

// Older desktop builds do not attach a publication time to the observation.
export function receiptTime(value: unknown): bigint {
  if (record(value) && uint64(value.desktop_received_at_unix_ms))
    return BigInt(value.desktop_received_at_unix_ms);
  return BigInt(Date.now());
}

// Separate ready capacity from the database prerequisite for submission.
export function workers(s: Running): Map<string, Worker> {
  if (s.catalog) return s.catalog;
  // Older hosts lack device attributes for provider features.
  const builtins = new Map<string, Worker>();
  for (const [key, count] of [
    ["cpu", s.cpu_pids.length],
    ["gpu", s.gpu_pid],
  ] as const) {
    builtins.set(key, {
      label: key.toUpperCase(),
      gpu: key === "gpu",
      ready:
        count > 0 &&
        !s.worker_recovery.some((w) => w.worker_type === key && !w.available),
    });
  }
  return builtins;
}

export function gpuStatus(s: Running) {
  if (!s.gpu_configured) return "Unconfigured";
  if (!s.gpu_enabled) return "Off";
  const types = workers(s);
  if (Array.from(types.values()).some((w) => w.gpu && w.ready)) return "Ready";
  if (s.worker_recovery.some((w) => types.get(w.worker_type)?.gpu))
    return "Recovering";
  return "Unavailable";
}

export function executors(s: Snapshot) {
  if (s.state !== "running" || !s.database_ready) return [];
  return Array.from(workers(s))
    .filter(([, worker]) => worker.ready)
    .map(([key]) => key);
}
