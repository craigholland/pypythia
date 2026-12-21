import subprocess as sp

import pytest
import test_live


@pytest.mark.parametrize("corrupt", [True, False])
def test_independent_cleanup_failures(tmp_path, monkeypatch, corrupt):
    monkeypatch.delenv("PYPYTHIA_HOME", raising=False)
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path))
    (tmp_path / "State").mkdir()
    (tmp_path / "State/state.json").write_text("{" if corrupt else '{"state":"running"}')
    (tmp_path / "pg/Data").mkdir(parents=True)
    (tmp_path / "pg/Data/postmaster.pid").touch()
    attempts = []

    def fail_backend(action):
        attempts.append(action)
        raise RuntimeError("backend failed")

    def fail_database(args, **kwargs):
        attempts.append(args)
        raise sp.TimeoutExpired(args, 30)

    monkeypatch.setattr(test_live, "cli", fail_backend)
    monkeypatch.setattr(sp, "run", fail_database)
    with pytest.raises(ExceptionGroup) as caught:
        try:
            raise AssertionError("original failure")
        finally:
            test_live.cleanup(tmp_path, ["test-db"], tmp_path / "pg")
    assert attempts == ([] if corrupt else ["stop"]) + [["test-db", "stop"]]
    assert len(caught.value.exceptions) == 2
    assert isinstance(caught.value.__context__, AssertionError)


def test_wrong_home_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("PYPYTHIA_HOME", raising=False)
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path))
    with pytest.raises(RuntimeError, match="outside"):
        test_live.cleanup(tmp_path / "different", ["test-db"])
