from dataclasses import replace

import httpx
import pytest

from tests.queue_simulation import conditional_edit
from tests.test_queue_review import CHANNEL, FIRST, NOW, row
from tests.test_queue_simulation import case
from youtube_mcp.config import Refused
from youtube_mcp.management import PrivateFixture, preflight
from youtube_mcp.tools.queue_review import preserved


def fixture(profile):
    candidate = replace(profile, analytics=False)
    for path in [
        candidate.state / "publisher.lock",
        candidate.state / "publisher.sqlite",
        candidate.state / "management-grant.json",
        candidate.secrets / "desktop.json",
    ]:
        path.touch(mode=0o600)
    item = row()
    item["etag"] = '"revision"'
    item["status"].pop("publishAt")
    pin = PrivateFixture(CHANNEL, FIRST.video, item["etag"], preserved(item, CHANNEL, FIRST.video))
    return candidate, pin, item


@pytest.mark.parametrize(
    "failure",
    ["none", "redirect", "identity", "foreign", "changed", "public", "scheduled", "video", "etag"],
)
def test_only_private_mock_reads(profile, failure):
    candidate, pin, item = fixture(profile)
    calls = []

    def send(req):
        calls.append(req.url.path)
        assert (
            req.method == "GET"
            and req.url.scheme == "https"
            and req.url.host == "youtube.googleapis.com"
        )
        assert "authorization" not in req.headers
        if len(calls) == 1:
            if failure == "redirect":
                return httpx.Response(307, headers={"Location": "https://example.invalid/"})
            return httpx.Response(
                200, json={"items": [{"id": "other" if failure == "identity" else CHANNEL}]}
            )
        assert req.url.params["id"] == pin.video
        if failure == "foreign":
            item["snippet"]["channelId"] = "other"
        if failure == "changed":
            item["snippet"]["title"] = "changed"
        if failure == "public":
            item["status"]["privacyStatus"] = "public"
        if failure == "scheduled":
            item["status"]["publishAt"] = FIRST.scheduled
        if failure == "video":
            item["id"] = "z" * 11
        if failure == "etag":
            item["etag"] = '"other"'
        return httpx.Response(200, json={"items": [item]})

    if failure == "none":
        assert (
            preflight(candidate, pin, httpx.MockTransport(send), enabled=True)
            == "blocked_missing_independent_owner_proof"
        )
        assert calls == ["/youtube/v3/channels", "/youtube/v3/videos"]
    else:
        with pytest.raises(Refused):
            preflight(candidate, pin, httpx.MockTransport(send), enabled=True)
        assert len(calls) == (1 if failure in {"redirect", "identity"} else 2)


def test_no_real_transport_or_simulated_decision(profile, tmp_path):
    candidate, pin, _ = fixture(profile)
    fake = httpx.MockTransport(pytest.fail)
    path, intent, _ = case(tmp_path)
    with pytest.raises(Refused):
        preflight(candidate, pin, fake)
    for bad in (
        profile,
        replace(candidate, mode="stage"),
        replace(candidate, channel="UC" + "b" * 22),
    ):
        with pytest.raises(Refused):
            preflight(bad, pin, fake, enabled=True)
    with pytest.raises(Refused):
        preflight(candidate, pin, httpx.BaseTransport(), enabled=True)
    with pytest.raises(Refused):
        conditional_edit(
            path, intent, "fixture", candidate, fake, lambda: (pin.video,), lambda: NOW
        )
    (candidate.state / "oauth.json").touch()
    with pytest.raises(Refused):
        preflight(candidate, pin, fake, enabled=True)
