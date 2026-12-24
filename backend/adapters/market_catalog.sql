-- Visibility is the single immutable row. Only maintenance can register one.
CREATE TABLE market_versions (
    version text PRIMARY KEY CHECK (version ~ '^[0-9a-f]{64}$'),
    instrument text NOT NULL CHECK (instrument IN ('EURGBP','EURUSD','USDJPY','USDCHF')),
    revision text NOT NULL CHECK (octet_length(revision) BETWEEN 1 AND 128),
    manifest bytea NOT NULL CHECK (octet_length(manifest) > 0)
);
REVOKE ALL ON market_versions FROM PUBLIC;
GRANT SELECT ON market_versions TO pythia_app;
