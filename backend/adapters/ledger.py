"""Translate short PostgreSQL reads and insert-once writes into native receipts."""

import psycopg

from backend.adapters.runtime import connection
from backend.domain.diagnostic import Caller, Diagnostic, Receipt, Stored
from backend.domain.errors import CommitUncertain, StorageFailure, UpgradeRequired


def ready() -> bool:
    """Check access to the current receipt schema without reading a particular request."""
    try:
        with connection() as db:
            db.execute("SELECT input_ref,caller_scope,provider_id FROM diagnostics LIMIT 1")
        return True
    except psycopg.Error, OSError, KeyError, ValueError:
        return False


def _read(db, key: str) -> Stored | None:
    """Map the fixed projection inside the adapter using the caller's connection."""
    saved = db.execute(
        "SELECT dataset,executor,input_ref,row_count,checksum,worker_pid,caller_scope,provider_id "
        "FROM diagnostics WHERE submission_id=%s",
        (key,),
    ).fetchone()
    if saved is None:
        return None
    version, executor, reference, rows, checksum, pid, scope, owner = saved
    return Stored(
        Diagnostic(key, version, executor, reference),
        Receipt(rows, checksum, pid),
        Caller(scope, owner),
    )


def lookup(key: str) -> Stored | None:
    """Return the committed pair or None. Translate configuration and driver failures."""
    try:
        with connection() as db:
            return _read(db, key)
    except psycopg.errors.UndefinedColumn as exc:
        raise UpgradeRequired from exc
    except (psycopg.Error, OSError, KeyError, ValueError) as exc:
        raise StorageFailure from exc


def commit(candidate: Stored) -> Stored:
    """Insert a completed pair once, returning a concurrent winner without overwriting it.

    Raises:
        UpgradeRequired: The reference or caller binding columns are missing.
        StorageFailure: No insert was accepted or the conflicting row cannot be read.
        CommitUncertain: An inserted row may have committed before contact was lost.
    """
    request, receipt = candidate.request, candidate.receipt
    committing = False
    try:
        with connection() as db, db.transaction() as transaction:
            inserted = db.execute(
                "INSERT INTO diagnostics(submission_id,dataset,executor,input_ref,row_count,checksum,worker_pid,caller_scope,provider_id) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (submission_id) DO NOTHING",
                (
                    request.key,
                    request.dataset,
                    request.executor,
                    request.input_ref,
                    receipt.rows,
                    receipt.checksum,
                    receipt.pid,
                    candidate.caller.scope,
                    candidate.caller.provider_id,
                ),
            )
            if inserted.rowcount == 1:
                committing = True
                winner = candidate
            else:
                # A separate statement sees the concurrent winner under READ COMMITTED.
                existing = _read(db, request.key)
                if existing is None:
                    raise StorageFailure
                winner = existing

        # Psycopg can exit normally with FAILED on a disconnected connection.
        # Require both successful context exit and an explicit commit status.
        if transaction.status is not psycopg.Transaction.Status.COMMITTED:
            if committing:
                raise CommitUncertain
            raise StorageFailure
        return winner
    except psycopg.errors.UndefinedColumn as exc:
        raise UpgradeRequired from exc
    except (psycopg.Error, OSError, KeyError, ValueError) as exc:
        # A server-reported rejection is distinct from losing the COMMIT reply.
        rejected = isinstance(
            exc,
            (
                psycopg.IntegrityError,
                psycopg.errors.SerializationFailure,
                psycopg.errors.DeadlockDetected,
            ),
        )
        if committing and not rejected:
            raise CommitUncertain from exc
        raise StorageFailure from exc
