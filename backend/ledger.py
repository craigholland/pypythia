"""Serialize diagnostic acceptance per submission key. No scheduling or retry policy."""

from .research import Diagnostic
from .runtime import connection


def submit(request: Diagnostic, compute):
    with connection() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (request.key,))
        saved = db.execute(
            "SELECT dataset,executor,row_count,checksum,worker_pid FROM diagnostics WHERE submission_id=%s",
            (request.key,),
        ).fetchone()
        if saved is not None:
            return request.retry(saved)
        result = compute(request.executor)
        db.execute(
            "INSERT INTO diagnostics(submission_id,dataset,executor,row_count,checksum,worker_pid) VALUES(%s,%s,%s,%s,%s,%s)",
            (request.key, request.dataset, request.executor, *result),
        )
        return result
