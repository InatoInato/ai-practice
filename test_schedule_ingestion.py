from datetime import timedelta
from threading import Event

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MAX_INSTANCES
from apscheduler.schedulers.background import BackgroundScheduler

import schedule_ingestion


def test_scheduler_recovers_from_failure_and_skips_overlapping_ticks(monkeypatch):
    failed = Event()
    skipped = Event()
    succeeded = Event()
    release = Event()
    attempts = 0

    def ingest():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("ingestion failed")
        if attempts == 2:
            assert release.wait(timeout=5)

    monkeypatch.setattr(schedule_ingestion, "BlockingScheduler", BackgroundScheduler)
    monkeypatch.setattr(schedule_ingestion, "run_ingestion", ingest)
    scheduler = schedule_ingestion.create_scheduler()
    job = scheduler.get_job("product_ingestion")
    assert job.trigger.interval == timedelta(minutes=10)
    assert job.max_instances == 1
    job.reschedule("interval", seconds=0.05)
    scheduler.add_listener(lambda event: failed.set(), EVENT_JOB_ERROR)
    scheduler.add_listener(lambda event: skipped.set(), EVENT_JOB_MAX_INSTANCES)
    scheduler.add_listener(lambda event: succeeded.set(), EVENT_JOB_EXECUTED)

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
