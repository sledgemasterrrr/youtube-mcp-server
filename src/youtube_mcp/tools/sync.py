"""One bounded snapshot. No write methods, arbitrary filters or report URLs."""

import math
import re
import time
from datetime import UTC, datetime, timedelta

import httpx

from youtube_mcp.api import Json, ReadFailure, YouTube
from youtube_mcp.config import VIDEO, Refused, require
from youtube_mcp.tools.research import quoted
from youtube_mcp.utils.quota import PACIFIC, database, quota

METRICS = "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares,subscribersGained,subscribersLost"


def count(stats: Json, key: str) -> int | None:
    value = stats.get(key)
    if value is None:
        return None
    require(re.fullmatch(r"[0-9]{1,16}", value) and int(value) < 2**53)
    return int(value)


def inventory(api: YouTube, playlist: str) -> Json:
    require(re.fullmatch(r"[-_a-zA-Z0-9]{1,100}", playlist))
    ids: dict[str, str] = {}
    page = ""
    for _ in range(2):
        response = api.read(
            "playlistItems",
            part="contentDetails",
            playlistId=playlist,
            maxResults="25",
            **({"pageToken": page} if page else {}),
        )
        items = response["items"]
        require(isinstance(items, list) and len(items) <= 25)
        for item in items:
            vid = item["contentDetails"]["videoId"]
            require(re.fullmatch(VIDEO, vid) and vid not in ids)
            ids[vid] = "playlist"
        page = response.get("nextPageToken", "")
        require(isinstance(page, str) and len(page) <= 1024)
        if not page:
            break
    # Local staged receipts may precede the playlist. Never expose plans or job IDs.
    with database(api.profile) as db:
        receipts = (
            db.execute(
                """SELECT video FROM jobs WHERE state='staged'
            AND created>=? ORDER BY created DESC LIMIT 11""",
                (time.time() - 28 * 86400,),
            ).fetchall()
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
            ).fetchone()
            else []
        )
    for row in receipts[:10]:
        require(re.fullmatch(VIDEO, row[0]))
        ids.setdefault(row[0], "receipt")
    videos: dict[str, Json] = {}
    for offset in range(0, len(ids), 50):
        batch = list(ids)[offset : offset + 50]
        for v in api.read(
            "videos", part="snippet,statistics,status,contentDetails", id=",".join(batch)
        )["items"]:
            vid, s, stats = v["id"], v["snippet"], v.get("statistics", {})
            require(
                vid in batch and vid not in videos and s["channelId"] == api.profile.channel,
                "Channel identity mismatch",
            )
            published = datetime.fromisoformat(s["publishedAt"])
            require(published.tzinfo is not None)
            privacy = v["status"]["privacyStatus"]
            duration = v["contentDetails"]["duration"]
            require(
                privacy in ("public", "private", "unlisted")
                and re.fullmatch(r"P[0-9DTHMS]{1,30}", duration)
            )
            videos[vid] = dict(
                id=vid,
                source=ids[vid],
                title=quoted(s["title"]),
                privacy=privacy,
                publishedAt=published.astimezone(UTC).isoformat(),
                duration=duration,
                views=count(stats, "viewCount"),
                likes=count(stats, "likeCount"),
                comments=count(stats, "commentCount"),
            )
    incomplete = bool(page or len(receipts) > 10 or len(ids) != len(videos))
    return dict(
        state="incomplete" if incomplete else "ok" if videos else "empty",
        videos=list(videos.values()),
    )


