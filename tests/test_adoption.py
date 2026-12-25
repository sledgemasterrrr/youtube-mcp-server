import hashlib
import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from tests.test_queue_review import row
from youtube_mcp.config import Refused
from youtube_mcp.tools import adoption
from youtube_mcp.tools.queue_review import preserved


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "off",
        "foreign",
        "id",
        "scheduled",
        "uploading",
        "file",
        "hash",
        "conflict",
        "late",
        "unknown",
        "expired",
        "disclosure",
        "bad_value",
        "conflicting",
        "stale_evidence",
        "set",
        "stale",
    ],
)
def test_review(profile, monkeypatch, fault):
    monkeypatch.setattr(adoption.time, "time", lambda: 1900000000)
    p = replace(profile, mode="stage")
    item = row()
    item["snippet"]["title"] = "Field report"
    status = item["status"]
    status.pop("publishAt")
    status.pop("containsSyntheticMedia", None)
    if fault == "conflicting":
        status["containsSyntheticMedia"] = True
    video = item["id"]
    raw = b"0000ftypisom"
    sha = hashlib.sha256(raw).hexdigest()
    (p.media / "source.mp4").write_bytes(raw)
    item["fileDetails"] = dict(fileName="source.mp4", fileSize=str(len(raw)))
    link = dict(video=video, channel=p.channel, sha256=sha)
    target = "2020-01-01T00:00:00Z" if fault == "late" else "2031-01-01T00:00:00Z"
    pin = dict(
        **link,
        file="source.mp4",
        purpose="verified_production_upload",
        disclosure_etag=item["etag"] if fault != "stale_evidence" else "prior",
        disclosure=dict(
            mode="set" if fault == "set" else "preserve",
            source="owner_decision" if fault == "set" else "write_receipt",
            value=0 if fault == "bad_value" else False,
            evidence="b" * 64,
        ),
    )
    census = dict(
        **link,
        checked=1900000000,
        complete=True,
        conflicts=[],
        uncertain=[],
        never_public=True,
        unscheduled=True,
        target=target,
        etag=item["etag"],
        snapshot=preserved(item, p.channel, video),
    )
    if fault == "foreign":
        item["snippet"]["channelId"] = "other"
    if fault == "id":
        item["id"] = "x" * 11
    if fault == "scheduled":
        status["publishAt"] = target
    if fault == "uploading":
        status["uploadStatus"] = "uploaded"
    if fault == "file":
        item["fileDetails"]["fileSize"] = "1"
    if fault == "hash":
        pin["sha256"] = "b" * 64
    if fault == "conflict":
        census["conflicts"] = ["held"]
    if fault == "unknown":
        census["unscheduled"] = None
    if fault == "expired":
        census["checked"] -= 31
    if fault == "disclosure":
        pin.pop("disclosure")
    if fault == "stale":
        item["etag"] = "changed"
    for name, data in [("origin", pin), ("inventory", census)]:
        path = p.secrets / f"native-{name}.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(data))
    api = Mock(spec_set=["profile", "verify", "read"])
    api.profile = p
    api.read.return_value = {"items": [item]}
    if fault in ("ok", "set"):
        result = adoption.review(api, video, target, enabled=True)
        assert result["executable"] is False and result["disclosure"] == pin["disclosure"]
        api.verify.assert_called_once()
        api.read.assert_called_once_with("videos", part="snippet,status,fileDetails", id=video)
    else:
        with pytest.raises(Refused):
            adoption.review(api, video, target, enabled=fault != "off")
    assert not list(p.state.iterdir())


@pytest.mark.parametrize(
    "fault", ["off", "channel", "missing", "scope", "expired", "no_origin", "foreign", "ok"]
)
def test_dispatch_native(profile, monkeypatch, fault):
    import httpx

    from youtube_mcp import auth, server

    p = replace(profile, mode="stage")
    monkeypatch.setattr(adoption.time, "time", lambda: 1900000000)
    monkeypatch.setenv("YT_NATIVE_REVIEW_CHANNEL", "" if fault == "off" else p.channel)
    name = "prepare_native_draft"
    assert (name in server.catalog(p)) == (fault != "off")
    assert name not in server.catalog(profile)
    item = row()
    item["snippet"]["title"] = "Field report"
    item["status"].pop("publishAt")
    item["status"]["containsSyntheticMedia"] = False
    raw = b"0000ftypisom"
    (p.media / "source.mp4").write_bytes(raw)
    item["fileDetails"] = dict(fileName="source.mp4", fileSize=str(len(raw)))
    target = "2031-01-01T00:00:00Z"
    link = dict(channel=p.channel, video=item["id"], sha256=hashlib.sha256(raw).hexdigest())
    if fault != "missing":
        auth.save(
            p.secrets / "native-capability.json",
            dict(
                channel=p.channel,
                checked=1899999900 if fault == "expired" else 1900000000,
                scopes=auth.scopes(p) if fault == "scope" else [auth.PREFIX + "youtube.force-ssl"],
                purpose="verified-management-readback-v1",
            ),
        )
    if fault != "no_origin":
        auth.save(
            p.secrets / "native-origin.json",
            dict(
                **link,
                file="source.mp4",
                purpose="verified_production_upload",
                disclosure_etag=item["etag"] if fault != "stale_evidence" else "prior",
                disclosure=dict(
                    mode="set" if fault == "set" else "preserve",
                    source="owner_decision" if fault == "set" else "write_receipt",
                    value=0 if fault == "bad_value" else False,
                    evidence="b" * 64,
                ),
            ),
        )
    auth.save(
        p.secrets / "native-inventory.json",
        dict(
            **link,
            checked=1900000000,
            complete=True,
            conflicts=[],
            uncertain=[],
            never_public=True,
            unscheduled=True,
            target=target,
            etag=item["etag"],
            snapshot=preserved(item, p.channel, item["id"]),
        ),
    )
    calls = []

    def send(req):
        assert req.method == "GET"
        calls.append(req.url.path.split("/")[-1])
        return httpx.Response(
            200,
            json={
                "items": [
                    {"id": "other" if fault == "foreign" else p.channel}
                    if calls[-1] == "channels"
                    else item
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(send))
    monkeypatch.setattr(server.httpx, "Client", lambda **kw: client)
    monkeypatch.setattr("youtube_mcp.api.access", lambda *args: ("synthetic", 1900000600))

    def run():
        return server.dispatch(
            p,
            name,
            dict(
                channel="other" if fault == "channel" else p.channel,
                video=item["id"],
                target=target,
            ),
        )

    if fault == "ok":
        result = run()
        assert result["state"] == "review_only" and result["executable"] is False
        assert calls == ["channels", "videos"]
    elif fault in ("scope", "expired", "missing"):
        assert run()["state"] == "blocked" and not calls
    else:
        with pytest.raises((Refused, FileNotFoundError)):
            run()
