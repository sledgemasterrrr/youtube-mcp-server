"""Offline native schedule review. No registration, approvals, grants or provider writes."""

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from youtube_mcp.api import Json
from youtube_mcp.config import CHANNEL, VIDEO, Refused, require
from youtube_mcp.jobs import canonical
from youtube_mcp.tools.sync import schedule_evidence


@dataclass(frozen=True)
class Source:
    """Trusted production inventory record pinned independently of the operator request."""

    channel: str
    video: str
    etag: str
    scheduled: str
    provenance: str


@dataclass(frozen=True)
class Change:
    source: Source
    title: str
    preserved_digest: str
    privacy: str
    target: str | None


@dataclass(frozen=True)
class Review:
    action: str
    changes: tuple[Change, ...]
    expires: datetime


def check_etag(value: object) -> None:
    require(
        isinstance(value, str)
        and re.fullmatch(r'"?[A-Za-z0-9_./+=-]{1,256}"?', value)
        and value.startswith('"') == value.endswith('"')
    )


def preserved(row: Json, channel: str, video: str) -> str:
    require(row["id"] == video and row["snippet"]["channelId"] == channel)
    status = row["status"]
    require(status["uploadStatus"] == "processed")
    require(status["license"] in ("youtube", "creativeCommon"))
    for key in ("embeddable", "publicStatsViewable", "selfDeclaredMadeForKids"):
        require(type(status[key]) is bool)
    snapshot = {
        "snippet": row["snippet"],
        "status": {k: v for k, v in status.items() if k not in {"privacyStatus", "publishAt"}},
    }
    return hashlib.sha256(canonical(snapshot).encode()).hexdigest()


def review(
    channel: str,
    action: str,
    sources: tuple[Source, ...],
    rows: list[Json],
    checked: datetime,
    now: datetime,
    *,
    target: str | None = None,
) -> Review:
    """Caller supplies an authenticated owned batch and its trusted observation time."""
    require(re.fullmatch(CHANNEL, channel))
    require(action in ("reschedule", "swap", "post_now", "trash"))
    require(len(sources) == len(rows) == (2 if action == "swap" else 1))
    require(len({s.video for s in sources}) == len({s.scheduled for s in sources}) == len(sources))
    require(
        checked.tzinfo is UTC
        and now.tzinfo is UTC
        and checked <= now < checked + timedelta(minutes=2)
    )
    require((target is not None) == (action == "reschedule"))
    changes = []
    for i, s in enumerate(sources):
        require(s.channel == channel and re.fullmatch(VIDEO, s.video))
        require(s.provenance == "owner_reviewed_production")
        check_etag(s.etag)
        matches = [row for row in rows if row["id"] == s.video]
        require(len(matches) == 1 and matches[0]["etag"] == s.etag)
        row = matches[0]
        digest = preserved(row, channel, s.video)
        live = schedule_evidence(row["status"], now)
        require(live["state"] == "scheduled" and live["publishAt"] == s.scheduled)
        require(datetime.fromisoformat(s.scheduled) > now + timedelta(minutes=15))
        desired = sources[1 - i].scheduled if action == "swap" else target
        if desired is not None:
            require(
                re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", desired
                )
            )
            require(
                desired != s.scheduled
                and datetime.fromisoformat(desired) > now + timedelta(minutes=15)
            )
        title = row["snippet"]["title"]
        require(isinstance(title, str) and 0 < len(title) <= 100 and title.isprintable())
        changes.append(
            Change(s, title, digest, "public" if action == "post_now" else "private", desired)
        )
    return Review(action, tuple(changes), checked + timedelta(minutes=2))


def recovery(plan: Review, rows: list[Json], checked: datetime) -> str:
    """Compare observations only. Never infer receipt, authorization or permission to retry."""
    if (
        len(rows) != len(plan.changes)
        or checked.tzinfo is not UTC
        or checked < plan.expires - timedelta(minutes=2)
    ):
        return "held"
    observed = []
    try:
        for change in plan.changes:
            s = change.source
            (row,) = (item for item in rows if item["id"] == s.video)
            require(preserved(row, s.channel, s.video) == change.preserved_digest)
            status = row["status"]
            live = schedule_evidence(status, checked)
            check_etag(row["etag"])
            if live.get("publishAt") == s.scheduled and row["etag"] == s.etag:
                observed.append(False)
                continue
            require(row["etag"] != s.etag)
            if plan.action == "trash":
                return (
                    "studio_confirmation_required"
                    if status["privacyStatus"] == "private" and "publishAt" not in status
                    else "held"
                )
            if plan.action == "post_now":
                require(status["privacyStatus"] == "public" and "publishAt" not in status)
            else:
                require(live["state"] == "scheduled" and live["publishAt"] == change.target)
            observed.append(True)
    except (KeyError, ValueError, TypeError, AttributeError, Refused):
        return "held"
    if all(observed):
        return "target_observed"
    return "partial_recovery" if any(observed) else "held"


def conditional_status(change: Change, owned: Json) -> Json:
    """Derive a status-only projection from an exact reviewed source. Never send here."""
    source = change.source
    require(source.provenance == "owner_reviewed_production")
    require(re.fullmatch(VIDEO, source.video) and re.fullmatch(CHANNEL, source.channel))
    require(
        re.fullmatch(r'"[A-Za-z0-9_./+=-]{1,256}"', source.etag) and owned["etag"] == source.etag
    )
    require(preserved(owned, source.channel, source.video) == change.preserved_digest)
    old = owned["status"]
    require(old["privacyStatus"] == "private" and old["publishAt"])
    require(
        (change.privacy == "private" and bool(change.target))
        or (change.privacy == "public" and change.target is None)
    )
    result = {
        k: old[k]
        for k in ("license", "embeddable", "publicStatsViewable", "selfDeclaredMadeForKids")
    }
    result["privacyStatus"] = change.privacy
    if change.target:
        result["publishAt"] = change.target
    return result
