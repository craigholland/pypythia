# Moving a synthetic 0.3.0 installation

Use disposable synthetic installations only. Keep the original checkout and a
matched independent backup. The commands below change the database login
on the **source** at cutover. Never point them at an operator installation.

## Rehearse the move

1. Close the desktop, drain all requests and stop the old backend explicitly.
   Leave PostgreSQL running. Close other clients, publishers and maintenance
   tools until you decide which installation to keep. Use the same local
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

Keep the original selected if staging fails. Inspect incomplete roots and
stop any remaining disposable postmaster before trying new locations.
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
