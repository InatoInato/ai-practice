import logging
from datetime import UTC, datetime

from apscheduler.schedulers.blocking import BlockingScheduler

from ai_practice.ingestion.fetcher import run_ingestion


def create_scheduler() -> BlockingScheduler:
    scheduler = BlockingScheduler(timezone=UTC)
    scheduler.add_job(
        run_ingestion,
        "interval",
        id="product_ingestion",
        minutes=10,
        next_run_time=datetime.now(UTC),
        max_instances=1,
        coalesce=True,
    )
    return scheduler


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # Ingestion logs its own outcome, including handled errors.
    logging.getLogger("apscheduler.executors.default").setLevel(logging.WARNING)
    scheduler = create_scheduler()
    try:
        scheduler.start()
    except KeyboardInterrupt:
        if scheduler.running:
            scheduler.shutdown()


if __name__ == "__main__":
    main()
