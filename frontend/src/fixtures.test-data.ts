import type { Snapshot, Receipt } from "./health";

export const running = {
  state: "running",
  contract_major: 1,
  backend_pid: 101,
  supervisor_pid: 102,
  launch: "a".repeat(32),
  cpu_pids: [12],
  gpu_pid: 7,
  gpu_configured: true,
  gpu_enabled: true,
  worker_recovery: [],
  provider_enabled: false,
  provider_status: "disabled",
  provider_ready: false,
  features: ["diagnostic"],
  database_ready: true,
  dataset: "b".repeat(64),
} satisfies Snapshot;

export const receipt: Receipt = {
  submission_id: "12345678-1234-4321-8101-123456789abc",
  row_count: "9007199254740993",
  checksum: "18446744073709551615",
  worker_pid: 7,
};
