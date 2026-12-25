import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from youtube_mcp import jobs, media, server
from youtube_mcp.api import YouTube
from youtube_mcp.auth import scopes
from youtube_mcp.config import Refused
from youtube_mcp.tools import fresh

DATA = b"0000ftypisom" + b"a" * 32
IMAGE = b"\xff\xd8\xff" + b"thumbnail-fixture"
IMAGE_SHA = hashlib.sha256(IMAGE).hexdigest()


def case(
    profile, monkeypatch, letter="a", failure="", *, intake=False, legacy=False, thumbnail=False
):
    clock = [1900000000]
    monkeypatch.setattr(time, "time", lambda: clock[0])

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock[0], tz)

    monkeypatch.setattr("youtube_mcp.tools.publishing.datetime", Clock)
    channel = "UC" + letter * 22
    p = replace(profile, mode="stage", channel=channel, fresh_channel=channel)
    sha = hashlib.sha256(DATA).hexdigest()
    file = f"release-{sha}.mp4"
    if intake:
        import base64

        from youtube_mcp.tools import intake as staging

        monkeypatch.setattr(staging, "ROOT", p.media)
        monkeypatch.setenv("YT_INTAKE_CHANNEL", channel)
        params = dict(channel=channel, sha256=sha, length=len(DATA))
        ticket = server.dispatch(p, "media_begin", params)["ticket"]
        params["ticket"] = ticket
        server.dispatch(
            p,
            "media_chunk",
            dict(**params, offset=0, checksum=sha, data=base64.b64encode(DATA).decode()),
        )
        assert server.dispatch(p, "media_finish", params)["state"] == "sealed"
    else:
        (p.media / file).write_bytes(DATA)
    target = (
        datetime.fromtimestamp(clock[0] + (3700 if failure == "chunk_lead" else 7200), UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    args = dict(
        channel=channel,
        sha256=sha,
        publish_at=target,
        intent="NEW_PRODUCTION_PUBLIC_RELEASE",
        upload=dict(
            file=file,
            title="Northern ice",
            category_id="28",
            description="Across the ice",
            tags=["snow", "ice"],
            made_for_kids=False,
            synthetic_media=True,
        ),
    )
    if failure in {"empty_tags", "reconcile", "reconcile_mismatch"}:
        args["upload"]["tags"] = []
    if thumbnail:
        name = f"thumbnail-{IMAGE_SHA}.jpg"
        (p.media / name).write_bytes(IMAGE)
        args["upload"]["thumbnail"] = name
    if legacy:
        args.update(notify_subscribers=True, legacy_handoff_digest="a" * 64)
    row = server.dispatch(p, "preview_fresh", args)
    request = fresh.Execute(
        job_id=row["job_id"], channel=channel, publish_at=target, confirm="SCHEDULE PUBLIC"
    )
    calls = []

    def send(req):
        calls.append(req.method)
        if req.url.path.endswith("/channels"):
            return httpx.Response(
                200, json={"items": [{"id": "wrong" if failure == "identity" else channel}]}
            )
        if req.url.path.endswith("/thumbnails/set"):
            assert thumbnail and req.method == "POST"
            assert req.url.params["videoId"] == "abcdefghijk"
            assert req.content == IMAGE and req.headers["Content-Type"] == "image/jpeg"
            if failure == "thumbnail_timeout":
                raise httpx.ReadTimeout("ambiguous thumbnail")
            return httpx.Response(
                200, json={"items": [{"default": {"url": "https://example.test"}}]}
            )
        if req.method == "POST":
            assert req.url.params["notifySubscribers"] == ("true" if legacy else "false")
            assert json.loads(req.content)["status"] == dict(
                privacyStatus="private",
                publishAt=target,
                selfDeclaredMadeForKids=False,
                containsSyntheticMedia=True,
            )
            if failure == "slow":
                clock[0] += 4000
            return httpx.Response(
                200,
                headers={
                    "location": "https://www.googleapis.com/upload/youtube/v3/videos?session=fake"
                },
            )
        status = dict(
            privacyStatus="private",
            publishAt=target,
            selfDeclaredMadeForKids=False,
            uploadStatus="uploaded",
        )
        item = dict(id="abcdefghijk", snippet=dict(channelId=channel), status=status)
        if req.method == "PUT":
            if failure in ("long_final", "expired_final", "long_lost"):
                if req.headers["Content-Range"].startswith("bytes 0-"):
                    assert req.content == DATA[:24]
                    clock[0] += 31 if failure == "expired_final" else 20
                    return httpx.Response(308, headers={"range": "bytes=0-23"})
                assert req.content == DATA[24:]
                clock[0] += 55
                if failure == "long_lost":
                    raise httpx.ReadTimeout("ambiguous")
                status["containsSyntheticMedia"] = True
                return httpx.Response(201, json=item)
            if failure in ("chunk_expiry", "chunk_lead"):
                assert req.content == DATA[:16]
                clock[0] += 900 if failure == "chunk_expiry" else 120
                return httpx.Response(308, headers={"range": "bytes=0-15"})
            assert req.content == DATA
            if failure == "lost":
                raise httpx.ReadTimeout("lost")
            if failure == "echo":
                status["privacyStatus"] = "public"
            if failure == "echo_time":
                status.pop("publishAt")
            if failure == "echo_owner":
                item["snippet"]["channelId"] = "wrong"
            if failure not in {"disclosure", "reconcile", "reconcile_mismatch"}:
                status["containsSyntheticMedia"] = True
            return httpx.Response(201, json=item)
        snippet = item["snippet"]
        snippet.update(
            title="Northern ice",
            description="Across the ice",
            categoryId="28",
            tags=["snow", "ice"],
        )
        if failure.startswith("missing:"):
            snippet.pop(failure.split(":")[1])
        if failure.startswith("changed:"):
            key = failure.split(":")[1]
            snippet[key] = ["ice", "snow"] if key == "tags" else "edited"
        if failure == "time":
            status["publishAt"] = "2020-01-01T00:00:00Z"
        if failure in {"empty_tags", "reconcile", "reconcile_mismatch"}:
            snippet.pop("tags")
        if failure == "reconcile_mismatch":
            snippet["description"] = "changed"
        if failure in {"processed", "empty_tags", "reconcile", "reconcile_mismatch"} or thumbnail:
            status["uploadStatus"] = "processed"
        if "processingDetails" in req.url.params.get("part", ""):
            item["processingDetails"] = {
                "processingStatus": "processing" if failure == "thumbnail_pending" else "succeeded"
            }
            if failure == "thumbnail_wrong_owner":
                item["snippet"]["channelId"] = "wrong"
        return httpx.Response(200, json={"items": [item]})

    api = YouTube(p, httpx.Client(transport=httpx.MockTransport(send)))
    api.expiry = clock[0] + 20000
    return p, api, request, args, calls, clock


@pytest.mark.parametrize("letter", ["a", "b", "c"])
def test_insert(profile, monkeypatch, letter):
    p, api, r, args, calls, _ = case(profile, monkeypatch, letter)
    assert scopes(p) == scopes(replace(p, fresh_channel=""))
    assert "preview_fresh" not in server.catalog(replace(p, fresh_channel=""))
    with pytest.raises(Refused):
        fresh.execute(api, r)
    jobs.approve(p, r.job_id)
    with pytest.raises(Refused):
        fresh.execute(api, r.model_copy(update={"channel": "wrong"}))
    assert fresh.execute(api, r)["state"] == "scheduled_processing_unverified"
    assert fresh.execute(api, r)["video_id"] == "abcdefghijk"
    assert calls.count("POST") == calls.count("PUT") == 1
    args["upload"]["title"] = "Different title"
    other = server.dispatch(p, "preview_fresh", args)
    jobs.approve(p, other["job_id"])
    with pytest.raises(Refused):
        fresh.execute(api, r.model_copy(update={"job_id": other["job_id"]}))
    assert calls.count("POST") == 1


@pytest.mark.parametrize(
    "failure", ["lost", "echo", "echo_time", "echo_owner", "time", "disclosure", "slow"]
)
def test_held(profile, monkeypatch, failure):
    p, api, r, _, calls, _ = case(profile, monkeypatch, failure=failure)
    jobs.approve(p, r.job_id)
    with pytest.raises((Refused, httpx.ReadTimeout, KeyError)):
        fresh.execute(api, r)
    assert fresh.execute(api, r)["state"] == "check_studio"
    assert calls.count("POST") == 1 and calls.count("PUT") == int(failure != "slow")


def test_expiry(profile, monkeypatch):
    p, api, r, args, calls, clock = case(profile, monkeypatch)
    for bad in ["2020-01-01T00:00:00Z", "2030-03-17T17:46:40", "2030-03-17T17:46:40-00:00"]:
        with pytest.raises(Refused):
            server.dispatch(p, "preview_fresh", {**args, "publish_at": bad})
    jobs.approve(p, r.job_id)
    clock[0] += 901
    with pytest.raises(Refused):
        fresh.execute(api, r)
    with pytest.raises(Refused):
        jobs.approve(p, r.job_id)
    assert not calls


@pytest.mark.parametrize(
    "failure", ["identity", "processed", "deadline", "modified", "test-card", "other-mode"]
)
def test_boundaries(profile, monkeypatch, failure):
    p, api, r, args, calls, clock = case(profile, monkeypatch, failure=failure)
    if failure == "test-card":
        args["upload"]["title"] = "Private test card"
        with pytest.raises(Refused):
            server.dispatch(p, "preview_fresh", args)
        return
    if failure == "other-mode":
        with pytest.raises(Refused):
            jobs.approve(replace(p, mode="schedule"), r.job_id)
        return
    if failure == "deadline":
        clock[0] += 3600
        with pytest.raises(Refused):
            jobs.approve(p, r.job_id)
        return
    jobs.approve(p, r.job_id)
    if failure == "processed":
        assert fresh.execute(api, r)["state"] == "scheduled_processed"
        return
    if failure == "modified":
        (p.media / args["upload"]["file"]).write_bytes(DATA + b"extra")
    with pytest.raises(Refused):
        fresh.execute(api, r)
    assert "POST" not in calls


@pytest.mark.parametrize("kind", ["changed", "missing"])
@pytest.mark.parametrize("field", ["title", "description", "categoryId", "tags"])
def test_owned_metadata(profile, monkeypatch, kind, field):
    p, api, r, _, calls, _ = case(profile, monkeypatch, failure=f"{kind}:{field}")
    jobs.approve(p, r.job_id)
    with pytest.raises(Refused):
        fresh.execute(api, r)
    assert fresh.execute(api, r)["state"] == "check_studio"
    assert calls.count("PUT") == 1


@pytest.mark.parametrize("failure", ["chunk_expiry", "chunk_lead"])
def test_between_chunks(profile, monkeypatch, failure):
    monkeypatch.setattr(media, "CHUNK", 16)
    p, api, r, _, calls, _ = case(profile, monkeypatch, failure=failure)
    jobs.approve(p, r.job_id)
    with pytest.raises(Refused):
        fresh.execute(api, r)
    assert fresh.execute(api, r)["state"] == "check_studio"
    assert calls.count("PUT") == 1


def test_slot_after_timeout(profile, monkeypatch):
    p, api, r, args, calls, _ = case(profile, monkeypatch, failure="lost")
    jobs.approve(p, r.job_id)
    with pytest.raises(httpx.ReadTimeout):
        fresh.execute(api, r)
    data = DATA + b"other"
    args["sha256"] = hashlib.sha256(data).hexdigest()
    args["upload"]["file"] = "release-" + args["sha256"] + ".mp4"
    (p.media / args["upload"]["file"]).write_bytes(data)
    second = server.dispatch(p, "preview_fresh", args)["job_id"]
    jobs.approve(p, second)
    with pytest.raises(Refused):
        fresh.execute(api, r.model_copy(update={"job_id": second}))
    assert calls.count("POST") == 1


@pytest.mark.parametrize("stage_first", [True, False])
def test_shared_media_fence(profile, monkeypatch, stage_first):
    p, api, r, args, calls, _ = case(profile, monkeypatch)
    stage = server.dispatch(p, "preview_upload", args["upload"])["job_id"]
    jobs.approve(p, stage)
    jobs.approve(p, r.job_id)
    if stage_first:
        jobs.claim(p, stage, "upload:" + args["sha256"])
        with pytest.raises(Refused):
            fresh.execute(api, r)
        assert "POST" not in calls
    else:
        fresh.execute(api, r)
        with pytest.raises(Refused):
            jobs.claim(p, stage, "upload:" + args["sha256"])
        assert calls.count("POST") == 1


def test_no_legacy_or_disabled_execution(profile, monkeypatch):
    p, api, r, _, calls, _ = case(profile, monkeypatch)
    jobs.approve(p, r.job_id)
    with pytest.raises(Refused):
        server.dispatch(p, "execute_approved", {"job_id": r.job_id})
    disabled = replace(p, fresh_channel="")
    with pytest.raises(Refused):
        server.dispatch(disabled, "execute_fresh", r.model_dump())
    api.profile = disabled
    with pytest.raises(Refused):
        fresh.execute(api, r)
    assert calls == []


def test_legacy_notifications(profile, monkeypatch):
    p, api, r, args, calls, _ = case(profile, monkeypatch, legacy=True)
    plan = jobs.status(p, r.job_id)["plan"]
    assert plan["notify_subscribers"] is True and plan["legacy_handoff_digest"] == "a" * 64
    for field in ("notify_subscribers", "legacy_handoff_digest"):
        with pytest.raises(Refused):
            server.dispatch(p, "preview_fresh", {k: v for k, v in args.items() if k != field})
    other = server.dispatch(p, "preview_fresh", {**args, "legacy_handoff_digest": "b" * 64})
    assert other["job_id"] != r.job_id
    monkeypatch.setenv("YT_LEGACY_NOTIFY_JOB", r.job_id)
    with pytest.raises(Refused):
        fresh.execute(api, r)
    jobs.approve(p, r.job_id)
    monkeypatch.setenv("YT_LEGACY_NOTIFY_JOB", other["job_id"])
    with pytest.raises(Refused):
        fresh.execute(api, r)
    assert not calls
    monkeypatch.setenv("YT_LEGACY_NOTIFY_JOB", r.job_id)
    assert fresh.execute(api, r)["state"] == "scheduled_processing_unverified"
    fresh.execute(api, r)
    assert calls.count("POST") == 1


def test_empty_tags_omitted(profile, monkeypatch):
    p, api, r, _, calls, _ = case(profile, monkeypatch, failure="empty_tags")
    jobs.approve(p, r.job_id)
    assert fresh.execute(api, r)["state"] == "scheduled_processed"
    assert calls.count("POST") == calls.count("PUT") == 1


@pytest.mark.parametrize("failure", ["reconcile", "reconcile_mismatch", "lost", "disclosure"])
def test_status_reconciles_known_processed_only(profile, monkeypatch, failure):
    p, api, r, _, calls, clock = case(profile, monkeypatch, failure=failure)
    jobs.approve(p, r.job_id)
    with pytest.raises((Refused, KeyError, httpx.ReadTimeout)):
        fresh.execute(api, r)
    # Approval may expire after submission. No disclosure is independently read back.
    clock[0] += 901
    monkeypatch.setattr(server, "YouTube", lambda *_: api)
    before = list(calls)
    result = server.dispatch(p, "job_status", {"job_id": r.job_id})
    assert result["state"] == ("scheduled_processed" if failure == "reconcile" else "check_studio")
    assert (result["video_id"] is None) == (failure == "lost")
    assert calls.count("POST") == calls.count("PUT") == 1
    assert all(method == "GET" for method in calls[len(before) :])
    assert jobs.status(p, r.job_id) == result
    assert server.dispatch(p, "job_status", {"job_id": r.job_id})["state"] == result["state"]
    assert calls.count("POST") == calls.count("PUT") == 1


def test_fresh_thumbnail_pinned_after_processing(profile, monkeypatch):
    p, api, r, args, calls, clock = case(profile, monkeypatch, thumbnail=True)
    jobs.approve(p, r.job_id)
    result = fresh.execute(api, r)
    assert result["state"] == "scheduled_processing_unverified"
    assert "thumbnail_sha256" not in result
    assert fresh.reconcile(api, r.job_id) == result
    assert calls.count("POST") == calls.count("PUT") == 1
    # Complete through an explicit operation after the original approval window, even if
    # fresh-upload admission has been disarmed. No new upload is ever permitted here.
    clock[0] += 901
    disabled = replace(p, fresh_channel="")
    api.profile = disabled
    monkeypatch.setattr(server, "YouTube", lambda *_: api)
    result = server.dispatch(disabled, "finish_fresh_thumbnail", {"job_id": r.job_id})
    assert result["state"] == "scheduled_processed"
    assert result["thumbnail_sha256"] == IMAGE_SHA
    assert result["plan"]["metadata"]["thumbnail"] == args["upload"]["thumbnail"]
    assert server.dispatch(disabled, "job_status", {"job_id": r.job_id}) == result
    assert server.dispatch(disabled, "finish_fresh_thumbnail", {"job_id": r.job_id}) == result
    assert calls.count("POST") == 2 and calls.count("PUT") == 1


@pytest.mark.parametrize(
    "failure", ["thumbnail_pending", "thumbnail_wrong_owner", "thumbnail_timeout"]
)
def test_thumbnail_completion_holds_without_repeat(profile, monkeypatch, failure):
    p, api, r, _, calls, _ = case(profile, monkeypatch, failure=failure, thumbnail=True)
    jobs.approve(p, r.job_id)
    pending = fresh.execute(api, r)
    if failure == "thumbnail_pending":
        assert fresh.finish_thumbnail(api, r.job_id) == pending
        assert calls.count("POST") == 1
    elif failure == "thumbnail_wrong_owner":
        with pytest.raises(Refused):
            fresh.finish_thumbnail(api, r.job_id)
        assert calls.count("POST") == 1
    else:
        with pytest.raises(httpx.ReadTimeout):
            fresh.finish_thumbnail(api, r.job_id)
        assert calls.count("POST") == 2
        assert fresh.finish_thumbnail(api, r.job_id) == pending
        assert calls.count("POST") == 2
    assert fresh.reconcile(api, r.job_id) == pending
    assert "thumbnail_sha256" not in jobs.status(p, r.job_id)
    assert calls.count("PUT") == 1


@pytest.mark.parametrize("changed_after_upload", [False, True])
def test_thumbnail_hash_must_still_match(profile, monkeypatch, changed_after_upload):
    p, api, r, args, calls, _ = case(profile, monkeypatch, thumbnail=True)
    jobs.approve(p, r.job_id)
    if changed_after_upload:
        assert fresh.execute(api, r)["state"] == "scheduled_processing_unverified"
    (p.media / args["upload"]["thumbnail"]).write_bytes(IMAGE + b"changed")
    with pytest.raises(Refused):
        if changed_after_upload:
            fresh.finish_thumbnail(api, r.job_id)
        else:
            fresh.execute(api, r)
    assert calls.count("POST") == calls.count("PUT") == int(changed_after_upload)
    assert "thumbnail_sha256" not in jobs.status(p, r.job_id)


def test_thumbnail_preview_requires_content_address(profile, monkeypatch):
    p, _, _, args, calls, _ = case(profile, monkeypatch, thumbnail=True)
    (p.media / "arbitrary.jpg").write_bytes(IMAGE)
    args["upload"]["thumbnail"] = "arbitrary.jpg"
    with pytest.raises(Refused):
        server.dispatch(p, "preview_fresh", args)
    name = f"thumbnail-{'a' * 64}.jpg"
    (p.media / name).write_bytes(IMAGE)
    args["upload"]["thumbnail"] = name
    with pytest.raises(Refused):
        server.dispatch(p, "preview_fresh", args)
    assert calls == []
