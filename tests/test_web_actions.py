"""Tests for the web UI's action routes, reader, player, digest and manage pages."""

from __future__ import annotations

import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from foci import db
from foci.config import BlocklistConfig, Settings
from foci.ui.web.app import create_app


@pytest.fixture(autouse=True)
def file_db(tmp_path):
    # TestClient serves requests on another thread, so use a file-backed DB.
    db._db.init(str(tmp_path / "test.db"))
    db._db.connect(reuse_if_open=True)
    db._db.create_tables(db.MODELS, safe=True)
    yield
    db._db.close()


@pytest.fixture
def settings(tmp_settings):
    return tmp_settings


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings), follow_redirects=False)


@pytest.fixture
def source():
    return db.Source.create(name="Feed One", url="https://one/feed", type="rss")


def _item(source, media_type, n=1, **kw):
    return db.Item.create(
        source=source, guid=f"g{n}", title=f"{media_type.title()} {n}",
        url=f"https://one/{n}", media_type=media_type, status="unread", **kw,
    )


def _msg(resp) -> str:
    from urllib.parse import parse_qs, urlparse
    return parse_qs(urlparse(resp.headers["location"]).query).get("msg", [""])[0]


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

class TestQueue:
    def test_add_queues_video_with_delay(self, client, source, settings):
        item = _item(source, "video")
        resp = client.post(f"/queue/add/{item.id}")
        assert resp.status_code == 303
        entry = db.QueueEntry.get()
        delta = entry.eligible_at - entry.queued_at
        assert delta == datetime.timedelta(minutes=settings.queue.minimum_age_minutes)

    def test_add_twice_is_idempotent(self, client, source):
        item = _item(source, "video")
        client.post(f"/queue/add/{item.id}")
        resp = client.post(f"/queue/add/{item.id}")
        assert "Already" in _msg(resp)
        assert db.QueueEntry.select().count() == 1

    def test_add_rejects_non_video(self, client, source):
        item = _item(source, "article")
        resp = client.post(f"/queue/add/{item.id}")
        assert "err=1" in resp.headers["location"]
        assert db.QueueEntry.select().count() == 0

    def test_cancel(self, client, source):
        item = _item(source, "video")
        client.post(f"/queue/add/{item.id}")
        entry = db.QueueEntry.get()
        client.post(f"/queue/cancel/{entry.id}")
        assert db.QueueEntry.get_by_id(entry.id).status == "cancelled"

    def test_landing_lists_unqueued_videos_only(self, client, source):
        a = _item(source, "video", 1)
        _item(source, "video", 2)
        client.post(f"/queue/add/{a.id}")
        text = client.get("/").text
        assert "New videos (1)" in text
        assert f"/queue/add/{a.id}" not in text


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------

class TestItems:
    def test_dismiss(self, client, source):
        item = _item(source, "article")
        client.post(f"/items/{item.id}/dismiss")
        assert db.Item.get_by_id(item.id).status == "dismissed"

    def test_mark_read_counts_once(self, client, source):
        item = _item(source, "audio")
        client.post(f"/items/{item.id}/read")
        client.post(f"/items/{item.id}/read")
        assert db.Item.get_by_id(item.id).status == "read"
        assert db.DailyUsage.get().audio_played == 1

    @pytest.mark.parametrize("target", ["//evil.example", "https://evil.example", "evil"])
    def test_read_redirect_target_must_be_local(self, client, source, target):
        item = _item(source, "audio")
        resp = client.post(f"/items/{item.id}/read", params={"next": target})
        assert resp.headers["location"].startswith("/?")


# ---------------------------------------------------------------------------
# Reader
# ---------------------------------------------------------------------------

