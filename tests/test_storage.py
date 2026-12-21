"""Root preflight and Windows access control, with no database process."""

import pytest

from backend.adapters.paths import Storage, runtime_root


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("PYPYTHIA_RUNTIME", raising=False)
    monkeypatch.setenv("PYPYTHIA_HOME", str(tmp_path))
    return tmp_path


def test_defaults_and_old_homes(home):
    roots = Storage.new(None, None)
    assert roots.directories() == (home / "Runtime", home / "PostgreSQL", home / "Datasets")
    assert Storage.configured({"roots": roots.settings()}) == roots
    (home / "settings.json").write_text("old")
    with pytest.raises(ValueError, match="Existing development home"):
        Storage.new(None, None)
    assert (home / "settings.json").read_text() == "old"


def test_unambiguous_runtime(home, monkeypatch):
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(home / "alt"))
    with pytest.raises(ValueError, match="exactly one"):
        runtime_root()
    monkeypatch.delenv("PYPYTHIA_HOME")
    monkeypatch.setenv("PYPYTHIA_RUNTIME", "relative")
    with pytest.raises(ValueError, match="absolute"):
        runtime_root()


@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("worktree", [False, True])
def test_git_rejected_before_creating_any_root(home, monkeypatch, index, worktree):
    repo = home / "checkout"
    repo.mkdir()
    marker = repo / ".git"
    if worktree:
        marker.write_text("gitdir: elsewhere")
    else:
        marker.mkdir()
    paths = [home / "run", home / "db", home / "datasets"]
    paths[index] = repo / "nested" / "root"
    monkeypatch.delenv("PYPYTHIA_HOME")
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(paths[0]))
    with pytest.raises(ValueError, match="outside Git"):
        Storage.new(paths[1], paths[2])
    assert set(home.iterdir()) == {repo}
    assert set(repo.iterdir()) == {marker}


@pytest.mark.parametrize("name", ["Runtime", "PostgreSQL", "Datasets"])
def test_never_adopt_existing_roots(home, name):
    existing = home / name
    existing.mkdir()
    (existing / "keep").write_text("original")
    with pytest.raises(ValueError, match="new storage root"):
        Storage.new(None, None)
    assert (existing / "keep").read_text() == "original"
    assert list(home.iterdir()) == [existing]


def test_overlap_rejected(home):
    with pytest.raises(ValueError, match="non-overlapping"):
        Storage.new(home / "Runtime" / "db", None)
    with pytest.raises(ValueError, match="non-overlapping"):
        Storage.new(home / "db", home / "DB")


def test_only_owner_and_system_can_access_credentials(home):
    import win32api
    import win32con
    import win32security as sec

    from backend.adapters.database import credentials, protect

    roots = Storage.new(None, None)
    roots.initialize(protect)
    credentials()
    user = sec.GetTokenInformation(
        sec.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY), sec.TokenUser
    )[0]
    expected = {sec.ConvertSidToStringSid(user), "S-1-5-18"}
    directory = roots.runtime / "Credentials"
    assert {p.name for p in directory.iterdir()} == {
        "tls.key",
        "tls.pem",
        "token",
        "provider.token",
        "admin.password",
        "db.password",
    }
    for path in [directory, *directory.iterdir()]:
        descriptor = sec.GetFileSecurity(str(path), sec.DACL_SECURITY_INFORMATION)
        acl = descriptor.GetSecurityDescriptorDacl()
        assert acl.GetAceCount() == 2
        assert {sec.ConvertSidToStringSid(acl.GetAce(i)[2]) for i in range(2)} == expected
