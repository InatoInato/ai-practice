from datetime import timedelta
from threading import Event

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MAX_INSTANCES
from apscheduler.schedulers.background import BackgroundScheduler

from ai_practice.ingestion import scheduler as scheduler_module


def create_test_scheduler(monkeypatch, ingest, listeners):
    monkeypatch.setattr(scheduler_module, "BlockingScheduler", BackgroundScheduler)
    monkeypatch.setattr(scheduler_module, "run_ingestion", ingest)
    scheduler = scheduler_module.create_scheduler()
    job = scheduler.get_job("product_ingestion")
    assert job.trigger.interval == timedelta(minutes=10)
    assert job.max_instances == 1
    job.reschedule("interval", seconds=0.05)
    for event_code, signal in listeners:
        scheduler.add_listener(lambda _event, signal=signal: signal.set(), event_code)
    return scheduler


def test_scheduler_recovers_from_failure_and_skips_overlapping_ticks(monkeypatch):
    failed, skipped, succeeded, release = Event(), Event(), Event(), Event()
    listeners = [(EVENT_JOB_ERROR, failed), (EVENT_JOB_MAX_INSTANCES, skipped), (EVENT_JOB_EXECUTED, succeeded)]
    attempts = 0

    def ingest():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("ingestion failed")
        assert release.wait(timeout=5)

    scheduler = create_test_scheduler(monkeypatch, ingest, listeners)
    scheduler.start()
    try:
        assert failed.wait(timeout=5)
        assert skipped.wait(timeout=5)
        assert attempts == 2
        release.set()
        assert succeeded.wait(timeout=5)
    finally:
        release.set()
        scheduler.shutdown()
