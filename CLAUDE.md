# Foci

A personal media curation and deliberate consumption toolkit. The goal is to limit internet
exposure to intentionally chosen, subscribed content — pulling it locally where possible to
avoid algorithmic recommendations, ads, and the ambient temptation to browse aimlessly.

## Project Philosophy

- **Pull, don't browse.** Foci fetches content from sources the user has explicitly subscribed to.
  Nothing else enters the feed.
- **Distance creates deliberateness.** Larger media (videos) goes into a download queue rather
  than playing immediately. The gap between "I want to watch this" and "I am watching this" is
  intentional — it gives time to reconsider.
- **Cache locally, consume offline.** Small media (articles, short audio, images) is cached
  locally so the user never needs to visit the originating site (and its recommendations).
- **No algorithmic surface.** Foci presents only what the user subscribed to, in chronological
  order. No "up next," no trending, no related content.

## Implementation Status

All core features are implemented. The following is what exists and is tested:

| Module | File(s) | Status |
|---|---|---|
| Config loading | `foci/config.py` | Done |
| Database schema | `foci/db.py` | Done |
| Feed polling (RSS + YouTube) | `foci/feeds/poller.py`, `normalizer.py` | Done |
| Scheduled polling (apscheduler) | `foci/scheduler.py` | Done |
| Poll + maintenance orchestration | `foci/service.py` | Done |
| Weekly digest + per-source stats | `foci/feeds/digest.py` | Done |
| Feed maintenance (expiry, mute, budget) | `foci/feeds/maintenance.py` | Done |
| Article caching | `foci/cache/articles.py` | Done |
| Podcast audio caching | `foci/cache/audio.py` | Done |
| Cache cleanup (articles + audio) | `foci/cache/cleanup.py` | Done |
| Video download queue | `foci/queue/downloader.py` | Done |
| Hosts-file blocker | `foci/block.py` | Done — cross-platform (Windows + macOS) |
| Web UI (landing, reader, player, digest, manage) | `foci/ui/web/app.py`, `templates/` | Done |
| Terminal UI | `foci/ui/tui/app.py` | Done |
| CLI entry point | `foci/cli.py` | Done |

Audio is downloaded from the feed enclosure URL (`db.Item.enclosure_url`, added with an automatic
migration for existing databases) via `foci cache fetch <id>` or `foci cache fetch-audio`; items
polled before that column existed are not backfilled. The web UI plays cached audio in the
browser; `foci cache path <id>` prints the file path for other players.

`foci/service.py::poll_and_maintain` is the one place that syncs sources, polls, archives expired
items and deletes expired cache files (`cache.article_max_age_days` / `audio_max_age_days`, by
cache date; feed items are kept). `foci feed poll`, the scheduler and the web "Poll now" button all
call it. `foci serve` starts the scheduler (`--no-poll` to skip); `foci feed watch` runs it alone.

### Browser block and Foci's own traffic
`block.apply_block` writes both `127.0.0.1` and `::1` for every domain (an IPv4-only entry lets a
browser reach the real IPv6 address), adds the `www.`/bare counterpart of each domain, and flushes
the OS DNS cache. `foci block test` reports what the resolver returns. Because the block points
youtube.com at localhost, `foci/netbypass.py` patches `socket.getaddrinfo` inside Foci processes
(installed from `cli._init_db`) so blocked domains resolve via real DNS (dnspython); polling and
downloads therefore work while the block is active. YouTube channel polling uses `timestamp` when
yt-dlp's flat listing has no `upload_date`, and YouTube Atom feeds added as `rss` are treated as
videos.

Limitation: blocked sites that browsers force onto https (youtube.com and most others, via HSTS
preload or HTTPS-first) show a connection error, not the landing page, because nothing serves
TLS on 443 for those names. The landing page is reached over plain http (`curl http://youtube.com`,
`http://localhost`). `foci block test` also reports whether the landing server is listening and
flags browser DNS-over-HTTPS settings it can read (Chrome-family `Local State`, Firefox `prefs.js`).

### Web UI
Server-rendered, no JavaScript, no external resources. Routes: `/` (also the catch-all for
redirected domains), `/read/{id}`, `/listen/{id}`, `/digest`, `/manage`, plus POST actions that
mirror the CLI (queue add/cancel/download, dismiss/read, poll, cache fetch/clean, mute/unmute,
block apply/remove). Specific routes are registered before the catch-all landing route. POSTs
are refused when an `Origin` header doesn't match `Host`. Block changes only work if the server
process is elevated, and removal needs a confirmation checkbox. Cached article Markdown is
rendered with raw HTML disabled.

## Architecture Notes

### Cross-platform considerations
- All path handling uses `pathlib.Path` — no hardcoded separators.
- `foci/block.py` detects `sys.platform` at runtime:
  - Windows: hosts at `C:\Windows\System32\drivers\etc\hosts`, elevation via `ctypes.windll`
  - macOS/Linux: hosts at `/etc/hosts`, elevation via `os.getuid() == 0`
- The web server needs port 80 for the hosts-file redirect to work. Port 80 requires admin on
  both platforms. The default dev port is 6366; production block use requires `--port 80`.
- ffmpeg must be installed separately (yt-dlp uses it to merge video+audio streams).

