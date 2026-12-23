import json
from dataclasses import replace

import httpx
import pytest
from pydantic import ValidationError

from youtube_mcp import jobs
from youtube_mcp.api import DATA, UPLOAD, YouTube
from youtube_mcp.config import Refused
from youtube_mcp.tools import publishing as pub

VID = "v" * 11
FUTURE = "2099-02-01T10:00:00-07:00"


class Fake:
    def __init__(self, p):
        self.channel = p.channel
        self.video = {
            "id": VID,
            "etag": "current",
            "snippet": {
                "channelId": p.channel,
                "title": "Test cut",
                "description": "",
                "categoryId": "22",
            },
            "status": {
                "privacyStatus": "private",
                "uploadStatus": "processed",
                "embeddable": True,
                "publicStatsViewable": False,
                "license": "creativeCommon",
                "selfDeclaredMadeForKids": True,
            },
        }
        self.writes = []
        self.fail = False
        self.apply = True
        self.location = UPLOAD + "videos?upload_id=disposable"

    def __call__(self, r):
        assert r.headers["Authorization"] == "Bearer disposable"
        if r.method == "GET":
            if r.url.path.endswith("channels"):
                assert r.url.params["mine"] == "true"
                return httpx.Response(200, json={"items": [{"id": self.channel}]})
            assert r.url.params["id"] == VID
            return httpx.Response(200, json={"items": [self.video]})
        self.writes.append(r)
        if r.method == "POST" and r.url.path.endswith("/videos"):
            return httpx.Response(200, headers={"location": self.location})
        if r.method == "PUT" and str(r.url) == self.location:
            if self.fail:
                raise httpx.ReadTimeout("not for logs")
            return httpx.Response(
                201,
                json={
                    **self.video,
                    "status": {**self.video["status"], "containsSyntheticMedia": False},
                },
            )
        if r.method == "POST" and r.url.path.endswith("thumbnails/set"):
            return httpx.Response(200, json={"items": [{}]})
        assert str(r.url) == DATA + "videos?part=status" and r.headers["if-match"] == "current"
        status = json.loads(r.content)["status"]
        assert status["privacyStatus"] == "private" and status["license"] == "creativeCommon"
        assert status["publicStatsViewable"] is False and status["embeddable"]
        if self.apply:
            self.video["status"].update(status)
        return httpx.Response(200, json={"id": VID})


@pytest.fixture
def scenario(profile, monkeypatch):
    fake = Fake(profile)
    (profile.media / "cut.mp4").write_bytes(b"1234ftypmp42")
    (profile.media / "cover.jpg").write_bytes(b"\xff\xd8\xffimage")
    spec = pub.Upload(
        file="cut.mp4",
        thumbnail="cover.jpg",
        title="Test cut",
        category_id="22",
        made_for_kids=True,
        synthetic_media=False,
    )
    monkeypatch.setattr("youtube_mcp.api.access", lambda *_: ("disposable", 1e12))
    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        api = YouTube(profile, client)
        stage = pub.Job(job_id=pub.preview_upload(profile, spec)["job_id"])
        yield fake, api, stage, spec


def staged(scenario):
    fake, api, stage, _ = scenario
    jobs.approve(api.profile, stage.job_id)
    assert pub.execute(api, stage)["state"] == "staged"
    assert len(fake.writes) == 3
    assert json.loads(fake.writes[0].content)["status"] == {
        "privacyStatus": "private",
        "selfDeclaredMadeForKids": True,
        "containsSyntheticMedia": False,
    }
    assert pub.execute(api, stage)["video_id"] == VID
    preview = pub.preview_schedule(api, pub.Schedule(stage_job_id=stage.job_id, publish_at=FUTURE))
    assert len(fake.writes) == 3
    return pub.Job(job_id=preview["job_id"])


