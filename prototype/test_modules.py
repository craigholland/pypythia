"""Run without PostgreSQL, server configuration, Windows helpers or the UI."""

import stat

import numpy as np
import pytest

from market import load, publish
from research import ranking, score, select_task


def test_selection_and_ties():
    available = [("a", 0, "cpu", 1), ("b", 0, "cpu", 1), ("g", 0, "gpu", 1)]
    assert select_task(available, "a", "cpu")[0] == "b"
    assert select_task(available, "b", "cpu")[0] == "a"
    assert select_task(available, "a", "gpu")[0] == "g"
    assert select_task(available[:2], None, "gpu") is None
    assert ranking([(1, 5), (0, 5), (2, 6)]) == [(2, 6), (0, 5), (1, 5)]


def test_simple_reference():
    data = np.ones(65536, dtype=np.int64)
    assert score(data, 0, 1, np) == 65536 * 18
    assert score(data, 0, 2, np) == 65536 * (18 * 17 + 2)
    assert data.sum() == 65536


def test_publication(tmp_path):
    temp = publish(tmp_path, 7, incomplete=True)
    assert temp.exists() and not list(tmp_path.glob("*.parquet"))
    temp.unlink()
    meta = publish(tmp_path, 7)
    path = tmp_path / "quotes-7.parquet"
    try:
        a = load(path)
        assert len(a) == meta["rows"] == 1048576 and np.array_equal(a, load(path))
        with pytest.raises(ValueError):
            a[0] = 1
    finally:
        path.chmod(stat.S_IWRITE)
