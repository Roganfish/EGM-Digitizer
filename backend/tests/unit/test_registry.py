"""Job expiry and server-wide caps, with processing switched off and a clock under test control."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from app.services.records import JobNotFoundError, JobNotReadyError, ServerBusyError, UploadPayload
from app.services.registry import JobRegistry

A, B = "session-aaaa", "session-bbbb"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


def make(clock, **limits) -> JobRegistry:
    registry = JobRegistry(clock=clock, **{"ttl_seconds": 100, **limits})
    registry._executor = Mock()  # submitted jobs stay queued until a test finishes them
    return registry


def submit(registry, client=A, size=10, address="") -> str:
    return registry.submit(client, (UploadPayload("egm.png", b"x" * size),), (), address).id


def finish(registry, job_id) -> str:
    registry._update(job_id, status="completed")
    return job_id


def test_finished_job_expires_after_the_time_to_live(clock):
    registry = make(clock)
    job = finish(registry, submit(registry))
    clock.now = 101
    assert registry.list(A).jobs == []
    with pytest.raises(JobNotFoundError):
        registry.get(A, job)


def test_using_a_job_restarts_its_time_to_live(clock):
    registry = make(clock)
    job = finish(registry, submit(registry))
    for clock.now in (90, 180, 270):
        assert registry.get(A, job).id == job
    clock.now = 371
    with pytest.raises(JobNotFoundError):
        registry.get(A, job)


def test_listing_history_or_another_sessions_request_does_not_keep_a_job_alive(clock):
    registry = make(clock)
    job = finish(registry, submit(registry))
    clock.now = 90
    registry.list(A)
    with pytest.raises(JobNotFoundError):
        registry.get(B, job)
    clock.now = 101
    assert registry.list(A).jobs == []


def test_time_to_live_counts_from_completion(clock):
    registry = make(clock)
    job = submit(registry)
    clock.now = 500
    registry.purge_expired()
    finish(registry, job)  # a long job is not expired while it runs, nor right after
    clock.now = 599
    registry.purge_expired()
    assert len(registry.list(A).jobs) == 1


def test_too_many_running_jobs_are_refused(clock):
    registry = make(clock, max_active_jobs=2)
    first = submit(registry)
    submit(registry, B)
    with pytest.raises(ServerBusyError):
        submit(registry, "session-cccc")
    finish(registry, first)
    submit(registry, "session-cccc")


def test_one_address_cannot_take_every_slot_with_new_sessions(clock):
    registry = make(clock, max_active_per_address=2)
    first = submit(registry, A, address="10.0.0.1")
    submit(registry, B, address="10.0.0.1")
    with pytest.raises(ServerBusyError, match="your network"):
        submit(registry, "session-cccc", address="10.0.0.1")
    submit(registry, "session-dddd", address="10.0.0.2")
    finish(registry, first)
    submit(registry, "session-cccc", address="10.0.0.1")


def test_running_jobs_may_not_exceed_the_byte_cap(clock):
    registry = make(clock, max_stored_bytes=100)
    submit(registry, size=60)
    with pytest.raises(ServerBusyError):
        submit(registry, B, size=60)


def test_job_cap_evicts_the_least_recently_used_finished_job(clock):
    registry = make(clock, max_stored_jobs=2)
    first = finish(registry, submit(registry))
    clock.now = 1
    second = finish(registry, submit(registry, B))
    clock.now = 2
    registry.get(A, first)  # now `second` is the older one
    clock.now = 3
    submit(registry)
    assert registry.get(A, first).id == first
    with pytest.raises(JobNotFoundError):
        registry.get(B, second)


def test_byte_cap_evicts_finished_jobs_but_never_running_ones(clock):
    registry = make(clock, max_stored_bytes=100)
    old = finish(registry, submit(registry, size=50))
    running = submit(registry, size=40)
    submit(registry, B, size=40)
    with pytest.raises(JobNotFoundError):
        registry.get(A, old)
    assert registry.get(A, running).status == "queued"


def test_running_job_cannot_be_deleted(clock):
    registry = make(clock)
    with pytest.raises(JobNotReadyError):
        registry.delete(A, submit(registry))


def test_each_session_keeps_twenty_finished_jobs(clock):
    registry = make(clock, max_stored_jobs=1000)
    for _ in range(25):
        finish(registry, submit(registry))
    submit(registry)
    assert len(registry.list(A).jobs) <= 21


def test_unexpected_failure_still_finishes_the_job_without_logging_file_names(clock, monkeypatch, caplog):
    registry = make(clock)
    job = submit(registry)

    def explode(*_args):
        raise KeyError("Jane_Doe_report.pdf")

    monkeypatch.setattr("app.services.registry.analyze_document", explode)
    monkeypatch.setattr(registry, "_ocr_engine", lambda: None)
    registry._process(job)
    summary = registry.get(A, job)
    assert summary.status == "failed"
    assert summary.errors == ["egm.png: the file could not be processed."]
    assert "KeyError" in caplog.text and "Jane_Doe" not in caplog.text


def test_failure_outside_any_one_file_also_finishes_the_job(clock, monkeypatch):
    registry = make(clock)
    job = submit(registry)

    def explode(*_args):
        raise KeyError("boom")

    monkeypatch.setattr("app.services.registry._page_total", explode)
    registry._process(job)
    assert registry.get(A, job).status == "failed"


def test_limits_must_be_positive(monkeypatch):
    from app.core import config

    monkeypatch.setenv("MAX_ACTIVE_JOBS", "0")
    with pytest.raises(ValueError):
        config._positive("MAX_ACTIVE_JOBS", 8)
