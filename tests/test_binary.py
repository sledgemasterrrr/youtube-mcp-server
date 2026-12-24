import hashlib
import secrets
from dataclasses import replace

from starlette.testclient import TestClient

from youtube_mcp.server import PrivateHTTP, dispatch
from youtube_mcp.tools import intake


def test_binary(profile, monkeypatch):
    p = replace(profile, mode="stage")
    token = secrets.token_hex(32)
    path = p.secrets / "mcp.token"
    path.touch(mode=0o600)
    path.write_text(token)
    monkeypatch.setattr(intake, "ROOT", p.media)
    monkeypatch.setenv("YT_INTAKE_CHANNEL", p.channel)
    monkeypatch.delenv("YT_BINARY_CHANNEL", raising=False)
    raw = b"0000ftypisom" + b"x" * intake.BULK
    args = dict(channel=p.channel, length=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    ticket = dispatch(p, "media_begin", args)["ticket"]
    first = raw[: intake.BULK]
    route = "/private/media-block"
    headers = {
        "authorization": "Bearer " + token,
        "content-type": "application/octet-stream",
        "x-media-channel": p.channel,
        "x-media-ticket": ticket,
        "x-media-length": str(len(raw)),
        "x-media-sha256": args["sha256"],
        "x-media-checksum": hashlib.sha256(first).hexdigest(),
        "x-media-offset": "0",
    }

    def restart():
        return TestClient(PrivateHTTP(p, 8000), base_url="http://localhost:8000")

    with restart() as client:
        assert client.post(route, headers=headers, content=b"x").status_code == 404
        monkeypatch.setenv("YT_BINARY_CHANNEL", p.channel)
        for name, value, code in [
            ("authorization", "invalid", 401),
            ("host", "wrong", 421),
            ("origin", "wrong", 403),
            ("x-media-channel", "other", 400),
            ("content-length", "4194305", 413),
            ("content-length", "2", 400),
        ]:
            assert (
                client.post(route, headers={**headers, name: value}, content=b"x").status_code
                == code
            )
        for name in ("x-media-checksum", "x-media-ticket", "x-media-sha256"):
            assert (
                client.post(route, headers={**headers, name: "0" * 64}, content=first).status_code
                == 400
            )
        assert dispatch(p, "media_begin", args)["offset"] == 0
        assert client.post(route, headers=headers, content=first).json() == {"offset": len(first)}
    with restart() as client:
        assert client.post(route, headers=headers, content=first).json() == {"offset": len(first)}
        altered = first[:-1] + b"z"
        assert (
            client.post(
                route,
                headers={**headers, "x-media-checksum": hashlib.sha256(altered).hexdigest()},
                content=altered,
            ).status_code
            == 400
        )
        last = raw[len(first) :]
        headers.update(
            {
                "x-media-offset": str(len(first)),
                "x-media-checksum": hashlib.sha256(last).hexdigest(),
            }
        )
        assert client.post(route, headers=headers, content=last).json() == {"offset": len(raw)}
        result = dispatch(p, "media_finish", {**args, "ticket": ticket})
        assert (p.media / result["file"]).read_bytes() == raw
        assert client.post(route, headers=headers, content=last).status_code == 400
