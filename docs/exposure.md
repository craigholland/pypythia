# Permanent exposure history

Only refusals and openings go into this record. It is independent of the
rotating runtime journal. No operation here reads market files or grants
access to protected data. Opening tests use synthetic intervals exclusively.

## What an outcome means

The backend determines the outcome before calling `Exposure.record`. Give
each attempt a UUID and retain the original metadata through retries,
including the observation time. Supply a bounded caller identity, instrument,
dataset version, split revision and half-open UTC interval. Times are signed
Unix microseconds. Never include prices, chart content, paths or secrets.

| Outcome | Required action |
| --- | --- |
| Permitted development, price-free survey, import or integrity check | Skip permanent storage entirely, even during an outage. Keep ordinary manifests separate. |
| Protected, validation, unknown or mixed read | Deny. Commit a refusal to local PostgreSQL. If the write fails, report `REFUSAL_FAILED` and continue to deny. A proven refusal leaves eligibility unchanged. |
| Manual, accidental or uncertain exposure | Treat the affected interval as opened immediately. Record the observation and reconcile partial copies. |
| Simulated evaluation | Require `OPENED` after both durable writes. No real evaluation is available. |

A single opening consumes every overlapping interval in the shared EURGBP,
EURUSD, USDJPY and USDCHF group across versions, imports and split revisions.
Adjacent endpoints do not overlap. `AccessHistory.opened` only reports known
openings. A negative answer from one copy cannot establish blindness.

## Enroll and check a disposable installation

Upgrade existing installations with the backend stopped as described in
[migrations](migrations.md). Keep PostgreSQL running. Set `$backupRoot` to an
existing, dedicated parent on an independently verified local NTFS disk.
Use a direct drive-letter path outside Git. Reserve `Exposure` under it for
permanent history and keep replaceable backup sets in a separate sibling.
Never select a rotating set as the parent.

```powershell
uv run --locked --offline python -m backend.database enroll-exposure --backup-root $backupRoot
uv run --locked --offline python -m backend.database sync-exposure
```

Enrollment creates a new protected directory and binds the stream to the
runtime, disk and volume. The Windows probe rejects ambiguous mappings,
unsupported storage, aliases and a physical disk shared with any installation
root. A second partition on the same disk fails. Use sync for subsequent
checks. If enrollment stops partway, preserve all existing evidence, check the
binding in settings and investigate before retrying. Never delete, replace
or re-enroll a missing history to clear an error.

The backend retries at startup and every minute on a separate thread.
Availability changes appear in the local runtime log. Failures never turn
denials into grants. Committed PostgreSQL rows are the durable pending queue.
A returning disk receives missing IDs once. Identical retries succeed and
conflicting metadata stops reconciliation. If the local write fails during an
opening, the independent copy is attempted and the result is unconfirmed.
Keep the original report until both copies confirm it. If both stores fail,
the process can retry from memory only while it remains alive. After loss of
evidence, record the entire potentially affected range as uncertain.

## Backup and restore contract

1. Capture the immutable events and latest verified sequence and digest from
   the same PostgreSQL snapshot. Retain the mirror binding with the settings.
   The application role can select and insert only. The original independent
   `Exposure/history.sqlite3` must survive backup rotation and restore.
2. Keep the restored runtime stopped under the maintenance locks. Verify the
   database and binding. The independent file uses a sequence of canonical
   JSON event arrays, a SHA-256 chain seeded by the stream and volume, and a
   transactionally updated tip. This detects accidental damage. It cannot
   establish non-exposure after the loss of both copies or deliberate rewriting
   by the account that controls them.
3. Call `Exposure.restore` with stable uncertainty events covering all dates at
   risk. Supply a survivor only if it is the complete latest source history,
   including pending records. With only an old snapshot, pass `None`. The
   service marks the affected intervals opened even if the mirror looks intact.
   Never substitute an older snapshot for a survivor.
4. Verify both the saved and surviving prefixes against one independent
   transaction before advancing either. Merge by UUID in both directions and commit the
   recovered records and checkpoint together. Keep activation blocked on
   missing, damaged, conflicting or unconfirmed evidence. Preserve both copies
   and retry with the same identities. A successful sync alone does not prove
   a restored snapshot was complete.

## Reproduce refusal replay and recovery

Use the [disposable recovery checks](backup.md#disposable-recovery-checks)
for the full procedure. For the two-disk fixture alone, use the same setup
and cleanup and select this test in the PowerShell `try` block.

```powershell
& $python -m pytest -v -rs tests/test_live_backup.py::test_separate_physical_disk
```

Require one pass and no skips. The fixture owns its own temporary installation
and stream. It takes a snapshot at sequence 1 and simulates an unavailable
disk probe while a second refusal commits locally. Development stays outside
the permanent record. Reconnection advances the stream to 2. Replaying that
refusal and adding a simulated opening advance it to 3. Restoring the old set
without the source adds one uncertain interval at 4. Both opening intervals
remain consumed and the refusal alone leaves its dates unchanged. No market
read or chart UI is involved.
