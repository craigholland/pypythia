"""Serialize diagnostic acceptance per submission key. No scheduling or retry policy."""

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


def submit(request: Diagnostic, active: str, compute):
    with connection() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (request.key,))
        saved = db.execute(
            "SELECT dataset,executor,input_ref,row_count,checksum,worker_pid FROM diagnostics WHERE submission_id=%s",
            (request.key,),
        ).fetchone()
        if saved is not None:
            return request.retry(saved)
        request.require_active(active)
        result = compute(request)
        db.execute(
            "INSERT INTO diagnostics(submission_id,dataset,executor,input_ref,row_count,checksum,worker_pid) VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (request.key, request.dataset, request.executor, request.input_ref, *result),
        )
        return result
