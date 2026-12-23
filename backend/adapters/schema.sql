-- Diagnostics only. Financial results and execution state have separate future schemas.
CREATE TABLE diagnostics (
    submission_id uuid PRIMARY KEY,
    dataset text NOT NULL,
    executor text NOT NULL,
    input_ref bytea NOT NULL DEFAULT '',
    caller_scope text NOT NULL,
    provider_id text,
    row_count bigint NOT NULL,
    checksum bigint NOT NULL,
    worker_pid integer NOT NULL,
    committed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
