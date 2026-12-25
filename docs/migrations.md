# Moving a synthetic 0.3.0 installation

Use disposable synthetic installations only. Keep the original checkout and a
matched independent backup. The commands below change the database login
on the **source** at cutover. Never point them at an operator installation.

## Preserve the stopped 0.3.0 source

The [current backup command](backup.md) requires the new schema. Before
staging, take a cold copy of this disposable installation. It contains
credentials in plain files. Use a new private directory on the separate
NTFS disk, outside `Sets` and `Exposure`. Restrict access to the owning
user and Local System **before** copying. Keep the copy offline.

1. In the 0.3.0 checkout, use its own Python and CLI with the original
   locator. Confirm the three paths under `roots` in `Config/settings.json`.
   Record the build, PostgreSQL version, selected dataset and a saved
   receipt locally. Keep all other clients, writers and tools closed.
2. Drain requests, run `& $cli stop` and confirm `& $cli status` reports
   stopped. Run `& $python -m backend.database stop`. Require success,
   no `Data/postmaster.pid` and a clean shutdown reported by the matching
   `pg_controldata -D <original-data-directory>`. Stop on any error.
3. Copy the **entire** runtime, PostgreSQL and dataset roots together,
   including hidden files and empty directories. Exclude installations with
   reparse points or external tablespaces. Preserve every hard-linked name
   as a separate copy. For this small fixture a current-user DPAPI-protected
   archive is suitable. Verify the destination permissions and read back
   the copy. Compare relative paths, file lengths and SHA-256 for every
   file against the still-stopped source. Keep the checks private.
   On any mismatch, preserve the original and repeat into a fresh directory.
4. Run `& $python -m backend.database start` on the **original** with
   0.3.0. Leave the backend stopped. Keep the original paths unchanged.
   The cold copy preserves absolute settings for investigation. Never
   start it in place, run two copies or replace a newer writer with it.

## Rehearse the move

1. Start with the verified cold copy offline and only the original PostgreSQL
   running. Keep the desktop, other clients, publishers and maintenance
   tools closed until you decide which installation to keep. Use the same local
   PostgreSQL binaries and the existing Windows account. Keep the old runtime
   path in `$source`. Set `PYPYTHIA_PGBIN` and use the new checkout's Python.
2. Choose three **absent**, absolute roots outside Git and outside all three
   old roots. Remove `PYPYTHIA_HOME` from this shell. With the destination
   selected, stage the copy.

   ```powershell
   $env:PYPYTHIA_RUNTIME = $newRuntime
   & $python -m backend.database stage --source $source --postgresql $newPg --datasets $newSets
   ```

3. Confirm the phase in `Config/settings.json` is `staged`. Inspect
   `State/migration.json` locally. Each named request in `snapshot.requests`
   has a matching desktop receipt or is pending under the original UUID.
   A mismatched owner or input stops migration. No work is dispatched.
4. Rehearse rollback with `& $python -m backend.database rollback`. This
   retires the staged copy with its login still disabled. Stop that copy's
   PostgreSQL with `& $python -m backend.database stop`. Select the original
   runtime in the old checkout, start it and verify a known receipt. Stop it
   again. Repeat staging with fresh destinations before testing cutover.
5. To commit the move, keep the **new** runtime selected and run
   `& $python -m backend.database cutover`. Both clusters must be running
   with both backends stopped. This rechecks the two inventories, disables
   the old application login and checks for lingering sessions before
   enabling the new login. A changed source requires a fresh stage.
6. Keep the old roots intact. Stop the old database with its original tools.
   Check provider commands and external paths, explicitly start the new
   backend and use `pythia receipt NAME` first. Retry only confirmed missing
   work with its original name, executor and dataset. Resolve any uncertainty
   before retrying. Never mint a replacement ID to clear an error.

