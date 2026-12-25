"""Opt-in, one-shot scheduled insert. Never updates an existing video."""

import os
import re
import time
from datetime import datetime
from typing import Literal

import httpx
from pydantic import Field

from youtube_mcp import jobs, standing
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


class Delegated(Execute):
    proof: standing.Proof


def preview(p: Profile, request: Proposal) -> Json:
    require(p.fresh_enabled and request.channel == p.channel)
    require(request.notify_subscribers == (request.legacy_handoff_digest is not None))
    spec = request.upload
    require(spec.thumbnail is None and spec.file == f"release-{request.sha256}.mp4")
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
        live = verify_owned(api.owned(video_id), spec, target)
        if live["uploadStatus"] != "processed":
            return row
    except (Refused, httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        return row
    # No new Google write, approval, attempt, or retry; the original claim stays fenced.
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
    require(row["state"] == ("preview" if proof else "approved"))
    created = jobs.record(p, job)["created"] if proof else 0
    notify = plan["notify_subscribers"]
    require(type(notify) is bool)
    if notify:
        require(proof is None and re.fullmatch("[a-f0-9]{64}", plan["legacy_handoff_digest"]))
    else:
        require("legacy_handoff_digest" not in plan)
    require(plan["intent"] == "NEW_PRODUCTION_PUBLIC_RELEASE" and plan["privacy"] == "private")
    spec = Upload.model_validate(plan["metadata"])

    def guard() -> None:
        if notify:
            require(os.getenv("YT_LEGACY_NOTIFY_JOB") == job)
        require(time.time() < row["expires_unix"], "Approval expired")
        jobs.fresh_deadline(target)
        if proof:
            standing.guard(p, plan, proof, created)

    guard()
    with opened(p.media, spec.file) as video:
        require(
            video.digest == plan["video_sha256"]
            and spec.file == f"release-{video.digest}.mp4"
            and spec.thumbnail is None
        )
        api.verify()
        budget(p, 8)
        quota(p, "videos.insert")
        metadata = spec.metadata()
        metadata["status"]["publishAt"] = target
        guard()
        if proof:
            standing.reserve(p, plan, proof, created, video.digest)
        else:
            jobs.claim(p, job, "upload:" + video.digest, target)
        # From here even a timeout is an uncertain public commitment.
        uploaded = api.upload(video, metadata, guard=guard, notify_subscribers=notify)
        video_id = uploaded["id"]
        # The final PUT was admitted while fresh. Only reconcile its receipt from here.
        jobs.progress(p, job, video_id, "check_studio")
        if proof is None:
            guard()
        require(uploaded["snippet"]["channelId"] == p.channel)
        verify_status(uploaded["status"], spec, target)
        require(uploaded["status"]["containsSyntheticMedia"] is spec.synthetic_media)
        live = verify_owned(api.owned(video_id), spec, target)
        if proof is None:
            guard()
        result = (
            "scheduled_processed"
            if live["uploadStatus"] == "processed"
            else "scheduled_processing_unverified"
        )
        jobs.progress(p, job, video_id, result)
    return jobs.status(p, job)
