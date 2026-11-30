"""Age-based cleanup of locally cached files."""

from __future__ import annotations

import datetime
import logging
from pathlib import Path

from foci import db
from foci.config import Settings

logger = logging.getLogger(__name__)


def _max_age_days(settings: Settings, media_type: str) -> int:
    return {
        "article": settings.cache.article_max_age_days,
        "audio": settings.cache.audio_max_age_days,
    }[media_type]


def expired_entries(settings: Settings, media_type: str) -> list[db.CacheEntry]:
    """Cache entries of one media type cached longer ago than its configured max age."""
    cutoff = datetime.datetime.utcnow() - datetime.timedelta(
        days=_max_age_days(settings, media_type)
    )
    return list(
        db.CacheEntry.select()
        .join(db.Item)
        .where(db.Item.media_type == media_type, db.CacheEntry.cached_at < cutoff)
        .order_by(db.CacheEntry.cached_at)
    )


def clean_expired(settings: Settings, media_type: str) -> int:
    """
    Delete expired cached files of one media type and drop their cache entries.
    The feed items themselves are untouched. Returns the number of entries removed.
    """
    removed = 0
    for entry in expired_entries(settings, media_type):
        try:
            Path(entry.local_path).unlink(missing_ok=True)
        except OSError as exc:
            # Keep the entry so the file is retried next run rather than orphaned
            logger.warning("Could not delete %s: %s", entry.local_path, exc)
            continue
        entry.delete_instance()
        removed += 1
    return removed


def clean_all(settings: Settings) -> dict[str, int]:
    """Clean expired articles and audio. Returns {media_type: count_removed}."""
    return {mt: clean_expired(settings, mt) for mt in ("article", "audio")}
