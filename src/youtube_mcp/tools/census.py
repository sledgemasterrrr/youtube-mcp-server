"""Short-lived, read-only inventory. The dispatcher holds the profile lock."""

import hashlib
import json
import os
import re
import secrets
import time
import unicodedata
from datetime import UTC, datetime

from pydantic import Field

from youtube_mcp.api import Json, YouTube
from youtube_mcp.config import VIDEO, Profile, require
from youtube_mcp.tools.publishing import Input
from youtube_mcp.tools.sync import schedule_evidence
from youtube_mcp.utils.quota import database

PAGE = 50
PLAYLIST_PAGES = 10
LOCAL_LIMIT = 1000
HEX = r"[0-9a-f]{64}"


class Request(Input):
    channel: str
    cursor: str | None = Field(default=None, pattern=f"^{HEX}$")


def enabled(p: Profile) -> bool:
    return p.mode == "stage" and os.getenv("YT_CENSUS_CHANNEL") == p.channel


def local(p: Profile) -> tuple[list[Json], list[Json], list[str]]:
    with database(p) as db:
        rows = db.execute(
            "SELECT id,plan,state,video,expires FROM jobs "
            "WHERE state!='preview' ORDER BY id LIMIT ?",
            (LOCAL_LIMIT + 1,),
        ).fetchall()
        keys = db.execute(
            "SELECT fingerprint FROM attempts ORDER BY fingerprint LIMIT ?", (LOCAL_LIMIT + 1,)
        ).fetchall()
        now = time.time()
    attempted = {row[0] for row in keys}
    reasons = []
    if len(rows) > LOCAL_LIMIT or len(keys) > LOCAL_LIMIT:
        reasons.append("local_limit")
    receipts: list[Json] = []
    known: dict[str, str] = {}
    for jid, raw, state, video, expires in rows[:LOCAL_LIMIT]:
        require(hashlib.sha256(raw.encode()).hexdigest() == jid)
        plan = json.loads(raw)
        action = plan["action"]
        require(action in ("stage", "schedule", "fresh") and plan["channel"] == p.channel)
        require(
            state
            in (
                "approved",
                "check_studio",
                "staged",
                "scheduled",
                "scheduled_processed",
                "scheduled_processing_unverified",
            )
        )
        media = plan.get("video_sha256")
        slot = plan.get("publish_at")
        if action == "schedule":
            require(re.fullmatch(HEX, plan["stage_job_id"]))
            key = "schedule:" + plan["stage_job_id"]
            video = video or plan["video_id"]
            require(video == plan["video_id"])
        else:
            require(re.fullmatch(HEX, media))
            key = "upload:" + media
        if action != "stage":
            require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", slot))
        if state != "approved":
            require(key not in known)
            known[key] = state
            if action == "fresh":
                require("fresh-slot:" + slot not in known)
                known["fresh-slot:" + slot] = state
        require(video is None or re.fullmatch(VIDEO, video))
        require(video or state in ("approved", "check_studio"))
        if (
            state == "approved"
            and action in ("stage", "fresh")
            and video is None
            and type(expires) is int
            and 0 < expires <= now
            and not reasons
            and key not in attempted
            and (action == "stage" or "fresh-slot:" + slot not in attempted)
        ):
            state = "expired_unsubmitted"
        receipts.append(
            dict(job=jid, action=action, state=state, video=video, media=media, slot=slot)
        )
    attempts: list[Json] = []
    for (key,) in keys[:LOCAL_LIMIT]:
        kind, _, value = key.partition(":")
        if kind == "fresh-slot":
            require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value))
        else:
            require(kind in ("upload", "schedule") and re.fullmatch(HEX, value))
        attempts.append(
            dict(
                kind=kind,
                fingerprint=hashlib.sha256(key.encode()).hexdigest(),
                media=value if kind == "upload" else None,
                slot=value if kind == "fresh-slot" else None,
                state=known.pop(key, "historical_unknown"),
            )
        )
    if known:
        reasons.append("missing_attempt")
    return receipts, attempts, reasons


def playlist_page(api: YouTube, playlist: str, token: str) -> tuple[list[str], str, int]:
    result = api.read(
        "playlistItems",
        part="contentDetails",
        playlistId=playlist,
        maxResults="50",
        **({"pageToken": token} if token else {}),
    )
    total = result["pageInfo"]["totalResults"]
    require(type(total) is int and total >= 0)
    require(type(result["items"]) is list and len(result["items"]) <= 50)
    ids = [item["contentDetails"]["videoId"] for item in result["items"]]
    require(all(re.fullmatch(VIDEO, x) for x in ids))
    nxt = result.get("nextPageToken", "")
    require(type(nxt) is str and len(nxt) <= 1024 and (not nxt or ids))
    return ids, nxt, total


