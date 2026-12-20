export type Snapshot = {
  state: string;
  reason?: string;
  contract_major?: number;
  backend_pid?: number;
  cpu_pids?: number[];
  gpu_pid?: number;
  gpu_configured?: boolean;
  provider_ready?: boolean;
  provider_status?: string;
  database_ready?: boolean;
  features?: string[];
  dataset?: string;
};
export function executors(s: Snapshot) {
  if (s.state !== "running" || !s.database_ready) return [];
  const choices = ["cpu"];
  if (s.gpu_pid) choices.push("gpu");
  if (s.provider_ready && s.features?.includes("extension"))
    choices.push("extension");
  if (s.provider_ready && s.gpu_pid && s.features?.includes("extension-gpu"))
    choices.push("extension-gpu");
  return choices;
}
