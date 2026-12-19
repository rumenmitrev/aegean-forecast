import os
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def no_sleep_no_net(monkeypatch):
    """Safety net: never really sleep, never really hit the network."""
    import time
    import requests
    monkeypatch.setattr(time, "sleep", lambda s: None)

    def _boom(*a, **k):
        raise AssertionError("unexpected network call in a unit test")
    monkeypatch.setattr(requests, "get", _boom)
    monkeypatch.setattr(requests, "post", _boom)
