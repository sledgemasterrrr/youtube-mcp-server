import base64
import hashlib
from dataclasses import replace

import pytest

from youtube_mcp import server
from youtube_mcp.config import Refused
from youtube_mcp.tools import intake


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "off",
        "channel",
        "ticket",
        "digest",
        "gap",
        "hash",
        "link",
        "exists",
        "quota",
        "short",
        "traversal",
    ],
)
def test_private_intake(profile, monkeypatch, fault):
    p = replace(profile, mode="stage")
    monkeypatch.setattr(intake, "ROOT", p.media)
    monkeypatch.setenv("YT_INTAKE_CHANNEL", p.channel if fault != "off" else "")
    raw = b"0000ftypisom" + b"x" * 32768
    sha = hashlib.sha256(raw).hexdigest() if fault != "hash" else "b" * 64
    final = p.media / f"release-{sha}.mp4"
    args = dict(channel=p.channel, sha256=sha, length=len(raw))
    if fault == "channel":
        args["channel"] = "wrong"
    if fault == "quota":
        monkeypatch.setattr(intake, "LIMIT", 10)
    if fault == "exists":
        final.write_bytes(b"keep")
    if fault == "traversal":
        args["sha256"] = "../unsafe"

    def call(tool, **extra):
        return server.dispatch(p, "media_" + tool, {**args, **extra})

    if fault in ("off", "channel", "quota", "exists", "traversal"):
        with pytest.raises((Refused, ValueError)):
            call("begin")
        if fault == "exists":
            assert final.read_bytes() == b"keep"
        return
    ticket = call("begin")["ticket"]
    if fault == "link":
        tmp = p.media / ("." + ticket + ".part")
        tmp.unlink()
        tmp.symlink_to(p.state / "publisher.sqlite")

    def chunk(i):
        block = raw[i : i + 32768]
        return call(
            "chunk",
            ticket="0" * 64 if fault == "ticket" else ticket,
            offset=i,
            data=base64.b64encode(block).decode(),
            checksum="a" * 64 if fault == "digest" else hashlib.sha256(block).hexdigest(),
        )

    if fault in ("ticket", "digest", "gap", "link"):
        with pytest.raises((Refused, OSError)):
            chunk(32768 if fault == "gap" else 0)
        return
    assert chunk(0) == chunk(0) == call("begin")
    assert not final.exists()
    if fault != "short":
        chunk(32768)
    if fault in ("hash", "short"):
        with pytest.raises(Refused):
            call("finish", ticket=ticket)
        assert not final.exists()
        return
    assert call("finish", ticket=ticket) == call("finish", ticket=ticket) == call("begin")
    assert final.read_bytes() == raw and final.stat().st_nlink == 1
