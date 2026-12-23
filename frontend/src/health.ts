type WorkerRecovery = {
  worker_type: string;
  reason: string;
  retry_after_seconds: number;
  available: boolean;
};

type Running = {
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
  catalogChoices?: string[];
  provider_enabled: boolean;
  provider_ready: boolean;
  provider_status: string;
  database_ready: boolean;
  features: string[];
  dataset: string;
};

export type Snapshot =
  | Running
  | { state: "new" | "starting" | "stopped"; reason: string | null }
  | {
      state: "failed" | "stale" | "recovering" | "unavailable" | "conflict";
      reason: string;
    };

export type Receipt = {
  submission_id: string;
  row_count: string;
  checksum: string;
  worker_pid: number;
};

function record(v: unknown): v is Record<string, unknown> {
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
    ["cpu", "gpu", "extension", "extension-gpu"].includes(v.worker_type) &&
    text(v.reason) &&
    uint32(v.retry_after_seconds) &&
    typeof v.available === "boolean"
  );
}

function running(v: unknown): v is Running {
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
    text(v.dataset) &&
    /^[0-9a-f]{64}$/.test(v.dataset)
  );
}

export function parseSnapshot(value: unknown): Snapshot {
  if (running(value)) return value;
  if (record(value)) {
    const { state, reason } = value;
    if (
      (state === "new" || state === "starting" || state === "stopped") &&
      (reason === null || text(reason))
    )
      return { state, reason };
    if (
      (state === "failed" ||
        state === "stale" ||
        state === "recovering" ||
        state === "unavailable" ||
        state === "conflict") &&
      text(reason)
    )
      return { state, reason };
  }
  throw new Error("Invalid backend status");
}

// Only the built-in controls have a known catalog binding in this client.
// Provider actions on legacy hosts still use their negotiated feature flags.
function supportedControl(
  item: Record<string, unknown>,
  req: Record<string, unknown>,
  snapshot: Running,
) {
  if (
    item.owner !== 1 ||
    item.available !== true ||
    item.accepts_input_ref !== false ||
    !text(item.label) ||
    req.cpu_slots !== 1 ||
    !uint32(req.memory_mib) ||
    req.memory_mib === 0
  )
    return false;
  switch (req.worker_type) {
    case "cpu":
      return req.gpu_slots === 0 && req.vram_mib === 0;
    case "gpu":
      return (
        snapshot.gpu_enabled &&
        req.gpu_slots === 1 &&
        uint32(req.vram_mib) &&
        req.vram_mib > 0
      );
    default:
      return false;
  }
}

// Keep the original snapshot validator as the 0.2.1 compatibility check.
// An advertised catalog replaces the legacy recovery projection, even if empty.
export function parseRuntimeSnapshot(value: unknown): Snapshot {
  const snapshot = parseSnapshot(value);
  if (snapshot.state !== "running" || !record(value)) return snapshot;
  const catalog = value.worker_catalog;
  if (catalog == null) return { ...snapshot, catalogChoices: undefined };
  if (!record(catalog) || !Array.isArray(catalog.types))
    throw new Error("Invalid worker catalog");

  const seen = new Set<string>();
  const catalogChoices: string[] = [];
  const entries: WorkerRecovery[] = [];
  for (const item of catalog.types) {
    if (!record(item) || !record(item.requirements))
      throw new Error("Invalid worker requirements");
    const key = item.requirements.worker_type;
    if (!text(key) || seen.has(key) || typeof item.available !== "boolean")
      throw new Error("Invalid worker entry");
    seen.add(key);
    if (supportedControl(item, item.requirements, snapshot))
      catalogChoices.push(key);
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
  return { ...snapshot, worker_recovery: entries, catalogChoices };
}

function uint64(v: unknown): v is string {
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

export function executors(s: Snapshot) {
  if (s.state !== "running" || !s.database_ready) return [];
  const choices: string[] = [];
  if (s.cpu_pids.length) choices.push("cpu");
  if (s.gpu_pid) choices.push("gpu");
  if (s.provider_ready && s.features.includes("extension"))
    choices.push("extension");
  if (s.provider_ready && s.gpu_enabled && s.features.includes("extension-gpu"))
    choices.push("extension-gpu");
  return choices.filter(
    (type) =>
      (s.catalogChoices === undefined || s.catalogChoices.includes(type)) &&
      !s.worker_recovery.some((w) => w.worker_type === type && !w.available),
  );
}
