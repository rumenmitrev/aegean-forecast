"""fetch(): retry/backoff behaviour with fake responses."""
import pytest
import requests

import aegean_forecast as af


class Resp:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code = status
        self._payload = payload if payload is not None else {"ok": True}
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def json(self):
        return self._payload


@pytest.fixture
def harness(monkeypatch):
    sleeps, calls, queue = [], [], []

    def fake_get(url, params=None, timeout=None):
        calls.append((url, params, timeout))
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(af.time, "sleep", lambda s: sleeps.append(s))
    return queue, calls, sleeps


def test_success_returns_json(harness):
    q, calls, sleeps = harness
    q.append(Resp(200, {"a": 1}))
    assert af.fetch("https://h.example/x", {"p": 1}) == {"a": 1}
    assert len(calls) == 1 and calls[0][1] == {"p": 1} and calls[0][2] == 60
    assert sleeps == []


def test_429_waits_retry_after_then_succeeds(harness):
    q, calls, sleeps = harness
    q += [Resp(429, headers={"Retry-After": "17"}), Resp(200, {"v": 2})]
    assert af.fetch("https://h.example/x", {}) == {"v": 2}
    assert sleeps == [17] and len(calls) == 2


def test_429_default_wait_60(harness):
    q, _, sleeps = harness
    q += [Resp(429), Resp(200)]
    af.fetch("https://h.example/x", {})
    assert sleeps == [60]


def test_429_on_last_attempt_raises(harness):
    q, calls, sleeps = harness
    q += [Resp(429), Resp(429), Resp(429)]
    with pytest.raises(requests.HTTPError):
        af.fetch("https://h.example/x", {})
    assert len(calls) == 3 and sleeps == [60, 60]


def test_timeout_retries_with_backoff(harness):
    q, calls, sleeps = harness
    q += [requests.Timeout(), requests.ConnectionError(), Resp(200, {"z": 1})]
    assert af.fetch("https://h.example/x", {}) == {"z": 1}
    assert sleeps == [5, 10] and len(calls) == 3


def test_gives_up_after_attempts_on_timeout(harness):
    q, calls, sleeps = harness
    q += [requests.Timeout(), requests.Timeout()]
    with pytest.raises(requests.Timeout):
        af.fetch("https://h.example/x", {}, attempts=2)
    assert len(calls) == 2 and sleeps == [5]


def test_5xx_retried_then_ok(harness):
    q, _, sleeps = harness
    q += [Resp(503), Resp(200, {"k": 1})]
    assert af.fetch("https://h.example/x", {}) == {"k": 1}
    assert sleeps == [5]


def test_5xx_on_last_attempt_raises(harness):
    q, calls, _ = harness
    q += [Resp(500), Resp(500), Resp(500)]
    with pytest.raises(requests.HTTPError):
        af.fetch("https://h.example/x", {})
    assert len(calls) == 3


def test_4xx_not_retried(harness):
    q, calls, sleeps = harness
    q += [Resp(404)]
    with pytest.raises(requests.HTTPError):
        af.fetch("https://h.example/x", {})
    assert len(calls) == 1 and sleeps == []
