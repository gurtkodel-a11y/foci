"""Tests for the Textual TUI (driven headlessly with App.run_test)."""

from __future__ import annotations

import asyncio

import pytest
from textual.widgets import DataTable, Static

from foci import db
from foci.ui.tui.app import FociApp, next_source_filter


class TestNextSourceFilter:
    def test_cycles_through_sources_then_back_to_all(self):
        ids = [3, 5, 9]
        assert next_source_filter(None, ids) == 3
        assert next_source_filter(3, ids) == 5
        assert next_source_filter(9, ids) is None

    def test_no_sources(self):
        assert next_source_filter(None, []) is None

    def test_stale_filter_restarts(self):
        assert next_source_filter(42, [1, 2]) == 1


@pytest.fixture
def two_sources(mem_db):
    a = db.Source.create(name="Alpha", url="https://a", type="rss")
    b = db.Source.create(name="Beta", url="https://b", type="rss")
    db.Item.create(source=a, guid="1", title="From Alpha", url="https://a/1",
                   media_type="article", status="unread")
    db.Item.create(source=b, guid="2", title="From Beta", url="https://b/2",
                   media_type="article", status="unread")
    return a, b


def _run(settings, scenario):
    async def go():
        app = FociApp(settings)
        async with app.run_test() as pilot:
            return await scenario(app, pilot)
    return asyncio.run(go())


def _titles(app):
    table = app.query_one("#feed-table", DataTable)
    return [table.get_row_at(i)[3] for i in range(table.row_count)]


def test_source_filter_cycles(two_sources, tmp_settings):
    async def scenario(app, pilot):
        seen = [_titles(app)]
        for _ in range(3):
            await pilot.press("s")
            seen.append(_titles(app))
        return seen

    all_, alpha, beta, back = _run(tmp_settings, scenario)
    assert sorted(all_) == ["From Alpha", "From Beta"]
    assert alpha == ["From Alpha"]
    assert beta == ["From Beta"]
    assert sorted(back) == ["From Alpha", "From Beta"]


def test_mark_read_removes_from_feed_and_counts(two_sources, tmp_settings):
    async def scenario(app, pilot):
        await pilot.press("m")
        return _titles(app), db.DailyUsage.select().first().articles_read

    titles, read = _run(tmp_settings, scenario)
    assert len(titles) == 1
    assert read == 1


def test_digest_and_stats_tabs_render(two_sources, tmp_settings):
    async def scenario(app, pilot):
        digest = str(app.query_one("#digest-content", Static).render())
        stats = str(app.query_one("#stats-content", Static).render())
        return digest, stats

    digest, stats = _run(tmp_settings, scenario)
    assert "Received:  2" in digest
    assert "Alpha" in stats and "30d" in stats