def remote(api: YouTube, receipts: list[Json], reasons: list[str], deadline: float) -> list[Json]:
    api.verify()
    data = api.read("channels", mine="true", part="contentDetails", maxResults="2")
    require(not data.get("nextPageToken") and len(data["items"]) == 1)
    channel = data["items"][0]
    require(channel["id"] == api.profile.channel)
    playlist = channel["contentDetails"]["relatedPlaylists"]["uploads"]
    require(re.fullmatch(r"[-_a-zA-Z0-9]{1,100}", playlist))
    ids: dict[str, None] = {}
    tokens: set[str] = set()
    token = ""
    first = playlist_page(api, playlist, token)
    for i in range(PLAYLIST_PAGES):
        require(time.monotonic() < deadline and token not in tokens)
        tokens.add(token)
        page, token, total = first if not i else playlist_page(api, playlist, token)
        require(total == first[2])
        for vid in page:
            require(vid not in ids)
            ids[vid] = None
        if not token:
            break
    if token or len(ids) != first[2]:
        reasons.append("playlist_incomplete")
    for row in receipts:
        if row["video"]:
            ids[row["video"]] = None
    videos: list[Json] = []
    order = list(ids)
    for offset in range(0, len(order), 50):
        require(time.monotonic() < deadline)
        batch = order[offset : offset + 50]
        data = api.read("videos", part="snippet,status", id=",".join(batch))
        checked = datetime.now(UTC)
        require(type(data["items"]) is list and not data.get("nextPageToken"))
        missing = set(batch)
        for item in data["items"]:
            vid = item["id"]
            require(vid in missing and item["snippet"]["channelId"] == api.profile.channel)
            missing.remove(vid)
            status = item["status"]
            require(status["privacyStatus"] in ("public", "private", "unlisted"))
            require(
                status["uploadStatus"] in ("uploaded", "processed", "failed", "rejected", "deleted")
            )
            title = item["snippet"].get("title")
            require(isinstance(title, str) and title.strip())
            name = "".join(
                c for c in unicodedata.normalize("NFKC", title).casefold() if c.isalnum()
            )
            tag = item.get("etag")
            videos.append(
                dict(
                    id=vid,
                    titleKey=hashlib.sha256(name.encode()).hexdigest() if name else None,
                    absentRevision=(
                        hashlib.sha256(tag.encode()).hexdigest()
                        if isinstance(tag, str)
                        and tag
                        and "publishAt" not in status
                        and status["privacyStatus"] == "private"
                        and status["uploadStatus"] == "processed"
                        else None
                    ),
                    privacy=status["privacyStatus"],
                    processing=status["uploadStatus"],
                    schedule=schedule_evidence(status, checked),
                )
            )
        if missing and "missing_video" not in reasons:
            reasons.append("missing_video")
    if len(tokens) > 1:
        require(time.monotonic() < deadline and playlist_page(api, playlist, "") == first)
    return videos


# One scan per single-profile process. Cursor replay and restarts fail closed.
_scan: Json = {}


def page(api: YouTube, r: Request) -> Json:
    p = api.profile
    require(enabled(p) and p.channel == r.channel)
    started = time.monotonic()
    now = int(time.time())
    if r.cursor is None:
        require(not _scan or started >= _scan["deadline"])
        _scan.clear()
        _scan.update(deadline=started + 30)
        receipts, attempts, reasons = local(p)
        _scan["local_reasons"] = reasons.copy()
        try:
            videos = remote(api, receipts, reasons, started + 24)
        except Exception:
            videos = []
            reasons.append("provider_unverified")
        _scan.update(
            profile=p,
            checked=now,
            scan=secrets.token_hex(16),
            index=0,
            videos=videos,
            receipts=receipts,
            attempts=attempts,
            reasons=reasons,
        )
    else:
        require(_scan.get("profile") == p and _scan.get("cursor") == r.cursor)
        receipts, attempts, local_reasons = local(p)
        if (receipts, attempts, local_reasons) != (
            _scan["receipts"],
            _scan["attempts"],
            _scan["local_reasons"],
        ):
            _scan.clear()
            raise ValueError("Ledger changed")
    require(
        time.monotonic() < _scan["deadline"]
        and _scan["checked"] <= time.time() < _scan["checked"] + 30
    )
    fields = ("videos", "receipts", "attempts")
    index = _scan["index"]
    start = index * PAGE
    end = start + PAGE
    more = any(len(_scan[k]) > end for k in fields)
    cursor = secrets.token_hex(32) if more else None
    result = dict(
        channel=p.channel,
        scan=_scan["scan"],
        page=index,
        checked=_scan["checked"],
        complete=not more and not _scan["reasons"],
        reasons=_scan["reasons"],
        nextCursor=cursor,
        **{k: _scan[k][start:end] for k in fields},
    )
    if more:
        _scan.update(cursor=cursor, index=index + 1)
    else:
        deadline = _scan["deadline"]
        _scan.clear()
        _scan.update(deadline=deadline)
    return result
