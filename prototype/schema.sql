CREATE TABLE runs(
 id text PRIMARY KEY, total int NOT NULL, work int NOT NULL, mode text NOT NULL,
 state text NOT NULL DEFAULT 'active', created timestamptz DEFAULT clock_timestamp(),
 dataset text NOT NULL DEFAULT 'quotes-1.parquet'
);
CREATE TABLE batches(
 run_id text REFERENCES runs, n int, result bigint, owner int,
 attempts int NOT NULL DEFAULT 0, failures int NOT NULL DEFAULT 0,
 committed timestamptz, PRIMARY KEY(run_id,n)
);
CREATE TABLE history(at timestamptz DEFAULT clock_timestamp(), event text, details text);
