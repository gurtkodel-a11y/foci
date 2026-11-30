"""Periodic feed polling, so `foci feed poll` doesn't have to be run by hand."""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler

from foci import db
from foci.config import CONFIG_DIR, Settings, load_sources
from foci.service import PollReport, poll_and_maintain

logger = logging.getLogger(__name__)

_JOB_ID = "poll"


def run_scheduled_poll(settings: Settings, config_dir=CONFIG_DIR) -> PollReport | None:
    """
    One scheduled poll. Re-reads subscriptions.toml each time so edits take effect
    without a restart. Never raises: a failed run must not stop the schedule.
    """
    try:
        sources = load_sources(config_dir)
        if not sources:
            return None
        report = poll_and_maintain(settings, sources)
        logger.info(
            "Scheduled poll: %d new item(s), %d error(s), %d archived",
            report.new_items, report.errors, report.archived,
        )
        return report
    except Exception:
        logger.exception("Scheduled poll failed")
        return None


def _job(settings: Settings, config_dir) -> None:
    try:
        run_scheduled_poll(settings, config_dir)
    finally:
        # Scheduler threads each hold their own SQLite connection; release it between runs.
        if not db.get_db().is_closed():
            db.get_db().close()


def create_scheduler(
    settings: Settings, config_dir=CONFIG_DIR, run_now: bool = True
) -> BackgroundScheduler:
    """Build (but don't start) a scheduler that polls every polling.interval_minutes."""
    import datetime  # noqa: PLC0415

    interval = max(1, settings.polling.interval_minutes)
    scheduler = BackgroundScheduler()
    scheduler.add_job(
        _job,
        "interval",
        args=[settings, config_dir],
        minutes=interval,
        id=_JOB_ID,
        max_instances=1,   # never overlap two polls
        coalesce=True,     # a missed run (e.g. laptop asleep) fires once, not repeatedly
        next_run_time=datetime.datetime.now() if run_now else None,
    )
    return scheduler
