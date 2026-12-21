"""Do not inherit the operator's runtime in disposable tests."""

import pytest


@pytest.fixture(scope="session", autouse=True)
def isolate_runtime():
    with pytest.MonkeyPatch.context() as env:
        for variable in ("PYPYTHIA_HOME", "PYPYTHIA_RUNTIME"):
            env.delenv(variable, raising=False)
        yield
