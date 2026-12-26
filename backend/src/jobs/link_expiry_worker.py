import asyncio
import logging

from src.db import SessionLocal
from src.jobs.link_cleanup import (
    LINK_RETENTION_PERIOD,
    purge_due_link_expiry_schedules,
)

logger = logging.getLogger(__name__)
SCHEDULE_POLL_SECONDS = 1


def _purge_due_schedules() -> int:
    with SessionLocal() as db:
        return purge_due_link_expiry_schedules(db)


async def run_schedule_worker() -> None:
    logger.info(
        "Database expiry scheduler started poll_interval_seconds=%s retention_seconds=%s",
        SCHEDULE_POLL_SECONDS,
        int(LINK_RETENTION_PERIOD.total_seconds()),
    )
    try:
        while True:
            try:
                purged = await asyncio.to_thread(_purge_due_schedules)
                if purged:
                    logger.info("Purged %s expired trashed link(s)", purged)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Could not process due link expiry schedules")
            await asyncio.sleep(SCHEDULE_POLL_SECONDS)
    finally:
        logger.info("Database expiry scheduler stopped")


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    logger.info("Starting database-only link expiry worker")
    await run_schedule_worker()


if __name__ == "__main__":
    asyncio.run(main())
