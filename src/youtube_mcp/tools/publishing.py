"""Private upload followed by a separate, approved, future-only release."""

import re
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from youtube_mcp import jobs
from youtube_mcp.api import Json, YouTube
from youtube_mcp.config import VIDEO, Profile, require
from youtube_mcp.media import NAME, Media, opened
from youtube_mcp.utils.quota import quota


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Video(Input):
    video_id: str = Field(pattern=f"^{VIDEO}$")


class Job(Input):
    job_id: str = Field(pattern="^[0-9a-f]{64}$")


class DryRun(Input):
    publish_at: str = Field(max_length=32)


class Schedule(DryRun):
    stage_job_id: str = Field(pattern="^[0-9a-f]{64}$")


def clean(text: str) -> bool:
    return all(c not in "<>" and (c.isprintable() or c == "\n") for c in text)


def tag_size(tags: list[str]) -> int:
    return len(",".join(tags)) + 2 * sum(" " in t for t in tags)


class Upload(Input):
    file: str = Field(pattern=rf"^{NAME}\.mp4$")
    thumbnail: str | None = Field(default=None, pattern=rf"^{NAME}\.(jpg|png)$")
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    tags: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        default_factory=list, max_length=50
    )
    category_id: str = Field(pattern=r"^[1-9][0-9]{0,2}$")
    made_for_kids: bool
    synthetic_media: bool

    @model_validator(mode="after")
    def bounds(self) -> "Upload":
        require(clean(self.description) and len(self.description.encode()) <= 5000)
        require(all(t.strip() and clean(t) and "\n" not in t for t in [self.title, *self.tags]))
        require(len({t.casefold() for t in self.tags}) == len(self.tags))
        require(all(len(t) > 1 and t.strip() == t for t in self.tags))
        require(tag_size(self.tags) <= 500 and all("," not in t for t in self.tags))
        return self

    def metadata(self) -> Json:
        return {
            "snippet": {
                "title": self.title,
                "description": self.description,
                "categoryId": self.category_id,
                "tags": self.tags,
            },
            "status": {
                "privacyStatus": "private",
                "selfDeclaredMadeForKids": self.made_for_kids,
                "containsSyntheticMedia": self.synthetic_media,
            },
        }


def future(value: str) -> str:
    require(
        re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
            value,
        )
        and not value.endswith("-00:00"),
        "Supply RFC3339 seconds and a timezone",
    )
    target = datetime.fromisoformat(value).astimezone(UTC)
    require(target > datetime.now(UTC) + timedelta(minutes=5), "Allow more than five minutes")
    return target.isoformat().replace("+00:00", "Z")


def dry_run(p: Profile, request: DryRun) -> Json:
    return {
        "dry_run": True,
        "channel": p.channel,
        "privacyStatus": "private",
        "publishAt": future(request.publish_at),
        "google_calls": 0,
        "ownership_checked": False,
        "release_requested": False,
    }


def files(stack: ExitStack, p: Profile, spec: Upload) -> tuple[Media, Media | None]:
    video = stack.enter_context(opened(p.media, spec.file))
    image = (
        stack.enter_context(opened(p.media, spec.thumbnail, image=True)) if spec.thumbnail else None
    )
    return video, image


def preview_upload(p: Profile, spec: Upload) -> Json:
    with ExitStack() as stack:
        video, image = files(stack, p, spec)
        return jobs.preview(
            p,
            "stage",
            {
                "metadata": spec.model_dump(),
                "video_sha256": video.digest,
                "thumbnail_sha256": image.digest if image else None,
                "privacy": "private",
            },
        )


def private(resource: Json) -> Json:
    status: Json = resource["status"]
    require(status["privacyStatus"] == "private" and not status.get("publishAt"))
    require(status["uploadStatus"] in {"uploaded", "processed"})
    return status


def budget(p: Profile, needed: int) -> None:
    require(int(quota(p)["units_reserved"]) + needed <= p.units, "Insufficient readback budget")


