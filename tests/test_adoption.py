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
    status["containsSyntheticMedia"] = False
    video = item["id"]
    raw = b"0000ftypisom"
    sha = hashlib.sha256(raw).hexdigest()
    (p.media / "source.mp4").write_bytes(raw)
    item["fileDetails"] = dict(fileName="source.mp4", fileSize=str(len(raw)))
    link = dict(video=video, channel=p.channel, sha256=sha)
    target = "2020-01-01T00:00:00Z" if fault == "late" else "2031-01-01T00:00:00Z"
    pin = dict(**link, file="source.mp4", purpose="verified_production_upload", disclosure=False)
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
        status.pop("containsSyntheticMedia")
    if fault == "stale":
        item["etag"] = "changed"
    for name, data in [("origin", pin), ("inventory", census)]:
        path = p.secrets / f"native-{name}.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(data))
    api = Mock(spec_set=["profile", "verify", "read"])
    api.profile = p
    api.read.return_value = {"items": [item]}
    if fault == "ok":
        assert adoption.review(api, video, target, enabled=True)["executable"] is False
        api.verify.assert_called_once()
        api.read.assert_called_once_with("videos", part="snippet,status,fileDetails", id=video)
    else:
        with pytest.raises(Refused):
            adoption.review(api, video, target, enabled=fault != "off")
    assert not list(p.state.iterdir())
