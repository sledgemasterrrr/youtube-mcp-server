"""Opt-in, one-shot scheduled insert and its exact optional thumbnail."""

import os
import re
import time
from datetime import datetime
from typing import Literal

import httpx
from pydantic import Field

from youtube_mcp import jobs, legacy_batch, standing
from youtube_mcp.api import Json, YouTube
from youtube_mcp.config import Profile, Refused, require
from youtube_mcp.media import opened
from youtube_mcp.tools.publishing import Input, Job, Upload, budget, future
from youtube_mcp.utils.quota import quota


class Proposal(Input):
    channel: str
    upload: Upload
    notify_subscribers: bool = Field(default=False, strict=True)
    legacy_handoff_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    publish_at: str = Field(max_length=32)
    intent: Literal["NEW_PRODUCTION_PUBLIC_RELEASE"]


class Execute(Job):
    channel: str
    publish_at: str
    confirm: Literal["SCHEDULE PUBLIC"]


class Legacy(Execute):
    decision: str
    reservation: Json


class Delegated(Execute):
    proof: standing.Proof


def thumbnail_digest(spec: Upload) -> str | None:
    if spec.thumbnail is None:
        return None
    match = re.fullmatch(r"thumbnail-([0-9a-f]{64})\.(jpg|png)", spec.thumbnail)
    if match is None:
        raise Refused("Use a content-addressed thumbnail filename")
    return match.group(1)


def check_thumbnail(p: Profile, spec: Upload) -> None:
    if spec.thumbnail is not None:
        digest = thumbnail_digest(spec)
        with opened(p.media, spec.thumbnail, image=True) as image:
            require(image.digest == digest, "Thumbnail changed")


def preview(p: Profile, request: Proposal) -> Json:
    require(p.fresh_enabled and request.channel == p.channel)
    require(request.notify_subscribers == (request.legacy_handoff_digest is not None))
    spec = request.upload
    require(spec.file == f"release-{request.sha256}.mp4")
    check_thumbnail(p, spec)
    require(not re.search(r"\b(test|fixture|smoke|dummy)\b", spec.title, re.I))
    target = future(request.publish_at)
    require(target == request.publish_at, "Use exact UTC seconds with Z")
    with opened(p.media, spec.file) as video:
        require(video.digest == request.sha256)
    jobs.fresh_deadline(target)
    return jobs.preview(
        p,
        "fresh",
        {
            "intent": request.intent,
            "metadata": spec.model_dump(),
            "video_sha256": request.sha256,
            "privacy": "private",
            "publish_at": target,
            "notify_subscribers": request.notify_subscribers,
            **(
                {"legacy_handoff_digest": request.legacy_handoff_digest}
                if request.notify_subscribers
                else {}
            ),
        },
    )


def verify_status(status: Json, spec: Upload, target: str) -> None:
    require(status["privacyStatus"] == "private")
    actual = datetime.fromisoformat(status["publishAt"])
    require(actual.tzinfo is not None and actual == datetime.fromisoformat(target))
    require(status["selfDeclaredMadeForKids"] is spec.made_for_kids)


def verify_owned(resource: Json, spec: Upload, target: str) -> Json:
    actual = resource["snippet"]
    require(isinstance(actual, dict))
    # YouTube omits the empty tags array. All other requested metadata is exact.
    require(
        all(
            actual.get(k, [] if k == "tags" else None) == value
            for k, value in spec.metadata()["snippet"].items()
        )
    )
    live: Json = resource["status"]
    verify_status(live, spec, target)
    require(live["uploadStatus"] in {"uploaded", "processed"})
    return live