def test_two_approvals(scenario):
    fake, api, stage, _ = scenario
    with pytest.raises(Refused):
        pub.execute(api, stage)
    assert not fake.writes
    schedule = staged(scenario)
    with pytest.raises(Refused):
        pub.execute(api, schedule)
    jobs.approve(api.profile, schedule.job_id)
    assert pub.execute(api, schedule)["state"] == "scheduled"
    assert pub.execute(api, schedule)["state"] == "scheduled"
    assert fake.video["status"]["publishAt"] == "2099-02-01T17:00:00Z"
    assert len(fake.writes) == 4


@pytest.mark.parametrize(
    "change", ["channel", "owner", "etag", "privacy", "processing", "readback", "title"]
)
def test_recheck_release(scenario, change):
    fake, api, _, _ = scenario
    schedule = staged(scenario)
    jobs.approve(api.profile, schedule.job_id)
    if change == "channel":
        fake.channel = "UC" + "x" * 22
    elif change == "owner":
        fake.video["snippet"]["channelId"] = "UC" + "x" * 22
    elif change == "etag":
        fake.video["etag"] = "new"
    elif change == "privacy":
        fake.video["status"]["privacyStatus"] = "public"
    elif change == "processing":
        fake.video["status"]["uploadStatus"] = "rejected"
    elif change == "title":
        fake.video["snippet"]["title"] = "changed"
    else:
        fake.apply = False
    with pytest.raises((Refused, KeyError)):
        pub.execute(api, schedule)
    assert len(fake.writes) == (4 if change == "readback" else 3)


@pytest.mark.parametrize("tamper", ["channel", "media", "thumbnail", "session", "budget"])
def test_never_send_unapproved_bytes(scenario, tamper):
    fake, api, stage, _ = scenario
    jobs.approve(api.profile, stage.job_id)
    if tamper == "channel":
        fake.channel = "another"
    elif tamper == "session":
        fake.location = "https://example.invalid/"
    elif tamper == "budget":
        api.profile = replace(api.profile, units=52)
    else:
        file = api.profile.media / ("cut.mp4" if tamper == "media" else "cover.jpg")
        file.write_bytes(file.read_bytes() + b"changed")
    with pytest.raises(Refused):
        pub.execute(api, stage)
    assert len(fake.writes) == int(tamper == "session")


def test_restart_after_ambiguous_upload(scenario):
    fake, api, stage, spec = scenario
    fake.fail = True
    jobs.approve(api.profile, stage.job_id)
    with pytest.raises(httpx.ReadTimeout):
        pub.execute(api, stage)
    new = YouTube(replace(api.profile), api.http)
    assert pub.execute(new, stage)["state"] == "check_studio"
    other = pub.preview_upload(api.profile, spec.model_copy(update={"title": "New title"}))
    jobs.approve(api.profile, other["job_id"])
    with pytest.raises(Refused):
        pub.execute(new, pub.Job(job_id=other["job_id"]))
    assert len(fake.writes) == 2


@pytest.mark.parametrize(
    "value",
    [
        "2020-01-01T12:00:00Z",
        "2099-01-01",
        "2099-02-01T00:00:01",
        "2099-01-01T12:00:00-00:00",
        "2099-01-01T15:00:00+11:66",
    ],
)
def test_future_only(value):
    with pytest.raises((ValueError, Refused)):
        pub.future(value)


@pytest.mark.parametrize(
    "change",
    [
        {"title": "t" * 101},
        {"description": "€" * 1700},
        {"tags": ["x" * 100] * 5},
        {"made_for_kids": "false"},
        {"privacy_status": "public"},
        {"synthetic_media": None},
        {"made_for_kids": None},
    ],
)
def test_metadata_bounds(scenario, change):
    with pytest.raises((ValidationError, Refused)):
        pub.Upload.model_validate({**scenario[-1].model_dump(), **change})