def stage(api: YouTube, job: str, plan: Json) -> None:
    p = api.profile
    spec = Upload.model_validate(plan["metadata"])
    with ExitStack() as stack:
        video, image = files(stack, p, spec)
        require(
            video.digest == plan["video_sha256"]
            and (image.digest if image else None) == plan["thumbnail_sha256"],
            "Media changed",
        )
        api.verify()
        # Hold the profile lock and leave room for identity checks during token refresh.
        budget(p, (54 if image else 2) + 6)
        quota(p, "videos.insert")
        jobs.claim(p, job, "upload:" + video.digest)
        uploaded = api.upload(video, spec.metadata())
        video_id = uploaded["id"]
        jobs.progress(p, job, video_id, "check_studio")
        require(uploaded["snippet"]["channelId"] == p.channel)
        require(uploaded["status"]["privacyStatus"] == "private")
        require(uploaded["status"]["containsSyntheticMedia"] is spec.synthetic_media)
        status = private(api.owned(video_id))
        require(status["selfDeclaredMadeForKids"] is spec.made_for_kids)
        if image:
            api.thumbnail(video_id, image)
            private(api.owned(video_id))
        jobs.progress(p, job, video_id, "staged")


def schedulable(api: YouTube, stage_job: str) -> tuple[Json, Json]:
    state = jobs.status(api.profile, stage_job)
    require(state["state"] == "staged" and state["plan"]["action"] == "stage")
    video = api.owned(state["video_id"])
    expected = Upload.model_validate(state["plan"]["metadata"]).metadata()["snippet"]
    live = video["snippet"]
    require(
        all(live.get(k, [] if k == "tags" else "") == v for k, v in expected.items()),
        "Video metadata changed, check Studio",
    )
    status = private(video)
    require(status["uploadStatus"] == "processed", "Wait for processing in YouTube Studio")
    require(status["selfDeclaredMadeForKids"] is state["plan"]["metadata"]["made_for_kids"])
    require(video["etag"] and video["etag"] != "*")
    fields = (
        "privacyStatus",
        "license",
        "publicStatsViewable",
        "embeddable",
        "selfDeclaredMadeForKids",
    )
    preserved = {k: status[k] for k in fields}
    if "containsSyntheticMedia" in status:
        preserved["containsSyntheticMedia"] = status["containsSyntheticMedia"]
    return video, preserved


def preview_schedule(api: YouTube, request: Schedule) -> Json:
    target = future(request.publish_at)
    video, fields = schedulable(api, request.stage_job_id)
    return jobs.preview(
        api.profile,
        "schedule",
        {
            "stage_job_id": request.stage_job_id,
            "video_id": video["id"],
            "publish_at": target,
            "watch_url": "https://www.youtube.com/watch?v=" + video["id"],
            "metadata": jobs.status(api.profile, request.stage_job_id)["plan"]["metadata"],
            "etag": video["etag"],
            "preserve": fields,
        },
    )


def release(api: YouTube, job: str, plan: Json) -> None:
    p = api.profile
    video, fields = schedulable(api, plan["stage_job_id"])
    require(
        video["id"] == plan["video_id"]
        and video["etag"] == plan["etag"]
        and fields == plan["preserve"],
        "Video changed, preview again",
    )
    target = future(plan["publish_at"])
    budget(p, 52)
    quota(p, "videos.update")
    jobs.claim(p, job, "schedule:" + plan["stage_job_id"])
    api.schedule(video["id"], video["etag"], {**fields, "publishAt": future(target)})
    actual = api.owned(video["id"])["status"]
    require(
        actual["privacyStatus"] == "private"
        and datetime.fromisoformat(actual["publishAt"]) == datetime.fromisoformat(target)
    )
    require(all(actual.get(k) == v for k, v in fields.items() if k != "containsSyntheticMedia"))
    jobs.progress(p, job, video["id"], "scheduled")


def execute(api: YouTube, request: Job) -> Json:
    p = api.profile
    state = jobs.status(p, request.job_id)
    if state["state"] in {"check_studio", "scheduled", "staged"}:
        return state
    require(
        state["state"] == "approved" and state["expires_unix"] > time.time(),
        "Local operator approval required",
    )
    plan = state["plan"]
    if plan["action"] == "stage" and p.mode in {"stage", "schedule"}:
        stage(api, request.job_id, plan)
    else:
        require(p.mode == "schedule" and plan["action"] == "schedule")
        release(api, request.job_id, plan)
    return jobs.status(p, request.job_id)


def video_status(api: YouTube, video_id: str) -> Json:
    status = api.owned(video_id)["status"]
    return {
        "video_id": video_id,
        **{
            k: status.get(k)
            for k in ("privacyStatus", "publishAt", "uploadStatus", "selfDeclaredMadeForKids")
        },
    }
