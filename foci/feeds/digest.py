"""Weekly digest and per-source received-vs-consumed statistics."""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from foci import db


@dataclass
class SourceStats:
    source: db.Source
    received: int   # items that arrived in the window
    consumed: int   # of those, how many were read/watched/played
    unread: int     # of those, how many are still unread


@dataclass
class Digest:
    since: datetime.datetime
    days: int
    items: list[db.Item]            # everything that arrived, newest first
    by_source: list[SourceStats]    # sources that received at least one item, busiest first

    @property
    def received(self) -> int:
        return len(self.items)

    @property
    def consumed(self) -> int:
        return sum(1 for i in self.items if i.status == "read")

    @property
    def by_type(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.items:
            counts[item.media_type] = counts.get(item.media_type, 0) + 1
        return counts


def build_digest(days: int = 7, now: datetime.datetime | None = None) -> Digest:
    """What arrived in the last `days` days, and how much of it was consumed."""
    now = now or datetime.datetime.utcnow()
    since = now - datetime.timedelta(days=days)

    items = list(
        db.Item.select()
        .where(db.Item.fetched_at >= since)
        .order_by(db.Item.published_at.desc(), db.Item.fetched_at.desc())
    )

    stats: dict[int, SourceStats] = {}
    for item in items:
        st = stats.setdefault(
            item.source_id, SourceStats(source=item.source, received=0, consumed=0, unread=0)
        )
        st.received += 1
        if item.status == "read":
            st.consumed += 1
        elif item.status == "unread":
            st.unread += 1

    by_source = sorted(stats.values(), key=lambda s: (-s.received, s.source.name.lower()))
    return Digest(since=since, days=days, items=items, by_source=by_source)


def render_text(digest: Digest) -> str:
    """Plain-text rendering used by the CLI and the TUI."""
    if not digest.items:
        return f"Nothing arrived in the last {digest.days} days."

    types = ", ".join(f"{n} {t}" for t, n in sorted(digest.by_type.items()))
    lines = [
        f"Last {digest.days} days (since {digest.since:%Y-%m-%d})",
        "─" * 48,
        f"  Received:  {digest.received}  ({types})",
        f"  Consumed:  {digest.consumed}",
        "",
        "By source",
        "─" * 48,
    ]
    for st in digest.by_source:
        lines.append(
            f"  {st.source.name:<28}  {st.received:>3} received  "
            f"{st.consumed:>3} consumed  {st.unread:>3} unread"
        )
    return "\n".join(lines)
