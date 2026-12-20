"""One backend instance owns assignments. The durable ledger is authoritative."""

from common import connection
from research import ranking


class Store:
    def __init__(self):
        self.db = connection()
        self.sql = self.db.execute
        with self.db.transaction():
            count = self.sql(
                "UPDATE batches SET owner=NULL WHERE result IS NULL AND owner IS NOT NULL"
            ).rowcount
            self.log("reconcile", str(count))
            self.recovered = count

    def log(self, event, detail):
        self.sql("INSERT INTO history(event,details) VALUES(%s,%s)", (event, detail))

    def submit(self, ident, total, work, mode):
        with self.db.transaction():
            new = self.sql(
                "INSERT INTO runs(id,total,work,mode) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (ident, total, work, mode),
            ).rowcount
            if new:
                self.sql(
                    "INSERT INTO batches(run_id,n) SELECT %s,generate_series(0,%s)",
                    (ident, total - 1),
                )
                self.log("accepted", ident)
            elif self.sql("SELECT total,work,mode FROM runs WHERE id=%s", (ident,)).fetchone() != (
                total,
                work,
                mode,
            ):
                raise ValueError("ID already bound to different inputs")
        return bool(new)

    def state(self, ident, state):
        if not self.sql(
            """UPDATE runs SET state=%s WHERE id=%s
               AND state IN ('active','paused')""",
            (state, ident),
        ).rowcount:
            raise ValueError("no controllable experiment")
        self.log(state, ident)

    def next_for_each(self):
        return self.sql("""SELECT r.id,min(b.n),r.mode,r.work FROM runs r JOIN batches b ON r.id=b.run_id
            WHERE r.state='active' AND b.owner IS NULL AND b.result IS NULL
            GROUP BY r.id ORDER BY r.created,r.id""").fetchall()

    def assign(self, ident, n, pid):
        self.sql(
            "UPDATE batches SET owner=%s,attempts=attempts+1 WHERE run_id=%s AND n=%s",
            (pid, ident, n),
        )

    def lost(self, ident, n):
        with self.db.transaction():
            row = self.sql(
                """UPDATE batches SET failures=failures+1,owner=NULL
                WHERE run_id=%s AND n=%s AND result IS NULL RETURNING failures""",
                (ident, n),
            ).fetchone()
            if row and row[0] >= 2:
                self.sql("UPDATE runs SET state='failed' WHERE id=%s AND state='active'", (ident,))
                self.log("quarantine", f"{ident}/{n} failed twice. Inspect worker logs.")

    def finish(self, ident, n, result, pid, interrupt):
        with self.db.transaction():
            rows = self.sql(
                """UPDATE batches SET result=%s,owner=NULL,committed=clock_timestamp()
                WHERE run_id=%s AND n=%s AND owner=%s AND result IS NULL""",
                (result, ident, n, pid),
            ).rowcount
            interrupt("in-transaction", ident)
            if rows:
                self.sql(
                    """UPDATE runs SET state='done' WHERE id=%s AND state IN ('active','paused')
                    AND NOT EXISTS(SELECT 1 FROM batches WHERE run_id=%s AND result IS NULL)""",
                    (ident, ident),
                )
        return rows

    def snapshot(self, ident):
        rows = self.sql(
            """SELECT r.id,r.state,r.total,count(b.result),sum(b.attempts)::int,
                    coalesce(sum(b.result)::bigint,0)
                    FROM runs r JOIN batches b ON r.id=b.run_id WHERE r.id=%s OR %s=''
                    GROUP BY r.id ORDER BY r.created DESC LIMIT 8""",
            (ident, ident),
        ).fetchall()
        result = [
            {"id": i, "state": s, "total": t, "done": n, "attempts": a, "score": v}
            for i, s, t, n, a, v in rows
        ]
        if ident and result and result[0]["state"] == "done":
            result[0]["ranking"] = ranking(
                self.sql("SELECT n,result FROM batches WHERE run_id=%s", (ident,)).fetchall()
            )
        return result
