import pytest

from agent import tools


@pytest.fixture(autouse=True)
def namespace_access(request, monkeypatch):
    """Allow every namespace in unit tests, which have no cluster to ask."""
    if "cluster" not in request.keywords:
        monkeypatch.setattr(tools, "may_read", lambda *permission: True)
