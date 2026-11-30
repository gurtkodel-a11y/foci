"""Tests for foci.scheduler and foci.service."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from foci import db
from foci.config import Source as ConfigSource
from foci.scheduler import create_scheduler, run_scheduled_poll
from foci.service import PollReport, poll_and_maintain


def test_create_scheduler_uses_configured_interval(tmp_settings):
    tmp_settings.polling.interval_minutes = 15
    scheduler = create_scheduler(tmp_settings, run_now=False)
    job = scheduler.get_job("poll")
    assert job.trigger.interval.total_seconds() == 15 * 60
    assert job.max_instances == 1
    assert job.coalesce is True


def test_create_scheduler_floors_interval_at_one_minute(tmp_settings):
    tmp_settings.polling.interval_minutes = 0
    job = create_scheduler(tmp_settings, run_now=False).get_job("poll")
    assert job.trigger.interval.total_seconds() == 60


def test_run_scheduled_poll_skips_without_sources(tmp_settings, tmp_path):
    with patch("foci.scheduler.poll_and_maintain") as poll:
        assert run_scheduled_poll(tmp_settings, config_dir=tmp_path) is None
    poll.assert_not_called()


def test_run_scheduled_poll_reads_config_each_time(tmp_settings, tmp_path):
    (tmp_path / "subscriptions.toml").write_text(
        '[[sources]]\nname = "A"\nurl = "https://a/feed"\ntype = "rss"\n'
    )
    report = PollReport(results={"A": 2})
    with patch("foci.scheduler.poll_and_maintain", return_value=report) as poll:
        assert run_scheduled_poll(tmp_settings, config_dir=tmp_path) is report
    assert poll.call_args.args[1][0].url == "https://a/feed"


def test_run_scheduled_poll_swallows_errors(tmp_settings, tmp_path):
    (tmp_path / "subscriptions.toml").write_text(
        '[[sources]]\nname = "A"\nurl = "https://a/feed"\ntype = "rss"\n'
    )
    with patch("foci.scheduler.poll_and_maintain", side_effect=RuntimeError("boom")):
        assert run_scheduled_poll(tmp_settings, config_dir=tmp_path) is None


@pytest.mark.usefixtures("mem_db")
def test_poll_and_maintain_runs_all_steps(tmp_settings):
    with patch("foci.feeds.poller.poll_all", return_value={"A": 3, "B": -1}), \
         patch("foci.feeds.maintenance.expire_items", return_value=4), \
         patch("foci.cache.cleanup.clean_all", return_value={"article": 1, "audio": 0}):
        report = poll_and_maintain(tmp_settings, [ConfigSource("A", "https://a", "rss")])

    assert (report.new_items, report.errors, report.archived) == (3, 1, 4)
    assert report.cleaned == {"article": 1, "audio": 0}
    assert db.Source.select().count() == 1  # sources were synced
