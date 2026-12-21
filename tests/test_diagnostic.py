import stat
import uuid

import pytest

from backend.domain.diagnostic import Diagnostic
from backend.market_data import fixture as market


def test_idempotency():
    d = Diagnostic(str(uuid.uuid4()), "version", "cpu")
    d.validate("version")
    assert d.retry(("version", "cpu", 2, 3, 4)) == (2, 3, 4)
    with pytest.raises(ValueError, match="another request"):
        d.retry(("version", "gpu", 2, 3, 4))
    with pytest.raises(ValueError, match="version mismatch"):
        d.validate("different")


def test_file_identity(tmp_path):
    version = market.publish(tmp_path)
    target = tmp_path / "sample.parquet"
    try:
        assert len(market.load(tmp_path, version)) == 65536
        with pytest.raises(FileExistsError):
            market.publish(tmp_path)
        with pytest.raises(ValueError, match="integrity"):
            market.load(tmp_path, "invalid")
    finally:
        target.chmod(stat.S_IWRITE)
