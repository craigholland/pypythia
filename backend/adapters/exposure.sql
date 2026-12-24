-- One common FX group. Instrument, version and split are evidence, never eligibility keys.
CREATE TABLE exposure_events (
    event_id uuid PRIMARY KEY CHECK (event_id <> '00000000-0000-0000-0000-000000000000'),
    caller text NOT NULL CHECK (octet_length(caller) BETWEEN 1 AND 128),
    instrument text NOT NULL CHECK (instrument IN ('EURGBP','EURUSD','USDJPY','USDCHF')),
    start_us bigint NOT NULL,
    end_us bigint NOT NULL CHECK (end_us > start_us),
    dataset_version text NOT NULL CHECK (octet_length(dataset_version) BETWEEN 1 AND 128),
    split_revision text NOT NULL CHECK (octet_length(split_revision) BETWEEN 1 AND 128),
    occurred_us bigint NOT NULL,
    decision text NOT NULL,
    reason text NOT NULL,
    CHECK ((decision = 'refused' AND reason IN ('protected','validation','unknown','mixed'))
        OR (decision = 'opened' AND reason IN ('evaluation','accidental','manual','uncertain')))
);

CREATE TABLE exposure_checkpoints (
    sequence bigint PRIMARY KEY CHECK (sequence >= 0),
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$')
);

REVOKE ALL ON exposure_events, exposure_checkpoints FROM PUBLIC;
GRANT SELECT, INSERT ON exposure_events, exposure_checkpoints TO pythia_app;