def report(api: YouTube, dimension: str, start: str, end: str) -> Json:
    metrics = (
        "views,estimatedMinutesWatched" if dimension == "insightTrafficSourceType" else METRICS
    )
    try:
        data = api.read(
            "reports",
            ids="channel==MINE",
            startDate=start,
            endDate=end,
            dimensions=dimension,
            metrics=metrics,
            sort="day" if dimension == "day" else "-views",
            maxResults="51",
        )
        require([h["name"] for h in data["columnHeaders"]] == [dimension, *metrics.split(",")])
        rows = data.get("rows", [])
        require(isinstance(rows, list) and len(rows) <= 51)
        keys = set()
        for row in rows:
            require(isinstance(row, list) and len(row) == 1 + len(metrics.split(",")))
            key = row[0]
            require(isinstance(key, str) and key not in keys)
            keys.add(key)
            if dimension == "day":
                require(
                    start <= key <= end
                    and datetime.strptime(key, "%Y-%m-%d").date().isoformat() == key
                )
            else:
                require(re.fullmatch(VIDEO if dimension == "video" else "[A-Za-z0-9_]{1,64}", key))
            require(
                all(
                    type(v) in (int, float) and math.isfinite(v) and 0 <= v < 2**53 for v in row[1:]
                )
            )
        return dict(
            state="incomplete" if len(rows) > 50 else "ok" if rows else "empty", rows=rows[:50]
        )
    except (
        Refused,
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OverflowError,
    ) as e:
        return dict(state=reason(e), rows=[])


def reason(e: Exception) -> str:
    if isinstance(e, ReadFailure):
        return {400: "unsupported", 401: "auth", 403: "forbidden", 429: "quota"}.get(
            e.status, "transport"
        )
    if isinstance(e, httpx.HTTPError):
        return "transport"
    if isinstance(e, Refused):
        if str(e) in ("Google refresh failed, check consent", "Unexpected scope grant"):
            return "auth"
        if "budget" in str(e):
            return "quota"
        if str(e) == "Channel identity mismatch":
            return "identity"
    return "incomplete"


def snapshot(api: YouTube) -> Json:
    try:
        require(
            int(quota(api.profile)["units_reserved"]) + 137 <= api.profile.units,
            "Sync budget reached",
        )
        # One timestamp per profile, no API data. The dispatcher holds the profile lock.
        with database(api.profile) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS sync_limit (id INTEGER PRIMARY KEY, started REAL)"
            )
            now = time.time()
            last = db.execute("SELECT started FROM sync_limit WHERE id=1").fetchone()
            require(not last or now - last[0] >= 600, "Sync budget reached")
            db.execute("INSERT OR REPLACE INTO sync_limit VALUES (1,?)", (now,))
        api.verify()
        data = api.read(
            "channels", mine="true", part="snippet,statistics,contentDetails", maxResults="2"
        )
        require(
            len(data["items"]) == 1
            and not data.get("nextPageToken")
            and data["items"][0]["id"] == api.profile.channel,
            "Channel identity mismatch",
        )
        channel = data["items"][0]
        stats = channel["statistics"]
        meta = dict(
            title=quoted(channel["snippet"]["title"]),
            views=count(stats, "viewCount"),
            subscribers=None
            if stats.get("hiddenSubscriberCount", True)
            else count(stats, "subscriberCount"),
            publicVideos=count(stats, "videoCount"),
        )
        try:
            uploads = inventory(api, channel["contentDetails"]["relatedPlaylists"]["uploads"])
        except (Refused, httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as e:
            if reason(e) == "identity":
                raise
            uploads = dict(state=reason(e), videos=[])
        end = datetime.now(PACIFIC).date() - timedelta(days=1)
        start = str(end - timedelta(days=27))
        daily = report(api, "day", start, str(end))
        traffic = report(api, "insightTrafficSourceType", start, str(end))
        video_days = {}
        for i in range(5):
            day = str(end - timedelta(days=i))
            video_days[day] = report(api, "video", day, day)
            if video_days[day]["state"] not in ("ok", "empty", "incomplete"):
                break
        api.verify()
        return dict(
            state="verified",
            channel=api.profile.channel,
            metadata=meta,
            inventory=uploads,
            capturedAt=datetime.now(UTC).isoformat(),
            start=start,
            end=str(end),
            daily=daily,
            traffic=traffic,
            videoDays=video_days,
        )
    except (Refused, httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as e:
        return dict(state=reason(e))
