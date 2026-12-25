"""Read-only review of a native draft. Never creates an upload or a claim."""

import json
import os
import re
import time
from datetime import datetime

from pydantic import Field

from youtube_mcp.api import Json, YouTube
from youtube_mcp.auth import PREFIX
from youtube_mcp.config import VIDEO, Profile, require, secret
from youtube_mcp.media import opened
from youtube_mcp.tools.publishing import Input
from youtube_mcp.tools.queue_review import check_etag, preserved


def disclosure(pin: Json, row: Json) -> Json:
    """Only protected origin/owner records supply evidence, never MCP arguments."""
    record = pin.get("disclosure", {})
    require(isinstance(record, dict) and pin.get("disclosure_etag") == row["etag"])
    require(set(record) == {"mode", "source", "value", "evidence"})
    require(
        type(record["value"]) is bool
        and isinstance(record["evidence"], str)
        and re.fullmatch("[0-9a-f]{64}", record["evidence"])
    )
    require(
        (record["mode"], record["source"])
        in (("preserve", "studio"), ("preserve", "write_receipt"), ("set", "owner_decision"))
    )
    # videos.list normally omits this field. Never derive an answer from absence.
    if "containsSyntheticMedia" in row["status"]:
        require(row["status"]["containsSyntheticMedia"] is record["value"])
    return dict(record)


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
    evidence = disclosure(pin, row)
    require(not re.search(r"\b(test|fixture|sample|dummy|smoke)\b", row["snippet"]["title"], re.I))
    now = time.time()
    require(
        checked <= now < checked + 30 and datetime.fromisoformat(target).timestamp() > now + 3600
    )
    return dict(
        state="review_only",
        disclosure=evidence,
        channel=p.channel,
        video=video,
        sha256=sha,
        etag=row["etag"],
        snapshot=snapshot,
        target=target,
        expires=checked + 30,
        executable=False,
    )


class Prepare(Input):
    channel: str
    video: str = Field(pattern=f"^{VIDEO}$")
    target: str = Field(max_length=20)


def enabled(p: Profile) -> bool:
    return p.mode == "stage" and os.environ.get("YT_NATIVE_REVIEW_CHANNEL") == p.channel


def capability(p: Profile) -> int:
    # Only a protected non-secret sidecar receipt. Never mount the management grant.
    try:
        raw = secret(p.secrets / "native-capability.json")
        receipt = json.loads(raw)
        checked = receipt["checked"]
        if (
            type(checked) is int
            and checked <= time.time() < checked + 30
            and receipt
            == dict(
                channel=p.channel,
                checked=checked,
                scopes=[PREFIX + "youtube.force-ssl"],
                purpose="verified-management-readback-v1",
            )
        ):
            return checked + 30
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return 0


def prepare(api: YouTube, request: Prepare) -> Json:
    p = api.profile
    require(enabled(p) and request.channel == p.channel)
    expiry = capability(p)
    if not expiry:
        return dict(channel=p.channel, state="blocked", management="unverified", executable=False)
    result = review(api, request.video, request.target, enabled=True)
    require(capability(p) == expiry and time.time() < min(expiry, result["expires"]))
    return {
        **result,
        "expires": min(expiry, result["expires"]),
        "management": "attested",
        "privacy": "private",
        "processing": "processed",
    }
