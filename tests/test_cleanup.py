"""Tests for foci.cache.cleanup and the article wrappers."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from foci import db
from foci.cache.articles import clean_expired_articles, expired_articles
from foci.cache.cleanup import clean_all, clean_expired


pytestmark = pytest.mark.usefixtures("mem_db")


@pytest.fixture
def source():
    return db.Source.create(name="S", url="https://s/feed", type="rss")


def _cached(source, tmp_path, n, media_type, age_days):
    item = db.Item.create(source=source, guid=f"g{n}", title=f"T{n}", url=f"https://s/{n}",
                          media_type=media_type, status="unread")
    f = tmp_path / f"{n}.bin"
    f.write_bytes(b"x")
    db.CacheEntry.create(
        item=item, local_path=str(f), content_type="x/y",
        cached_at=datetime.datetime.utcnow() - datetime.timedelta(days=age_days),
    )
    return item, f


def test_articles_use_article_max_age(source, tmp_path, tmp_settings):
    limit = tmp_settings.cache.article_max_age_days
    _, old = _cached(source, tmp_path, 1, "article", limit + 1)
    _, new = _cached(source, tmp_path, 2, "article", 1)

    assert len(expired_articles(tmp_settings)) == 1
    assert clean_expired_articles(tmp_settings) == 1
    assert not old.exists() and new.exists()
    assert db.CacheEntry.select().count() == 1


def test_each_type_uses_its_own_limit(source, tmp_path, tmp_settings):
    # Past the article limit but within the (longer) audio limit
    age = tmp_settings.cache.article_max_age_days + 1
    assert age < tmp_settings.cache.audio_max_age_days
    _, article = _cached(source, tmp_path, 1, "article", age)
    _, audio = _cached(source, tmp_path, 2, "audio", age)

    assert clean_all(tmp_settings) == {"article": 1, "audio": 0}
    assert not article.exists() and audio.exists()


def test_clean_expired_does_not_touch_other_type(source, tmp_path, tmp_settings):
    _, audio = _cached(source, tmp_path, 1, "audio", 10_000)
    assert clean_expired(tmp_settings, "article") == 0
    assert audio.exists()


def test_undeletable_file_keeps_entry(source, tmp_path, tmp_settings, monkeypatch):
    _cached(source, tmp_path, 1, "article", 10_000)

    def boom(self, missing_ok=False):
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "unlink", boom)
    assert clean_expired(tmp_settings, "article") == 0
    assert db.CacheEntry.select().count() == 1
