import type { ResourceSample } from "./health";
import type { Observation } from "./runtime";

export function services(s: Observation) {
  if (s.state !== "running")
    return { database: "Unavailable", provider: "Unavailable" };
  return {
    database: s.database_ready ? "Ready" : "Offline",
    provider: !s.provider_enabled
      ? "Disabled"
      : s.provider_ready
        ? "Ready"
        : s.provider_status === "disconnected"
          ? "Disconnected"
          : "Unavailable",
  };
}

// Round only the display. The exact decimal counters stay available in Diagnostics.
function bytes(value: string | null) {
  if (value === null) return "Unavailable";
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB"];
  const count = BigInt(value);
  let unit = 0,
    divisor = 1n;
  while (count >= divisor * 1024n) {
    divisor *= 1024n;
    unit++;
  }
  return (
    Number((count * 10n + divisor / 2n) / divisor) / 10 + " " + units[unit]
  );
}

function percent(value: number | null) {
  if (value === null) return "Unavailable";
  if (value > 0 && value < 0.1) return "<0.1%";
  return Math.round(value * 10) / 10 + "%";
}

export function reading(
  sample: ResourceSample | null | undefined,
  receivedAt: bigint,
) {
  if (!sample) return null;
  const {
    observed_at_unix_ms: time,
    memory_used_bytes: used,
    memory_limit_bytes: limit,
  } = sample;
  const age = receivedAt - BigInt(time);
  const stale = age > 3000n || age < 0n;
  const observed =
    BigInt(time) <= 8640000000000000n
      ? new Date(Number(time)).toISOString()
      : time + " ms";
  return {
    stale,
    observed,
    age:
      age < 0n
        ? "Clock mismatch"
        : (stale ? "Stale · " : "") +
          (age < 10000n ? age + " ms" : age / 1000n + " s") +
          " at receipt",
    load: percent(sample.utilization_percent),
    memory: bytes(used),
    capacity: bytes(limit),
    share:
      used !== null && limit !== null && limit !== "0"
        ? Number((BigInt(used) * 1000n) / BigInt(limit)) / 10
        : null,
  };
}
