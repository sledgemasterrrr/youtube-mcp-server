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
        monkeypatch.setenv("YT_SEALED_READ_CHANNEL", p.channel)
        assert client.get("/private/media-sealed", headers=headers).status_code == 400
        monkeypatch.delenv("YT_SEALED_READ_CHANNEL")
        result = dispatch(p, "media_finish", {**args, "ticket": ticket})
        assert (p.media / result["file"]).read_bytes() == raw
        assert client.post(route, headers=headers, content=last).status_code == 400
        read = "/private/media-sealed"
        h = {
            k: v
            for k, v in headers.items()
            if k not in ("content-type", "x-media-ticket", "x-media-checksum")
        }
        assert client.get(read, headers=h).status_code == 404
        monkeypatch.setenv("YT_SEALED_READ_CHANNEL", p.channel)
        for key, value in [
            ("authorization", "bad"),
            ("x-media-channel", "wrong"),
            ("x-media-offset", "1"),
            ("x-media-length", "15"),
            ("x-media-sha256", "0" * 64),
            ("origin", "wrong"),
            ("range", "bytes=0-1"),
        ]:
            assert client.get(read, headers={**h, key: value}).status_code >= 400
        assert client.get(read + "?path=bad", headers=h).status_code == 400
        for start, data in [(0, first), (len(first), last)]:
            res = client.get(read, headers={**h, "x-media-offset": str(start)})
            assert res.status_code == 200 and res.content == data
            assert res.headers["x-media-checksum"] == hashlib.sha256(data).hexdigest()
            assert res.headers["x-media-offset"] == str(start)
            assert res.headers["content-length"] == str(len(data))
        file = p.media / result["file"]
        file.chmod(0o600)
        file.write_bytes(raw[:-1] + b"q")
        file.chmod(0o400)
        assert client.get(read, headers=h).status_code == 400