The snapshot locks the supervisor, backend and catalog in order, checks
stop intent, verifies the cluster marker and live data directory, then
blocks receipt writes. The move streams every receipt including ownership,
timestamps and reference bytes. It checks all published synthetic manifests,
Parquet digests, named requests, active selection and the stopped SQLite
journal. Application preferences and external provider identity stay intact.
The original cluster ID seeds a stable runtime ID. The new cluster gets its
own ID. Cutover rechecks target settings and credentials. Pending supervisor
confirmations, including the last stop, replay by event ID at the next start.
The incomplete-history warning survives. An invalid or overfull queue requires
reconciliation on the source first. Only historical events retain old launch IDs.
Storage paths, ports, process state, locks, database credentials and TLS
material are rebuilt. Desktop profiles are separate. Old logs and staging
debris remain with the original. The 0.3.0 database has no exposure table.
Unexpected source tables or receipt columns stop the move to prevent loss.

## Recovery boundary

If staging fails before cutover, keep the original backend stopped.
Inspect the incomplete target and verify that its PostgreSQL instance
exited. If still running, confirm its cluster marker and data directory
before stopping just that target with its own runtime selected. If identity
is uncertain, stop the rehearsal and investigate. Retry from the original
into three fresh destinations. Never resume a partial directory.

### An interrupted 0.3.0 request

If staging reports `Inspect unfinished request files`, preserve the stopped
source including every temporary file. The old client writes `<uuid>.tmp`,
links it to `request-<name>.json`, then removes the temporary name. A client
interruption between the last two operations can leave both names.

1. With all clients closed and a verified cold copy, inspect the original
   `Requests` directory. Require two regular files, no reparse points, a
   link count of exactly two and a positive `os.path.samefile` check.
   Confirm the temporary stem equals the saved `submission_id` and verify
   the dataset, executor and file hashes against the preserved copy.
2. Only for that confirmed pair on the disposable source, unlink just the
   temporary name. Verify the named request still has the original bytes.
   Retain the cold copy. Retry staging in fresh roots and check the original
   request ID and classification before cutover. Never resubmit to fix a file.
3. For any other case, including a lone temporary file, leave everything
   intact and investigate against the original ledger. Never invent a name,
   discard an unmatched file or assume that an interrupted call did no work.

### Changing writers

Rollback is available only during `staged`. Once switching begins, assume
new writes are possible. The two databases cannot commit atomically.
If interrupted in `switching`, keep clients stopped and preserve both copies,
including requests, receipts, settings and any exposure records. Check both
login states, sessions, cluster identities and the recorded inventory.
Reconcile changes by ID in an isolated recovery copy, retaining the union
of exposure records. Verify the recovered copy before explicitly choosing
one writer. Never just re-enable the old login, replace directories, edit
phase markers or restore an older backup over a newer installation.

## Later compatible upgrades

Stop the backend and verify a matching independent backup. Leave the selected
PostgreSQL running. Run `& $python -m backend.database upgrade` in place.
On a current schema this is a no-op. Pending changes require a new protected
`State/pre-upgrade-*.dump` from `pg_dump`, a full decode by `pg_restore` and
a SHA-256 sidecar. This local database recovery copy supplements the separate
installation backup. Keep both with the matching software. No dataset archive
is copied during an in-place upgrade.

The application role can read history and read and insert receipts. Only
maintenance owns DDL. Each ordered change commits with its history entry.
Retry the same build after an interruption. Unknown versions, gaps and
changed steps fail closed. Restore into isolated storage for investigation
if validation fails. Preserve all newer results and exposure history.

We kept psycopg. It already supplies explicit PostgreSQL transactions,
binary COPY, typed parameters and error handling. SQLAlchemy Core could
centralize dialect and schema abstractions for several engines, but this
single-engine path still needs PostgreSQL locks, grants and backup tools.
Its ORM would add a mapping layer without shortening the migration or
changing recovery guarantees.

## Reproduce the release comparison

Build a separate clean checkout of 0.3.0 at
`9c1d88cc7c3209c7849576604a70137c676642ea` using its own locked environment,
binding generator and `cargo build --locked -p pythia`. Set
`PYPYTHIA_LEGACY_ROOT` to that checkout before the normal live checks.
Without it the historical executable test skips. The test runs the old
executable and its own backend against the upgraded roots, confirms the
database refusal and compares receipts, history and roles before and after.
Database access is separated by the new database name and restricted login.
A compatible client talking to a running new backend still uses that backend's
authorization rules.