class TestReader:
    def test_renders_markdown_and_marks_read(self, client, source, tmp_path):
        item = _item(source, "article")
        f = tmp_path / "a.md"
        f.write_text("# Hello\n\nSome **bold** text.\n\n<script>alert(1)</script>")
        db.CacheEntry.create(item=item, local_path=str(f), content_type="text/markdown")

        resp = client.get(f"/read/{item.id}")
        assert resp.status_code == 200
        assert "<strong>bold</strong>" in resp.text
        assert "<script>alert(1)</script>" not in resp.text   # raw HTML escaped
        assert db.Item.get_by_id(item.id).status == "read"

    def test_reload_does_not_double_count(self, client, source, tmp_path):
        item = _item(source, "article")
        f = tmp_path / "a.md"
        f.write_text("text")
        db.CacheEntry.create(item=item, local_path=str(f), content_type="text/markdown")
        client.get(f"/read/{item.id}")
        client.get(f"/read/{item.id}")
        assert db.DailyUsage.get().articles_read == 1

    def test_fetches_when_not_cached(self, client, source, tmp_path):
        item = _item(source, "article")
        f = tmp_path / "a.md"
        f.write_text("fetched body")

        def fake_fetch(it, s):
            return db.CacheEntry.create(item=it, local_path=str(f), content_type="text/markdown")

        with patch("foci.cache.articles.fetch_article", side_effect=fake_fetch):
            resp = client.get(f"/read/{item.id}")
        assert "fetched body" in resp.text

    def test_fetch_failure_redirects_with_error(self, client, source):
        item = _item(source, "article")
        with patch("foci.cache.articles.fetch_article", side_effect=ValueError("nope")):
            resp = client.get(f"/read/{item.id}")
        assert resp.status_code == 303 and "err=1" in resp.headers["location"]
        assert db.Item.get_by_id(item.id).status == "unread"


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------

class TestAudio:
    def _cached_episode(self, source, tmp_path):
        item = _item(source, "audio", enclosure_url="https://cdn/ep.mp3")
        f = tmp_path / "ep.mp3"
        f.write_bytes(b"0123456789")
        db.CacheEntry.create(item=item, local_path=str(f), content_type="audio/mpeg")
        return item

    def test_landing_offers_download_then_listen(self, client, source, tmp_path):
        item = _item(source, "audio", enclosure_url="https://cdn/ep.mp3")
        assert f"/audio/fetch/{item.id}" in client.get("/").text
        f = tmp_path / "ep.mp3"
        f.write_bytes(b"x")
        db.CacheEntry.create(item=item, local_path=str(f), content_type="audio/mpeg")
        text = client.get("/").text
        assert f"/listen/{item.id}" in text and f"/audio/fetch/{item.id}" not in text

    def test_fetch_runs_download(self, client, source):
        item = _item(source, "audio", enclosure_url="https://cdn/ep.mp3")
        with patch("foci.cache.audio.fetch_audio") as fetch:
            resp = client.post(f"/audio/fetch/{item.id}")
        assert resp.status_code == 303
        assert fetch.call_args.args[0].id == item.id

    def test_fetch_without_enclosure_errors(self, client, source):
        item = _item(source, "audio")
        resp = client.post(f"/audio/fetch/{item.id}")
        assert "err=1" in resp.headers["location"]

    def test_player_page_and_file(self, client, source, tmp_path):
        item = self._cached_episode(source, tmp_path)
        assert "<audio" in client.get(f"/listen/{item.id}").text
        media = client.get(f"/media/audio/{item.id}")
        assert media.content == b"0123456789"
        assert media.headers["content-type"].startswith("audio/mpeg")

    def test_media_supports_range_requests(self, client, source, tmp_path):
        item = self._cached_episode(source, tmp_path)
        resp = client.get(f"/media/audio/{item.id}", headers={"Range": "bytes=2-4"})
        assert resp.status_code == 206 and resp.content == b"234"

    def test_uncached_episode_redirects(self, client, source):
        item = _item(source, "audio")
        assert client.get(f"/listen/{item.id}").status_code == 303
        assert client.get(f"/media/audio/{item.id}").status_code == 404


# ---------------------------------------------------------------------------
# Feed operations
# ---------------------------------------------------------------------------

class TestFeedOps:
    def test_poll_runs_poll_and_maintain(self, client):
        from foci.config import Source
        with patch("foci.ui.web.app.load_sources", return_value=[Source("A", "https://a", "rss")]), \
             patch("foci.service.poll_and_maintain") as poll:
            resp = client.post("/poll")
        assert resp.status_code == 303
        assert poll.call_count == 1

    def test_poll_with_no_sources_is_a_noop(self, client):
        with patch("foci.ui.web.app.load_sources", return_value=[]), \
             patch("foci.service.poll_and_maintain") as poll:
            client.post("/poll")
        poll.assert_not_called()

    def test_clean_reports_counts(self, client):
        with patch("foci.cache.cleanup.clean_all", return_value={"article": 2, "audio": 1}):
            resp = client.post("/cache/clean")
        assert "2 article(s) and 1 audio" in _msg(resp)

    def test_cache_all_actions_start_background_jobs(self, client):
        with patch("foci.cache.articles.fetch_all_unread") as arts, \
             patch("foci.cache.audio.fetch_all_unread") as auds:
            client.post("/cache/articles")
            client.post("/cache/audio")
        assert arts.called and auds.called


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

