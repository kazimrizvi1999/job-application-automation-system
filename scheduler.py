"""
Scheduler — runs the pipeline daily at configured time using APScheduler.
Run with: python scheduler.py
"""

import logging
import sys
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

import config
from main import run_pipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] — %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("scheduler")


def scheduled_job():
    logger.info("Scheduled run starting at %s", datetime.now().strftime("%Y-%m-%d %H:%M"))
    try:
        run_pipeline(auto_apply=False)
    except Exception as e:
        logger.error("Pipeline failed: %s", e, exc_info=True)


if __name__ == "__main__":
    scheduler = BlockingScheduler(timezone="America/Chicago")

    trigger = CronTrigger(
        hour=config.DAILY_RUN_HOUR,
        minute=config.DAILY_RUN_MINUTE,
    )
    scheduler.add_job(scheduled_job, trigger, id="daily_pipeline", name="Daily Job Application Pipeline")

    logger.info(
        "Scheduler started. Pipeline will run daily at %02d:%02d Chicago time.",
        config.DAILY_RUN_HOUR,
        config.DAILY_RUN_MINUTE,
    )
    logger.info("Press Ctrl+C to stop.")

    try:
        scheduler.start()
    except KeyboardInterrupt:
        logger.info("Scheduler stopped.")
