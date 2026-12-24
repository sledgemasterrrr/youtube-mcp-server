import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from youtube_mcp import jobs, server
from youtube_mcp.api import YouTube
from youtube_mcp.auth import scopes
from youtube_mcp.config import Refused
from youtube_mcp.tools import fresh

DATA = b"0000ftypisom" + b"a" * 32


def case(profile, monkeypatch, letter="a", failure=""):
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
    (p.media / file).write_bytes(DATA)
    target = datetime.fromtimestamp(clock[0] + 7200, UTC).isoformat().replace("+00:00", "Z")
    args = dict(
        channel=channel,
        sha256=sha,
        publish_at=target,
        intent="NEW_PRODUCTION_PUBLIC_RELEASE",
        upload=dict(
            file=file,
            title="Northern ice",
            category_id="28",
            made_for_kids=False,
            synthetic_media=True,
        ),
    )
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
        if req.method == "POST":
            assert req.url.params["notifySubscribers"] == "false"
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
            assert req.content == DATA
            if failure == "lost":
                raise httpx.ReadTimeout("lost")
            if failure == "echo":
                status["privacyStatus"] = "public"
            if failure == "echo_time":
                status.pop("publishAt")
            if failure == "echo_owner":
                item["snippet"]["channelId"] = "wrong"
            if failure != "disclosure":
                status["containsSyntheticMedia"] = True
            return httpx.Response(201, json=item)
        if failure == "time":
            status["publishAt"] = "2020-01-01T00:00:00Z"
        if failure == "processed":
            status["uploadStatus"] = "processed"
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