class TestSources:
    def test_mute_and_unmute(self, client, source):
        client.post(f"/sources/{source.id}/mute", data={"days": "3"})
        muted = db.Source.get_by_id(source.id)
        assert muted.is_muted()
        assert (muted.muted_until - datetime.datetime.utcnow()).days in (2, 3)

        client.post(f"/sources/{source.id}/unmute")
        assert not db.Source.get_by_id(source.id).is_muted()

    def test_mute_days_clamped(self, client, source):
        client.post(f"/sources/{source.id}/mute", data={"days": "100000"})
        until = db.Source.get_by_id(source.id).muted_until
        assert (until - datetime.datetime.utcnow()).days <= 365

    def test_manage_lists_sources(self, client, source):
        with patch("foci.ui.web.app.load_blocklist", return_value=BlocklistConfig()), \
             patch("foci.block.active_blocked_domains", return_value=[]), \
             patch("foci.block.has_foci_section", return_value=False):
            text = client.get("/manage").text
        assert "Feed One" in text and "Not polled yet" in text


# ---------------------------------------------------------------------------
# Block
# ---------------------------------------------------------------------------

class TestBlock:
    def _manage(self, client, *, elevated, active):
        bl = BlocklistConfig(blocked=["a.com", "b.com"], whitelist=["b.com"])
        with patch("foci.ui.web.app.load_blocklist", return_value=bl), \
             patch("foci.block.is_elevated", return_value=elevated), \
             patch("foci.block.active_blocked_domains", return_value=["a.com"] if active else []), \
             patch("foci.block.has_foci_section", return_value=active):
            return client.get("/manage").text

    def test_unelevated_shows_no_controls(self, client):
        text = self._manage(client, elevated=False, active=True)
        assert "/block/remove" not in text and "isn't running with them" in text

    def test_elevated_inactive_offers_apply_only(self, client):
        text = self._manage(client, elevated=True, active=False)
        assert "/block/apply" in text and "/block/remove" not in text
        assert "2 domains" in text   # a.com + www.a.com; whitelisted b.com excluded

    def test_elevated_active_offers_confirmed_remove(self, client):
        text = self._manage(client, elevated=True, active=True)
        assert "/block/remove" in text and 'name="confirm"' in text

    def test_remove_requires_confirmation(self, client):
        with patch("foci.block.remove_block") as remove:
            resp = client.post("/block/remove", data={})
        remove.assert_not_called()
        assert "err=1" in resp.headers["location"]

    def test_remove_with_confirmation(self, client):
        with patch("foci.block.remove_block", return_value=True) as remove:
            client.post("/block/remove", data={"confirm": "yes"})
        remove.assert_called_once()

    def test_permission_error_is_reported(self, client):
        with patch("foci.block.apply_block", side_effect=PermissionError("need admin")), \
             patch("foci.ui.web.app.load_blocklist", return_value=BlocklistConfig()):
            resp = client.post("/block/apply")
        assert "need admin" in _msg(resp) and "err=1" in resp.headers["location"]


# ---------------------------------------------------------------------------
# Digest + origin check
# ---------------------------------------------------------------------------

class TestDigestAndSecurity:
    def test_digest_page(self, client, source):
        _item(source, "article")
        text = client.get("/digest").text
        assert "Last 7 days" in text and "Feed One" in text

    def test_digest_days_clamped(self, client):
        assert "Last 90 days" in client.get("/digest?days=5000").text

    def test_cross_origin_post_refused(self, client, source):
        item = _item(source, "article")
        resp = client.post(
            f"/items/{item.id}/dismiss",
            headers={"Origin": "https://evil.example", "Host": "localhost"},
        )
        assert resp.status_code == 403
        assert db.Item.get_by_id(item.id).status == "unread"

    def test_same_origin_post_allowed_on_blocked_host(self, client, source):
        item = _item(source, "article")
        resp = client.post(
            f"/items/{item.id}/dismiss",
            headers={"Origin": "http://youtube.com", "Host": "youtube.com"},
        )
        assert resp.status_code == 303

    def test_flash_message_is_escaped(self, client):
        text = client.get("/", params={"msg": "<script>x</script>"}).text
        assert "<script>x</script>" not in text
