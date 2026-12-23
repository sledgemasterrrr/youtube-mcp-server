"""Local reservations per profile. The Google Cloud project remains authoritative."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from youtube_mcp.config import Profile, Refused, require

PACIFIC = ZoneInfo("America/Los_Angeles")
COST = {
    "playlistItems.list": 1,
    "channels.list": 1,
    "videos.list": 1,
    "videos.update": 50,
    "thumbnails.set": 50,
}


@contextmanager
def database(profile: Profile) -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(profile.state / "publisher.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS binding (id INTEGER PRIMARY KEY, channel TEXT)")
            db.execute("INSERT OR IGNORE INTO binding VALUES (1, ?)", (profile.channel,))
            require(
                db.execute("SELECT channel FROM binding WHERE id=1").fetchone()[0]
                == profile.channel,
                "State belongs to a different channel",
            )
            yield db
    finally:
        db.close()


def day() -> str:
    return datetime.now(UTC).astimezone(PACIFIC).date().isoformat()


def quota(profile: Profile, operation: str | None = None) -> dict[str, str | int]:
    with database(profile) as db:
        today = day()
        db.execute("""CREATE TABLE IF NOT EXISTS usage
                    (day TEXT PRIMARY KEY, units INTEGER, uploads INTEGER, searches INTEGER)""")
        db.execute("INSERT OR IGNORE INTO usage VALUES (?,0,0,0)", (today,))
        units, uploads, searches = db.execute(
            "SELECT units,uploads,searches FROM usage WHERE day=?", (today,)
        ).fetchone()
        if operation:
            if operation == "videos.insert":
                uploads += 1
            elif operation == "search.list":
                searches += 1
            else:
                units += COST[operation]
            if units > profile.units or uploads > profile.uploads or searches > profile.searches:
                raise Refused("Local daily API budget exhausted")
            db.execute(
                "UPDATE usage SET units=?, uploads=?, searches=? WHERE day=?",
                (units, uploads, searches, today),
            )
        return {
            "pacific_day": today,
            "units_reserved": units,
            "units_budget": profile.units,
            "searches_reserved": searches,
            "search_budget": profile.searches,
            "uploads_reserved": uploads,
            "upload_budget": profile.uploads,
        }