### Data flow
```
subscriptions.toml → foci feed poll → db.Item (unread)
                                    ↓
                    foci cache fetch-all → data/cache/articles/{id}.md
                                    ↓
                    foci tui / foci cache read → user reads article
                                    ↓
                    record_consumption() → db.DailyUsage

db.Item (video, unread) → foci queue add → db.QueueEntry (pending, eligible_at = now + 2h)
                                         ↓
                          foci queue download → yt-dlp → data/downloads/
```

### Key design decisions
- **Item expiry**: `expires_at` is set at ingest time (`now + item_expiry_days`). The `expire_items()`
  function archives by comparing against `now`. Queue-protected items are never auto-archived.
- **Minimum queue age**: enforced by `eligible_at` timestamp, not by a runtime check at download
  time. The web page and TUI both display remaining time from this field.
- **Daily budget**: a soft notice only — never a hard block. Counter lives in `db.DailyUsage`.
- **Mute**: stored in `db.Source.muted_until` (DB state, not config). Config controls subscription
  list; DB controls operational state.
- **Browser block**: uses `# --- foci begin ---` / `# --- foci end ---` markers so Foci's entries
  can be found and replaced/removed without touching anything else in the hosts file.

## Directory Layout

```
foci/
  CLAUDE.md
  README.md
  pyproject.toml
  .gitignore
  foci/
    __init__.py
    config.py           # Load/validate TOML config
    db.py               # Database schema (peewee + SQLite)
    block.py            # Hosts-file redirect management (cross-platform)
    cli.py              # `foci` CLI entry point (click)
    feeds/
      poller.py         # Fetch and ingest RSS/Atom/YouTube feeds
      normalizer.py     # Normalize feedparser entries to Item dicts
      maintenance.py    # Expiry, consumption tracking, mute helpers
      digest.py         # Weekly digest and per-source received/consumed stats
    service.py          # poll_and_maintain: shared by CLI, scheduler, web
    scheduler.py        # apscheduler periodic polling
    netbypass.py        # Foci's own fetches resolve blocked domains via real DNS
    cache/
      articles.py       # Article fetch + trafilatura extraction
      audio.py          # Podcast audio download (streamed from feed enclosure)
      cleanup.py        # Age-based deletion of cached files
    queue/
      downloader.py     # yt-dlp wrapper + queue state management
    ui/
      tui/
        app.py          # Textual TUI (Feed / Queue / Stats tabs + ReaderScreen)
        app.tcss        # TUI stylesheet
      web/
        app.py          # FastAPI landing page app
        templates/
          base.html, landing.html, read.html, listen.html, digest.html, manage.html
  data/                 # gitignored — machine-local
    foci.db
    cache/
    downloads/
  config/
    subscriptions.toml  # User's subscription list
    settings.toml       # App settings
    blocklist.toml      # Blocked + whitelisted domains
  tests/
    test_normalizer.py
    test_poller.py
    test_cache_articles.py
    test_cache_audio.py
    test_downloader.py
    test_block.py
    test_web.py
    test_maintenance.py
    test_cleanup.py
    test_digest.py
    test_scheduler.py
    test_tui.py
    test_web_actions.py
    test_netbypass.py
    conftest.py         # shared mem_db / tmp_settings fixtures
```

## Development Commands

```bash
# Run all tests (no network, no disk I/O beyond tmp)
pytest

# Run a specific test file
pytest tests/test_maintenance.py -v

# Syntax-check all Python files
python -c "
import ast, pathlib, sys
errors = []
for f in pathlib.Path('.').rglob('*.py'):
    if '.venv' in f.parts: continue
    try: ast.parse(f.read_text(encoding='utf-8'))
    except SyntaxError as e: errors.append(f'{f}: {e}')
print('OK' if not errors else '\n'.join(errors)); sys.exit(bool(errors))
"

# Run the TUI (normal dev use)
foci tui

# Run the web server on the dev port (no admin needed)
foci serve

# Run the web server on port 80 (admin needed, for block to work)
# Windows (Administrator terminal):
foci serve --port 80
# macOS:
sudo foci serve --port 80
```

## Tech Stack

| Layer | Choice | Rationale |
|---|---|---|
| Language | Python 3.11+ | yt-dlp, feedparser, and most relevant libs are Python-native |
| Database | SQLite via `peewee` | Local, zero-config, sufficient for personal scale |
| Feed parsing | `feedparser` | Battle-tested RSS/Atom/RDF parsing |
| Video download | `yt-dlp` | Best-in-class for YouTube and many other platforms |
| Article extraction | `trafilatura` | Clean reader-mode Markdown extraction |
| TUI | `textual` | Full-featured terminal UI with tabs, DataTable, MarkdownViewer |
| Web UI | `FastAPI` + `Jinja2` | Minimal server-rendered landing page; no JavaScript |
| Config | `tomllib` (stdlib) | Human-readable TOML; built into Python 3.11+ |

## Key Constraints

- Everything runs locally. No cloud services, no accounts, no external APIs beyond the feeds.
- No tracking, no analytics, no phoning home.
- Bandwidth is no longer a constraint (it used to be). Video format is capped at 720p by default
  as a preference, not a necessity; article caching exists to avoid re-visiting sites, not to save
  bandwidth.
- Prefer correctness and simplicity over cleverness. This is a personal tool.

## Planned / Future Features

- None queued. Ideas: per-item read timestamps (so "consumed over time" can be charted by day,
  not just by arrival window), and a backfill for audio URLs on items polled before audio support.
