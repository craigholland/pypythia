"""Pure scheduling and reference calculation. No RPC, Windows or storage imports."""


def select_task(ready, last, kind):
    # One cyclic pass across active experiments for each free worker.
    ids = [r for r in ready if (r[2] == "gpu") == (kind == "gpu")]
    if not ids:
        return
    if last:
        for index, item in enumerate(ids):
            if item[0] == last:
                return ids[(index + 1) % len(ids)]
    return ids[0]


def score(x, n, work, xp):
    # Range is bounded below 2**53 even at maximum work; exact float64 integer arithmetic.
    start = (n % 16) * 65536
    block = x[start : start + 65536]
    v = block.copy()
    for i in range(work):
        v = (v * 17 + block + (i + n) % 31) % 100003
    return int(xp.sum(v, dtype=xp.float64).item())


def ranking(values):
    return sorted(values, key=lambda row: (-row[1], row[0]))
