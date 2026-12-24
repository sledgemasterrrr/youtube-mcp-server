"""Opt-in, one-shot scheduled insert. Never updates an existing video."""

import re
import time
from datetime import datetime
from typing import Literal

from pydantic import Field

from youtube_mcp import jobs, standing
from youtube_mcp.api import Json, YouTube
from youtube_mcp.config import Profile, require
from youtube_mcp.media import opened
from youtube_mcp.tools.publishing import Input, Job, Upload, budget, future
from youtube_mcp.utils.quota import quota


class Proposal(Input):
    channel: str
    upload: Upload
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
            "notify_subscribers": False,
        },
    )


def verify_status(status: Json, spec: Upload, target: str) -> None:
    require(status["privacyStatus"] == "private")
    actual = datetime.fromisoformat(status["publishAt"])
    require(actual.tzinfo is not None and actual == datetime.fromisoformat(target))
    require(status["selfDeclaredMadeForKids"] is spec.made_for_kids)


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
    require(
        plan["intent"] == "NEW_PRODUCTION_PUBLIC_RELEASE"
        and plan["privacy"] == "private"
        and plan["notify_subscribers"] is False
    )
    spec = Upload.model_validate(plan["metadata"])

    def guard() -> None:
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
        uploaded = api.upload(video, metadata, guard=guard)
        video_id = uploaded["id"]
        # The final PUT was admitted while fresh. Only reconcile its receipt from here.
        jobs.progress(p, job, video_id, "check_studio")
        if proof is None:
            guard()
        require(uploaded["snippet"]["channelId"] == p.channel)
        verify_status(uploaded["status"], spec, target)
        require(uploaded["status"]["containsSyntheticMedia"] is spec.synthetic_media)
        owned = api.owned(video_id)
        # Absent fields (even empty tags) are unverifiable. Preserve exact order and text.
        actual = owned["snippet"]
        require(isinstance(actual, dict))
        require(all(actual.get(k) == value for k, value in spec.metadata()["snippet"].items()))
        live = owned["status"]
        verify_status(live, spec, target)
        require(live["uploadStatus"] in {"uploaded", "processed"})
        if proof is None:
            guard()
        result = (
            "scheduled_processed"
            if live["uploadStatus"] == "processed"
            else "scheduled_processing_unverified"
        )
        jobs.progress(p, job, video_id, result)
    return jobs.status(p, job)
