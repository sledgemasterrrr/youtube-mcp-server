"""Unregistered review of a native draft. Never creates an upload or a claim."""

import json
import re
import time
from datetime import datetime

from youtube_mcp.api import Json, YouTube
from youtube_mcp.config import VIDEO, require, secret
from youtube_mcp.media import opened
from youtube_mcp.tools.queue_review import check_etag, preserved


def review(api: YouTube, video: str, target: str, *, enabled: bool = False) -> Json:
    """Caller holds profile lock. Protected local evidence must come from independent issuers."""
    p = api.profile
    require(enabled is True and p.mode == "stage" and re.fullmatch(VIDEO, video))
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", target))
    pin = json.loads(secret(p.secrets / "native-origin.json"))
    require(
        pin["channel"] == p.channel
        and pin["video"] == video
        and pin["purpose"] == "verified_production_upload"
    )
    sha = pin["sha256"]
    require(re.fullmatch("[0-9a-f]{64}", sha))
    with opened(p.media, pin["file"]) as media:
        require(media.digest == sha)
        size = media.size
    census = json.loads(secret(p.secrets / "native-inventory.json"))
    require(census["complete"] is True and census["conflicts"] == [] and census["uncertain"] == [])
    require(census["never_public"] is True and census["unscheduled"] is True)
    require(
        census["target"] == target
        and census["sha256"] == sha
        and census["channel"] == p.channel
        and census["video"] == video
    )
    checked = census["checked"]
    require(type(checked) is int and checked <= time.time() < checked + 30)
    api.verify()
    result = api.read("videos", part="snippet,status,fileDetails", id=video)
    require(
        not result.get("nextPageToken")
        and isinstance(result["items"], list)
        and len(result["items"]) == 1
    )
    row = result["items"][0]
    check_etag(row["etag"])
    require(row["etag"] == census["etag"])
    snapshot = preserved(row, p.channel, video)
    require(snapshot == census["snapshot"])
    require(
        row["fileDetails"]["fileName"] == pin["file"]
        and row["fileDetails"]["fileSize"] == str(size)
    )
    status = row["status"]
    require(status["privacyStatus"] == "private" and "publishAt" not in status)
    require(
        type(pin["disclosure"]) is bool
        and status.get("containsSyntheticMedia") is pin["disclosure"]
    )
    require(not re.search(r"\b(test|fixture|sample|dummy|smoke)\b", row["snippet"]["title"], re.I))
    now = time.time()
    require(
        checked <= now < checked + 30 and datetime.fromisoformat(target).timestamp() > now + 3600
    )
    return dict(
        state="review_only",
        channel=p.channel,
        video=video,
        sha256=sha,
        etag=row["etag"],
        snapshot=snapshot,
        target=target,
        expires=checked + 30,
        executable=False,
    )
