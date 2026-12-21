"""Read and commit durable receipts. Computation never owns a connection."""

import psycopg

from ..domain.diagnostic import Diagnostic
from .runtime import connection


def ready() -> bool:
    try:
        with connection() as db:
            db.execute("SELECT input_ref FROM diagnostics LIMIT 1")
        return True
    except psycopg.Error:
        return False


def _read(db, request: Diagnostic):
    saved = db.execute(
        "SELECT dataset,executor,input_ref,row_count,checksum,worker_pid "
        "FROM diagnostics WHERE submission_id=%s",
        (request.key,),
    ).fetchone()
    return request.retry(saved) if saved is not None else None


def lookup(request: Diagnostic):
    with connection() as db:
        return _read(db, request)


def commit(request: Diagnostic, result):
    with connection() as db, db.transaction():
        inserted = db.execute(
            "INSERT INTO diagnostics(submission_id,dataset,executor,input_ref,row_count,checksum,worker_pid) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (submission_id) DO NOTHING",
            (request.key, request.dataset, request.executor, request.input_ref, *result),
        )
        if inserted.rowcount:
            return result
        # A new statement sees the concurrent winner under READ COMMITTED.
        winner = _read(db, request)
        if winner is None:
            raise RuntimeError("Receipt unavailable. Retry the saved request.")
        return winner


def submit(request: Diagnostic, active: str, compute):
    saved = lookup(request)
    if saved is not None:
        return saved
    request.require_active(active)
    result = compute(request)
    return commit(request, result)
