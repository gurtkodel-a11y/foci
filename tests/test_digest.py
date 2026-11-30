"""Tests for foci.feeds.digest."""

from __future__ import annotations

import datetime

import pytest

from foci import db
from foci.feeds.digest import build_digest, render_text


pytestmark = pytest.mark.usefixtures("mem_db")

NOW = datetime.datetime(2026, 11, 30, 12, 0)


def _item(source, n, *, days_ago, status="unread", media_type="article"):
    return db.Item.create(
        source=source, guid=f"g{n}", title=f"Item {n}", url=f"https://x/{n}",
        media_type=media_type, status=status,
        fetched_at=NOW - datetime.timedelta(days=days_ago),
        published_at=NOW - datetime.timedelta(days=days_ago),
    )


@pytest.fixture
def sources():
    return (
        db.Source.create(name="Alpha", url="https://a", type="rss"),
        db.Source.create(name="Beta", url="https://b", type="rss"),
    )


def test_only_window_items_counted(sources):
    a, _ = sources
    _item(a, 1, days_ago=1)
    _item(a, 2, days_ago=6)
    _item(a, 3, days_ago=8)
    d = build_digest(7, now=NOW)
    assert d.received == 2


def test_consumed_and_unread_per_source(sources):
    a, b = sources
    _item(a, 1, days_ago=1, status="read")
    _item(a, 2, days_ago=1, status="unread")
    _item(a, 3, days_ago=1, status="dismissed")
    _item(b, 4, days_ago=2, status="read", media_type="video")
    d = build_digest(7, now=NOW)

    assert d.consumed == 2
    assert d.by_type == {"article": 3, "video": 1}
    top = d.by_source[0]
    assert (top.source.name, top.received, top.consumed, top.unread) == ("Alpha", 3, 1, 1)
    assert d.by_source[1].source.name == "Beta"


def test_sources_with_nothing_are_omitted(sources):
    a, _ = sources
    _item(a, 1, days_ago=1)
    assert [s.source.name for s in build_digest(7, now=NOW).by_source] == ["Alpha"]


def test_render_text(sources):
    a, _ = sources
    _item(a, 1, days_ago=1, status="read")
    text = render_text(build_digest(7, now=NOW))
    assert "Received:  1" in text and "Consumed:  1" in text and "Alpha" in text


def test_render_empty():
    assert "Nothing arrived" in render_text(build_digest(7, now=NOW))