def test_purge_never_unfences_media(scenario, monkeypatch):
    fake, api, stage, spec = scenario
    staged(scenario)
    from youtube_mcp.utils.quota import database

    with database(api.profile) as db:
        db.execute("UPDATE jobs SET created=0")
    jobs.purge(api.profile)
    with pytest.raises(Refused):
        jobs.status(api.profile, stage.job_id)
    again = pub.preview_upload(api.profile, spec)
    jobs.approve(api.profile, again["job_id"])
    with pytest.raises(Refused, match="Already attempted"):
        pub.execute(api, stage)
    assert len(fake.writes) == 3


def test_consent_requires_separate_opt_in(profile, monkeypatch):
    from youtube_mcp import server

    monkeypatch.setattr(server.Profile, "load", lambda: profile)
    monkeypatch.setattr(server.auth, "provision", lambda *_: pytest.fail("Unexpected consent"))
    monkeypatch.setattr("sys.argv", ["youtube-studio-mcp", "provision"])
    with pytest.raises(SystemExit) as error:
        server.cli()
    assert error.value.code == 2


def test_schedule_response_lost_after_acceptance(scenario, monkeypatch):
    fake, api, stage, _ = scenario
    schedule = staged(scenario)
    assert fake.writes[0].url.params["notifySubscribers"] == "false"
    assert "publishAt" not in json.loads(fake.writes[0].content)["status"]
    with pytest.raises(Refused):
        pub.execute(api, schedule)
    jobs.approve(api.profile, schedule.job_id)
    original = api.schedule

    def lost(*args):
        original(*args)
        raise httpx.ReadTimeout("response lost")

    monkeypatch.setattr(api, "schedule", lost)
    with pytest.raises(httpx.ReadTimeout):
        pub.execute(api, schedule)
    assert fake.video["status"]["privacyStatus"] == "private"
    assert fake.video["status"]["publishAt"] == "2099-02-01T17:00:00Z"
    restarted = YouTube(api.profile, api.http)
    assert pub.execute(restarted, schedule)["state"] == "check_studio"
    assert len(fake.writes) == 4


def test_private_http_release_lifecycle(scenario, monkeypatch):
    import secrets

    from starlette.testclient import TestClient

    from youtube_mcp.server import PrivateHTTP

    fake, api, stage, spec = scenario
    profile = api.profile
    key = secrets.token_hex(32)
    path = profile.secrets / "mcp.token"
    path.write_text(key)
    path.chmod(0o600)

    def send(self, request):
        request.read()
        return fake(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    with TestClient(PrivateHTTP(profile, 8000), base_url="http://localhost:8000") as client:
        client.headers.update(
            {"Authorization": "Bearer " + key, "Accept": "application/json, text/event-stream"}
        )

        def call(name, **arguments):
            r = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
            )
            assert r.status_code == 200
            return r.json()["result"]

        def success(name, **arguments):
            reply = call(name, **arguments)
            assert not reply.get("isError")
            return reply["structuredContent"]

        preview = success("preview_upload", **spec.model_dump())
        assert preview["job_id"] == stage.job_id
        assert call("execute_approved", job_id=stage.job_id)["isError"]
        assert not fake.writes
        jobs.approve(profile, stage.job_id)
        assert success("execute_approved", job_id=stage.job_id)["state"] == "staged"
        assert json.loads(fake.writes[0].content)["status"]["privacyStatus"] == "private"
        plan = success("preview_schedule", stage_job_id=stage.job_id, publish_at=FUTURE)
        job = plan["job_id"]
        assert plan["plan"]["publish_at"] == "2099-02-01T17:00:00Z"
        assert call("execute_approved", job_id=job)["isError"]
        assert len(fake.writes) == 3
        jobs.approve(profile, job)
        for _ in range(2):
            assert success("execute_approved", job_id=job)["state"] == "scheduled"
        state = success("video_status", video_id=VID)
        assert state["privacyStatus"] == "private"
        assert state["publishAt"] == plan["plan"]["publish_at"]
        assert len(fake.writes) == 4