def reconcile(api: YouTube, job: str) -> Json:
    """Confirm only a known upload's schedule; videos.list cannot verify disclosure."""
    p = api.profile
    row = jobs.status(p, job)
    plan = row["plan"]
    video_id = row["video_id"]
    if (
        plan["action"] != "fresh"
        or row["state"] not in {"check_studio", "scheduled_processing_unverified"}
        or not video_id
    ):
        return row
    try:
        target = plan["publish_at"]
        require(datetime.fromisoformat(target).timestamp() > time.time())
        require(plan["privacy"] == "private")
        spec = Upload.model_validate(plan["metadata"])
        if spec.thumbnail is not None:
            # Thumbnail completion is a separate explicit operation, never a status write.
            return row
        live = verify_owned(api.owned(video_id), spec, target)
        if live["uploadStatus"] != "processed":
            return row
    except (Refused, httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        return row
    # No new Google write, approval, attempt, or retry; the original claim stays fenced.
    jobs.progress(p, job, video_id, "scheduled_processed")
    return jobs.status(p, job)


def finish_thumbnail(api: YouTube, job: str) -> Json:
    """Apply only the exact thumbnail already bound to a submitted fresh job."""
    p = api.profile
    row = jobs.status(p, job)
    plan = row["plan"]
    video_id = row["video_id"]
    require(
        p.mode == "stage"
        and plan["action"] == "fresh"
        and plan["intent"] == "NEW_PRODUCTION_PUBLIC_RELEASE"
        and plan["privacy"] == "private"
        and video_id
    )
    spec = Upload.model_validate(plan["metadata"])
    digest = thumbnail_digest(spec)
    if spec.thumbnail is None or digest is None:
        raise Refused("Approved thumbnail required")
    if row["state"] == "scheduled_processed":
        return row
    require(row["state"] in {"check_studio", "scheduled_processing_unverified"})
    standing.image_guard(p, row)
    if jobs.thumbnail_attempted(p, job):
        # A lost response must not cause another image write or video upload.
        return row
    target = plan["publish_at"]
    require(datetime.fromisoformat(target).timestamp() > time.time())
    with opened(p.media, spec.thumbnail, image=True) as image:
        require(image.digest == digest, "Thumbnail changed")
        resource = api.owned(video_id, processing_details=True)
        live = verify_owned(resource, spec, target)
        processing = resource.get("processingDetails")
        if (
            live["uploadStatus"] != "processed"
            or not isinstance(processing, dict)
            or processing.get("processingStatus") != "succeeded"
        ):
            return row
        budget(p, 50)
        standing.image_guard(p, row)
        jobs.claim_thumbnail(p, job, video_id, digest)
        api.thumbnail(video_id, image)
        jobs.progress(p, job, video_id, "scheduled_processed")
    return jobs.status(p, job)


def execute(api: YouTube, request: Execute) -> Json:
    p, job = api.profile, request.job_id
    require(p.fresh_enabled and request.channel == p.channel)
    row = jobs.status(p, job)
    plan = row["plan"]
    target = request.publish_at
    require(plan["action"] == "fresh" and target == plan["publish_at"])
    if row["state"] in {"check_studio", "scheduled_processing_unverified", "scheduled_processed"}:
        return row
    proof = request.proof if isinstance(request, Delegated) else None
    batch = request if isinstance(request, Legacy) else None
    require(row["state"] == ("preview" if proof or batch else "approved"))
    created = jobs.record(p, job)["created"] if proof else 0
    notify = plan["notify_subscribers"]
    require(type(notify) is bool)
    if notify:
        require(proof is None and re.fullmatch("[a-f0-9]{64}", plan["legacy_handoff_digest"]))
    else:
        require(batch is None and "legacy_handoff_digest" not in plan)
    require(plan["intent"] == "NEW_PRODUCTION_PUBLIC_RELEASE" and plan["privacy"] == "private")
    spec = Upload.model_validate(plan["metadata"])

    def guard(*, continuing: bool = False) -> None:
        if batch:
            legacy_batch.guard(p, job, batch.decision, batch.reservation, continuing=continuing)
        if notify:
            require(os.getenv("YT_LEGACY_NOTIFY_JOB") == job)
        require(time.time() < row["expires_unix"], "Approval expired")
        jobs.fresh_deadline(target)
        if proof:
            standing.guard(p, plan, proof, created)

    guard()
    check_thumbnail(p, spec)
    with opened(p.media, spec.file) as video:
        require(video.digest == plan["video_sha256"] and spec.file == f"release-{video.digest}.mp4")
        api.verify()
        budget(p, 60 if spec.thumbnail else 8)
        quota(p, "videos.insert")
        metadata = spec.metadata()
        metadata["status"]["publishAt"] = target
        guard()
        if batch:
            legacy_batch.guard(p, job, batch.decision, batch.reservation, consume=True)
        elif proof:
            standing.reserve(p, plan, proof, created, video.digest)
        else:
            jobs.claim(p, job, "upload:" + video.digest, target)
        # From here even a timeout is an uncertain public commitment.
        if batch:
            uploaded = api.upload(
                video,
                metadata,
                guard=guard,
                notify_subscribers=notify,
                chunk_guard=lambda: guard(continuing=True),
            )
        else:
            uploaded = api.upload(video, metadata, guard=guard, notify_subscribers=notify)
        video_id = uploaded["id"]
        # The final PUT was admitted while fresh. Only reconcile its receipt from here.
        jobs.progress(p, job, video_id, "check_studio")
        if proof is None and batch is None:
            guard()
        require(uploaded["snippet"]["channelId"] == p.channel)
        verify_status(uploaded["status"], spec, target)
        require(uploaded["status"]["containsSyntheticMedia"] is spec.synthetic_media)
        live = verify_owned(api.owned(video_id), spec, target)
        if proof is None and batch is None:
            guard()
        result = (
            "scheduled_processed"
            if live["uploadStatus"] == "processed" and spec.thumbnail is None
            else "scheduled_processing_unverified"
        )
        jobs.progress(p, job, video_id, result)
    return jobs.status(p, job)
