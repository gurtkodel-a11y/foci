"""FastAPI application — local landing page served when a blocked site is visited."""

from __future__ import annotations

import datetime
import logging
import threading
from pathlib import Path
from urllib.parse import urlencode, urlparse

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from peewee import fn

from foci import block, db
from foci.config import Settings, load_blocklist, load_sources

logger = logging.getLogger(__name__)

# Raw HTML in cached articles is escaped, never passed through.
_markdown = MarkdownIt("commonmark", {"html": False}).enable("table")

_TEMPLATES_DIR = Path(__file__).parent / "templates"


# ---------------------------------------------------------------------------
# Template filters
# ---------------------------------------------------------------------------

def _fmt_duration(seconds) -> str:
    """Format seconds as M:SS or H:MM:SS."""
    if seconds is None:
        return ""
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


def _fmt_humantime(dt: datetime.datetime) -> str:
    """'in 47m', 'in 2h 15m', 'now'"""
    delta = dt - datetime.datetime.utcnow()
    total_secs = int(delta.total_seconds())
    if total_secs <= 0:
        return "now"
    mins = total_secs // 60
    if mins < 60:
        return f"in {mins}m"
    hours, leftover = divmod(mins, 60)
    return f"in {hours}h {leftover}m" if leftover else f"in {hours}h"


def _fmt_ago(dt: datetime.datetime) -> str:
    """'just now', '12m ago', '3h ago', '2d ago'"""
    secs = int((datetime.datetime.utcnow() - dt).total_seconds())
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def _pluralize(n: int, singular: str = "", plural: str = "s") -> str:
    return singular if n == 1 else plural


# ---------------------------------------------------------------------------
# Request helpers
# ---------------------------------------------------------------------------

def _check_origin(request: Request) -> None:
    """
    Reject cross-site form posts. Browsers send Origin on POSTs; it must match the
    Host we were reached on (which may be a redirected, blocked domain).
    """
    if request.method != "POST":
        return
    origin = request.headers.get("origin")
    if origin is None:
        return  # non-browser client
    if urlparse(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="Cross-origin request refused.")


def _safe_next(target: str | None) -> str:
    """Only allow same-site relative redirects."""
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return "/"


def _redirect(url: str = "/", msg: str | None = None, error: bool = False) -> RedirectResponse:
    if msg:
        sep = "&" if "?" in url else "?"
        params = {"msg": msg[:300]}
        if error:
            params["err"] = "1"
        url = f"{url}{sep}{urlencode(params)}"
    return RedirectResponse(url=url, status_code=303)


