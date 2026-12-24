"""Apply the ordered PostgreSQL schema and verify its history on every writer connection."""

import hashlib
from pathlib import Path

DATABASE = "research_v2"
APPLICATION = "pythia_app"

# Each entry is immutable after release. Add new entries at the end.
STEPS = (
    Path(__file__).with_name("schema.sql").read_text(encoding="utf8"),
    """
    ALTER TABLE diagnostics ADD COLUMN IF NOT EXISTS input_ref bytea NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS caller_scope text, ADD COLUMN IF NOT EXISTS provider_id text;
    UPDATE diagnostics SET caller_scope = CASE WHEN octet_length(input_ref)=0
        THEN 'desktop' ELSE 'unverified' END WHERE caller_scope IS NULL;
    ALTER TABLE diagnostics ALTER COLUMN caller_scope SET NOT NULL;
    """,
    Path(__file__).with_name("exposure.sql").read_text(encoding="utf8"),
    Path(__file__).with_name("market_catalog.sql").read_text(encoding="utf8"),
)


def history():
    """Bind consecutive versions to the exact normalized SQL shipped with this build."""
    return [(i, hashlib.sha256(step.encode()).hexdigest()) for i, step in enumerate(STEPS, 1)]


def version(db, *, current=False) -> int:
    """Reject gaps, substitutions and future history before any write or backup."""
    rows = db.execute("SELECT version, digest FROM schema_history ORDER BY version").fetchall()
    if rows != history()[: len(rows)] or (current and len(rows) != len(STEPS)):
        raise ValueError("Incompatible schema history. Check the installed build and backup.")
    return len(rows)


def apply(db):
    """Commit each change and its history together, resuming at the first missing step."""
    for number, digest in history()[version(db) :]:
        with db.transaction():
            db.execute(STEPS[number - 1])
            db.execute("INSERT INTO schema_history VALUES (%s, %s)", (number, digest))
    version(db, current=True)


def install(db):
    """Bootstrap a new empty database while the application login is disabled."""
    with db.transaction():
        db.execute("REVOKE ALL ON DATABASE research_v2 FROM PUBLIC")
        db.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        db.execute(
            "CREATE TABLE schema_history (version integer PRIMARY KEY, digest text NOT NULL)"
        )
        apply(db)
        db.execute("GRANT CONNECT ON DATABASE research_v2 TO pythia_app")
        db.execute("GRANT SELECT ON schema_history, diagnostics TO pythia_app")
        db.execute("GRANT INSERT ON diagnostics TO pythia_app")
