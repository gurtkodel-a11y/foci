"""Operations shared by the CLI, web UI, and scheduler."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from foci.config import Settings, Source as ConfigSource


@dataclass
class PollReport:
    results: dict[str, int] = field(default_factory=dict)  # source name -> new items (-1 = error)
    archived: int = 0
    cleaned: dict[str, int] = field(default_factory=dict)  # media type -> files removed

    @property
    def new_items(self) -> int:
        return sum(c for c in self.results.values() if c >= 0)

    @property
    def errors(self) -> int:
        return sum(1 for c in self.results.values() if c < 0)


def poll_and_maintain(
    settings: Settings,
    sources: list[ConfigSource],
    on_progress: Callable[[str], None] | None = None,
) -> PollReport:
    """
    Sync configured sources into the DB, poll them, archive expired items,
    and delete expired cached files. This is what `foci feed poll` runs.
    """
    from foci.cache.cleanup import clean_all  # noqa: PLC0415
    from foci.feeds.maintenance import expire_items  # noqa: PLC0415
    from foci.feeds.poller import poll_all, sync_sources  # noqa: PLC0415

    sync_sources(sources)
    report = PollReport(results=poll_all(settings, on_progress=on_progress))
    report.archived = expire_items(settings)
    report.cleaned = clean_all(settings)
    return report