def _background(fn, *args):
    """Wrap a task so errors are logged and the worker thread's DB connection is released."""
    def runner():
        try:
            fn(*args)
        except Exception:
            logger.exception("Background task %s failed", getattr(fn, "__name__", fn))
        finally:
            if not db.get_db().is_closed():
                db.get_db().close()
    return runner


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_app(settings: Settings, scheduler_on: bool = False) -> FastAPI:
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None,
        dependencies=[Depends(_check_origin)],
    )
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))
    templates.env.filters["duration"] = _fmt_duration
    templates.env.filters["humantime"] = _fmt_humantime
    templates.env.filters["ago"] = _fmt_ago
    templates.env.filters["pluralize"] = _pluralize

    from foci.cache.articles import is_cached  # noqa: PLC0415
    templates.env.globals["is_cached"] = is_cached

    _own_hosts = {"localhost", "127.0.0.1", settings.server.host}
    _poll_lock = threading.Lock()

    def render(request: Request, name: str, current: str, **ctx):
        return templates.TemplateResponse(
            request,
            name,
            {
                "current": current,
                "msg": request.query_params.get("msg"),
                "msg_error": request.query_params.get("err") == "1",
                **ctx,
            },
        )

    # ------------------------------------------------------------------
    # Pages (registered before the catch-all landing route)
    # ------------------------------------------------------------------

    @app.get("/digest")
    def digest_page(request: Request, days: int = 7):
        from foci.feeds.digest import build_digest  # noqa: PLC0415

        return render(request, "digest.html", "digest", digest=build_digest(max(1, min(days, 90))))

    @app.get("/manage")
    def manage_page(request: Request):
        blocklist = load_blocklist()
        whitelist = {d.lower() for d in blocklist.whitelist}
        block_domains: list[str] = []
        block_active = False
        block_error = None
        try:
            block_domains = block.active_blocked_domains()
            block_active = block.has_foci_section()
        except OSError as exc:
            block_error = str(exc)

        return render(
            request, "manage.html", "manage",
            settings=settings,
            scheduler_on=scheduler_on,
            sources=list(db.Source.select().order_by(db.Source.name)),
            last_polled=db.Source.select(fn.MAX(db.Source.last_polled)).scalar(),
            block_active=block_active,
            block_domains=block_domains,
            block_error=block_error,
            configured_domains=len([d for d in blocklist.blocked if d.lower() not in whitelist]),
            elevated=block.is_elevated(),
        )

    @app.get("/read/{item_id}")
    def read_article(request: Request, item_id: int):
        from foci.cache.articles import fetch_article, read_cached  # noqa: PLC0415
        from foci.feeds.maintenance import record_consumption  # noqa: PLC0415

        try:
            item = db.Item.get_by_id(item_id)
        except db.Item.DoesNotExist:
            return _redirect("/", "No such item.", error=True)
        if item.media_type != "article":
            return _redirect("/", f"That item is a {item.media_type}, not an article.", error=True)

        try:
            if not is_cached(item):
                fetch_article(item, settings)
            text = read_cached(item)
        except Exception as exc:
            return _redirect("/", f"Could not load article: {exc}", error=True)

        if item.status == "unread":
            record_consumption(item)
        return render(request, "read.html", "home", item=item, body=_markdown.render(text))

    @app.get("/listen/{item_id}")
    def listen(request: Request, item_id: int):
        from foci.cache.audio import cached_path  # noqa: PLC0415

        try:
            item = db.Item.get_by_id(item_id)
            cached_path(item)
        except (db.Item.DoesNotExist, FileNotFoundError):
            return _redirect("/", "That episode isn't downloaded yet.", error=True)
        if item.media_type != "audio":
            return _redirect("/", "That item is not audio.", error=True)
        return render(request, "listen.html", "home", item=item)

    @app.get("/media/audio/{item_id}")
    def audio_file(item_id: int):
        from foci.cache.audio import cached_path  # noqa: PLC0415

        try:
            item = db.Item.get_by_id(item_id)
            path = cached_path(item)
            entry = db.CacheEntry.get(db.CacheEntry.item == item)
        except (db.Item.DoesNotExist, db.CacheEntry.DoesNotExist, FileNotFoundError):
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type=entry.content_type or "audio/mpeg")

    # ------------------------------------------------------------------
    # Queue
    # ------------------------------------------------------------------

    @app.post("/queue/add/{item_id}")
    def queue_add(item_id: int):
        try:
            item = db.Item.get_by_id(item_id)
        except db.Item.DoesNotExist:
            return _redirect("/", "No such item.", error=True)
        if item.media_type != "video":
            return _redirect("/", "Only videos can be queued.", error=True)

        now = datetime.datetime.utcnow()
        delay = datetime.timedelta(minutes=settings.queue.minimum_age_minutes)
        _, created = db.QueueEntry.get_or_create(
            item=item, defaults={"queued_at": now, "eligible_at": now + delay}
        )
        if created:
            return _redirect("/", f"Queued. Eligible in {settings.queue.minimum_age_minutes} minutes.")
        return _redirect("/", "Already in the queue.")

    @app.post("/queue/cancel/{entry_id}")
    def queue_cancel(entry_id: int):
        from foci.queue.downloader import cancel_entry  # noqa: PLC0415

        if cancel_entry(entry_id):
            return _redirect("/", "Cancelled.")
        return _redirect("/", "That entry can't be cancelled.", error=True)

    # ------------------------------------------------------------------
    # Items
    # ------------------------------------------------------------------

    @app.post("/items/{item_id}/read")
    def item_read(item_id: int, next: str | None = None):
        from foci.feeds.maintenance import record_consumption  # noqa: PLC0415

        try:
            item = db.Item.get_by_id(item_id)
        except db.Item.DoesNotExist:
            return _redirect(_safe_next(next), "No such item.", error=True)
        if item.status == "unread":
            record_consumption(item)
        return _redirect(_safe_next(next), "Marked as read.")

    @app.post("/items/{item_id}/dismiss")
    def item_dismiss(item_id: int):
        try:
            item = db.Item.get_by_id(item_id)
        except db.Item.DoesNotExist:
            return _redirect("/", "No such item.", error=True)
        if item.status == "unread":
            item.status = "dismissed"
            item.save()
        return _redirect("/", "Dismissed.")

    @app.post("/audio/fetch/{item_id}")
    def audio_fetch(item_id: int, background_tasks: BackgroundTasks):
        from foci.cache.audio import fetch_audio  # noqa: PLC0415

        try:
            item = db.Item.get_by_id(item_id)
        except db.Item.DoesNotExist:
            return _redirect("/", "No such item.", error=True)
        if item.media_type != "audio" or not item.enclosure_url:
            return _redirect("/", "No audio file to download for that item.", error=True)
        background_tasks.add_task(_background(fetch_audio, item, settings))
        return _redirect("/", "Downloading — reload in a moment.")

    # ------------------------------------------------------------------
    # Feed operations (the CLI's `feed poll`, `cache fetch-*`, `cache clean`)
    # ------------------------------------------------------------------

    def _poll() -> None:
        from foci.service import poll_and_maintain  # noqa: PLC0415

        if not _poll_lock.acquire(blocking=False):
            return  # a poll is already running
        try:
            sources = load_sources()
            if sources:
                poll_and_maintain(settings, sources)
        finally:
            _poll_lock.release()

    @app.post("/poll")
    def poll(background_tasks: BackgroundTasks):
        if _poll_lock.locked():
            return _redirect("/manage", "A poll is already running.")
        background_tasks.add_task(_background(_poll))
        return _redirect("/manage", "Polling started — reload in a moment.")

    @app.post("/cache/articles")
    def cache_articles(background_tasks: BackgroundTasks):
        from foci.cache.articles import fetch_all_unread  # noqa: PLC0415

        background_tasks.add_task(_background(fetch_all_unread, settings))
        return _redirect("/manage", "Caching unread articles in the background.")

    @app.post("/cache/audio")
    def cache_audio(background_tasks: BackgroundTasks):
        from foci.cache.audio import fetch_all_unread  # noqa: PLC0415

        background_tasks.add_task(_background(fetch_all_unread, settings))
        return _redirect("/manage", "Downloading unread episodes in the background.")

    @app.post("/cache/clean")
    def cache_clean():
        from foci.cache.cleanup import clean_all  # noqa: PLC0415

        removed = clean_all(settings)
        return _redirect(
            "/manage",
            f"Removed {removed['article']} article(s) and {removed['audio']} audio file(s).",
        )

    # ------------------------------------------------------------------
    # Sources
    # ------------------------------------------------------------------

    @app.post("/sources/{source_id}/mute")
    def source_mute(source_id: int, days: int = Form(7)):
        from foci.feeds.maintenance import mute_source  # noqa: PLC0415

        try:
            source = db.Source.get_by_id(source_id)
        except db.Source.DoesNotExist:
            return _redirect("/manage", "No such source.", error=True)
        until = mute_source(source, max(1, min(days, 365)))
        return _redirect("/manage", f"Muted {source.name} until {until:%Y-%m-%d}.")

    @app.post("/sources/{source_id}/unmute")
    def source_unmute(source_id: int):
        from foci.feeds.maintenance import unmute_source  # noqa: PLC0415

        try:
            source = db.Source.get_by_id(source_id)
        except db.Source.DoesNotExist:
            return _redirect("/manage", "No such source.", error=True)
        unmute_source(source)
        return _redirect("/manage", f"{source.name} is active again.")

    # ------------------------------------------------------------------
    # Browser block (needs the server itself to be elevated)
    # ------------------------------------------------------------------

    @app.post("/block/apply")
    def block_apply():
        try:
            count = block.apply_block(load_blocklist())
        except (PermissionError, OSError) as exc:
            return _redirect("/manage", str(exc), error=True)
        return _redirect("/manage", f"Block applied: {count} domain(s).")

    @app.post("/block/remove")
    def block_remove(confirm: str = Form("")):
        if confirm != "yes":
            return _redirect("/manage", "Tick the box to confirm lifting the block.", error=True)
        try:
            removed = block.remove_block()
        except (PermissionError, OSError) as exc:
            return _redirect("/manage", str(exc), error=True)
        return _redirect("/manage", "Block removed." if removed else "No block was active.")

    # ------------------------------------------------------------------
    # POST /queue/download/{entry_id}
    # Starts a background download for an eligible queue entry.
    # ------------------------------------------------------------------

    @app.post("/queue/download/{entry_id}")
    async def start_download(entry_id: int, background_tasks: BackgroundTasks):
        try:
            entry = db.QueueEntry.get_by_id(entry_id)
        except db.QueueEntry.DoesNotExist:
            return RedirectResponse(url="/", status_code=303)

        if entry.status == "pending" and entry.is_eligible():
            from foci.queue.downloader import download_one  # noqa: PLC0415
            background_tasks.add_task(download_one, entry, settings)

        return RedirectResponse(url="/", status_code=303)

    # ------------------------------------------------------------------
    # GET / (and any path — catches redirected domains on all their URLs)
    # ------------------------------------------------------------------

    @app.api_route("/{path:path}", methods=["GET", "HEAD"])
    async def landing(request: Request, path: str = ""):
        raw_host = request.headers.get("host", "").split(":")[0]
        blocked_host = None if raw_host in _own_hosts else raw_host

        now = datetime.datetime.utcnow()

        eligible_entries = list(
            db.QueueEntry.select()
            .where(db.QueueEntry.status == "pending", db.QueueEntry.eligible_at <= now)
            .order_by(db.QueueEntry.priority.desc(), db.QueueEntry.queued_at)
        )

        waiting_entries = list(
            db.QueueEntry.select()
            .where(db.QueueEntry.status == "pending", db.QueueEntry.eligible_at > now)
            .order_by(db.QueueEntry.eligible_at)
        )

        def unread(media_type: str):
            return (
                db.Item.select()
                .where(db.Item.media_type == media_type, db.Item.status == "unread")
                .order_by(db.Item.published_at.desc())
            )

        articles_q = unread("article")
        total_unread = articles_q.count()
        unread_articles = list(articles_q.limit(5))

        queued_ids = db.QueueEntry.select(db.QueueEntry.item)
        videos_q = unread("video").where(db.Item.id.not_in(queued_ids))
        total_videos = videos_q.count()
        unread_videos = list(videos_q.limit(5))

        audio_q = unread("audio")
        total_audio = audio_q.count()
        unread_audio = list(audio_q.limit(5))

        today = now.strftime("%Y-%m-%d")
        try:
            usage = db.DailyUsage.get(db.DailyUsage.date == today)
        except db.DailyUsage.DoesNotExist:
            usage = db.DailyUsage(
                date=today, articles_read=0, videos_watched=0, audio_played=0
            )

        return render(
            request,
            "landing.html",
            "home",
            blocked_host=blocked_host,
            eligible_entries=eligible_entries,
            waiting_entries=waiting_entries,
            unread_articles=unread_articles,
            total_unread=total_unread,
            unread_videos=unread_videos,
            total_videos=total_videos,
            unread_audio=unread_audio,
            total_audio=total_audio,
            usage=usage,
        )

    return app
