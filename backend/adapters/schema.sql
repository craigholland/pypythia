-- Diagnostics only. Financial results and execution state have separate future schemas.
CREATE TABLE diagnostics (
    submission_id uuid PRIMARY KEY,
    dataset text NOT NULL,
    executor text NOT NULL,
    row_count bigint NOT NULL,
    checksum bigint NOT NULL,
    worker_pid integer NOT NULL,
    committed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
