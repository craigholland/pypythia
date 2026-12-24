# Backup and restore on Windows

Use this procedure for an isolated synthetic installation on the current
schema. Keep the same Windows profile, application revision and PostgreSQL
major version. Set `$python` and `$cli` as in the [setup guide](../README.md),
point `PYPYTHIA_PGBIN` at the installed binaries and use absolute paths
outside Git. The [initial migration](migrations.md) is a separate operation.

The stopped snapshot includes all registered [market versions](market-publication.md)
and their verified files. An unregistered directory or unfinished stage is
outside the catalog and stays out of the backup. A missing or altered
registered file blocks backup and restore.

## Take a stopped snapshot

Close the desktop and all other clients and drain submissions. Leave
PostgreSQL running. Set `$sourceRuntime` to the source runtime's absolute
path, then select it and check its state.

```powershell
Remove-Item Env:PYPYTHIA_HOME -ErrorAction SilentlyContinue
$env:PYPYTHIA_RUNTIME = $sourceRuntime
& $cli status
if ($LASTEXITCODE) { throw 'Inspect the source before proceeding' }
```

1. If the backend is running, run `& $cli stop` once and require success.
   If it is already stopped, skip the stop command. Investigate any other
   state before proceeding. Confirm `& $cli status` reports `stopped`.
2. Use a dedicated `$backupRoot` on an independent NTFS disk. Follow the
   [exposure runbook](exposure.md) for one-time enrollment. Keep the permanent
   `Exposure` directory separate from all replaceable sets. Do not enroll a
   second stream when the original is offline.
3. In the same shell, confirm the stopped state again and capture one set.
   Do not change settings, publish files or launch another client during
   capture. Keep the printed ID and the matching application revision.

```powershell
$status = & $cli status
if ($LASTEXITCODE -or ($status | ConvertFrom-Json -ErrorAction Stop).state -cne 'stopped') {
    throw 'Confirm stopped state before backup'
}
& $python -m backend.database sync-exposure
if ($LASTEXITCODE) { throw 'Resolve the independent record first' }
$setId = & $python -m backend.database backup
if ($LASTEXITCODE) { throw 'No verified backup published' }
$setId
```

The command holds the lifecycle and publication locks, reconciles the
independent stream, then locks the application tables against writes. It
copies every published Parquet file and manifest, the active selection,
saved requests, stopped journal and pending history. It streams the
diagnostic ledger, exposure events and verified checkpoints using PostgreSQL
binary COPY. The build supplies the exact schema and validates the migration
history. Unknown tables or columns block this format.

Only a complete verified directory becomes `Sets/<id>`. Never promote or
restore a `.partial-` directory. Keep the original after failures. Each set
has a Windows access list for the owning user and Local System. Credentials,
settings, request classifications, the stopped state and the file inventory
are sealed with [Windows Data Protection](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata).
The database and dataset files have access controls and integrity checks,
but their contents are not encrypted by this tool. Keep the disk protected.
Recovery assumes the original user profile on the original PC remains usable.
A lost profile or compromised user account is outside this procedure.

## Recover without the source

1. Isolate the source. Stop its backend and PostgreSQL if still available,
   then keep it offline. Never operate two writers with the same identity.
   Preserve newer media for reconciliation. A snapshot cannot reconstruct
   research receipts or requests first created after it was taken.
2. Use three new or empty, disjoint directories on storage separate from the
   backup disk. Set `$newRuntime`, `$newPg` and `$newDatasets`. Keep the
   enrolled volume, backup parent and independent file in their original
   location. Select the verified `$setId` explicitly.
3. Identify **all** potentially exposed time ranges since the backup. The
   example below uses a synthetic half-open range in UTC Unix microseconds.
   Replace it with the full affected ranges, repeating `--at-risk-us START END`
   as necessary. If the lost tail cannot be bounded, cover the entire potentially
   protected period. A gap in knowledge must never renew blind eligibility.

```powershell
$env:PYPYTHIA_RUNTIME = $newRuntime
& $python -m backend.database restore --backup-root $backupRoot --set $setId `
    --postgresql $newPg --datasets $newDatasets --at-risk-us 600 700
if ($LASTEXITCODE) { throw 'Keep this target offline and inspect recovery' }
& $cli status
```

The restore verifies the seal, complete file inventory and volume before
initializing. A new loopback cluster receives fresh ports and cluster ID.
The runtime ID, owner bindings, selected credentials and settings survive.
The restore recreates tables from installed code and verifies bytes, manifests,
request identity, ownership and receipt contents. It rechecks the staged
installation after reconciliation and before enabling login. If database
startup loses its acknowledgment, cleanup checks the new cluster marker
and attempts to stop only that cluster. Read the entire error. A cleanup
warning means the application login, setup phase or PostgreSQL shutdown
could not be confirmed. Keep that target isolated, verify its cluster
identity and investigate before retrying. Never start it to test the login.
External executables named by configuration must be available separately.
Old process handles, PIDs, locks, readiness, launch and restart intents are
excluded. Historical receipt and journal fields remain historical.

The saved checkpoint must match the independent stream. Recovery merges
newer refusals and openings by UUID and records the declared uncertainty
intervals for the entire instrument group. Their identities derive from the
set and interval. Retrying the same recovery cannot duplicate them. The
snapshot time identifies the beginning of the uncertain history.

If media are missing, verification fails or acknowledgment is interrupted,
do not start the failed target. Inspect both histories, reconnect the original
disk and retry the same set and intervals into **new empty roots**. Never
reset the independent stream. If a write may have succeeded, preserve both
copies. Do not automatically revert to an earlier writer after new work.

## Verify before use

The restored backend must report stopped. PostgreSQL remains up on success.
Compare the reported committed and pending counts with the source. Check
the active version and a known saved receipt after explicitly starting the
backend. The selected certificate follows the normal renewal path.

```powershell
& $cli start
& $cli receipt saved
& $cli receipt pending
```

Replace the example names with saved request names. For pending work,
expect exit code 1 with `No committed receipt for this request`. Treat any
other error as unresolved. Investigate any newer surviving ledger first.
Only then explicitly retry the original name and executor on its original
dataset. Nothing is dispatched by restore. Stop the test backend and its
database after the rehearsal.

### Disposable recovery checks

Use fresh temporary storage on the runtime disk, the built clients and the
approved test database binaries. Set `PYPYTHIA_LEGACY_ROOT` as described in
the [release comparison](migrations.md#reproduce-the-release-comparison).
Use a fresh shell with no runtime selected. Set the test parent only for
these checks. The physical test creates and removes a unique child there,
takes an old snapshot, records later events and makes the disposable source
unavailable before recovery. It uses no existing installation or stream.

```powershell
$env:PYPYTHIA_TEST_BACKUP_PARENT = $backupRoot
$env:PYPYTHIA_LIVE = '1'
try {
    & $python -m pytest -q -rs tests/test_live_backup.py tests/test_live_migration.py `
        tests/test_live_renewal.py tests/test_live_exposure.py tests/test_migrations.py `
        tests/test_backup.py tests/test_exposure.py
    if ($LASTEXITCODE) { throw 'Investigate the failed recovery check' }
} finally {
    Remove-Item Env:PYPYTHIA_TEST_BACKUP_PARENT, Env:PYPYTHIA_LIVE
}
```

Require zero skips. The renewal test advances only the test supervisor's
clock and checks the old pin and invalid token separately. Exposure tests
use synthetic events and simulate a missing mirror and refusal replay.
Never change the Windows clock or disconnect a physical disk. Record the
results separately from the operator rehearsal, including any manual
interventions and cleanup.
