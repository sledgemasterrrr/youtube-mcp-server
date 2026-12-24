import hashlib
import json
import sqlite3
from contextlib import closing

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.test_management import fixture
from youtube_mcp import auth
from youtube_mcp.config import Refused
from youtube_mcp.tools import adopt_schedule as a


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "lost",
        "wrong",
        "approval",
        "scope",
        "off",
        "echo",
        "stale",
        "preview",
        "expired",
        "signature",
        "drift",
        "late",
        "qualified",
        "unbound",
        "channel",
        "readback",
        "grant",
        "held",
        "tty",
    ],
)
def test_once(profile, monkeypatch, tmp_path, fault):
    p, pin, item = fixture(profile)
    video = pin.video
    item["status"]["containsSyntheticMedia"] = False
    raw = b"0000ftypisom"
    (p.media / "source.mp4").write_bytes(raw)
    item["fileDetails"] = {"fileName": "source.mp4", "fileSize": str(len(raw))}
    item["snippet"]["title"] = "Documentary"
    with closing(sqlite3.connect(p.state / "publisher.sqlite")) as db, db:
        db.execute("CREATE TABLE binding(id INTEGER PRIMARY KEY,channel)")
        db.execute("INSERT INTO binding VALUES(1,?)", (p.channel,))
    monkeypatch.setattr(a.time, "time", lambda: 1900000000)
    spec = a.Upload(
        file="source.mp4",
        title="New title",
        category_id="28",
        made_for_kids=False,
        synthetic_media=False,
    )
    target = "2031-01-01T00:00:00Z"
    if fault == "late":
        target = "2020-01-01T00:00:00Z"
    if fault == "held":
        item["status"]["publishAt"] = target
    key = Ed25519PrivateKey.generate()
    proof = dict(
        channel=p.channel,
        video=video,
        target=target,
        issued=1900000000,
        purpose="native-production-v1",
        never_public=True,
        unscheduled=True,
        conditional_qualified=fault != "qualified",
        metadata=spec.model_dump(),
        sha256=hashlib.sha256(raw).hexdigest() if fault != "unbound" else "0" * 64,
        client_sha256=hashlib.sha256(b"fixture").hexdigest(),
        queue_key=key.public_key().public_bytes_raw().hex(),
    )
    records = {"owner.json": proof}

    def confirm(plan, decision):
        if fault == "tty":
            raise Refused()
        assert plan["body"] == body
        claim = dict(
            state="native_exclusive_clear_v1",
            decision=decision if fault != "approval" else "b" * 64,
            id="a" * 64,
            checked=1899999960 if fault == "expired" else 1900000000,
        )
        signature = key.sign(
            b"publisher/standing/v1/native-reservation" + b"\0" + a.canonical(claim).encode()
        )
        records["reservation.json"] = dict(
            claim=claim, signature=signature.hex() if fault != "signature" else "0" * 128
        )
        if fault == "drift":
            item["etag"] = "different"

    monkeypatch.setattr(a, "protected", records.__getitem__)
    monkeypatch.setattr(a, "confirm", confirm)
    monkeypatch.setenv("YT_NATIVE_MANAGEMENT_CHANNEL", "other" if fault == "channel" else p.channel)
    monkeypatch.setenv("YT_NATIVE_EXECUTE", "off" if fault == "off" else "one-existing-release")
    status = {k: item["status"][k] for k in (*a.q.FIELDS, "containsSyntheticMedia")}
    body = dict(
        id=video, snippet=spec.metadata()["snippet"], status={**status, "publishAt": target}
    )
    auth.save(
        p.secrets / "desktop.json",
        {
            "installed": {
                "client_id": "fixture",
                "client_secret": "synthetic",
                "token_uri": auth.OAUTH_ENDPOINT,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            }
        },
    )
    auth.save(
        p.state / "management-grant.json",
        {
            "client_id": "fixture",
            "channel": p.channel,
            "refresh_token": "synthetic",
            "scopes": [] if fault == "grant" else auth.scopes(p),
        },
    )
    writes = []

    def send(req):
        if req.method == "POST":
            assert str(req.url) == auth.OAUTH_ENDPOINT
            return httpx.Response(
                200,
                json={
                    "scope": "wrong" if fault == "scope" else auth.scopes(p)[0],
                    "access_token": "synthetic",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                },
            )
        if req.method == "GET":
            if req.url.path.endswith("channels"):
                return httpx.Response(
                    200, json={"items": [{"id": "other" if fault == "wrong" else p.channel}]}
                )
            if writes and fault == "readback":
                item["etag"] = "unexpected"
            return httpx.Response(200, json={"items": [item]})
        assert (
            req.method == "PUT"
            and req.headers["If-Match"] == pin.etag
            and json.loads(req.content) == body
        )
        writes.append(1)
        if fault == "lost":
            raise httpx.ReadTimeout("fixture")
        if fault == "stale":
            return httpx.Response(412)
        item["etag"] = "updated"
        item["snippet"].update(body["snippet"])
        item["status"].update(body["status"])
        return httpx.Response(200, json={**item, "id": "wrong" if fault == "echo" else video})

    def execute():
        return a.schedule(p, transport=httpx.MockTransport(send), apply=fault != "preview")

    if fault == "preview":
        assert execute() == "preview" and not writes
        return
    if fault == "ok":
        assert execute() == "verified_synthetic"
    else:
        with pytest.raises((Refused, httpx.ReadTimeout, InvalidSignature)):
            execute()
    if writes:
        with pytest.raises(Refused):
            execute()
    assert len(writes) == int(fault in ("ok", "stale", "lost", "echo", "readback"))


def test_real_command_default_off(profile, monkeypatch):
    monkeypatch.delenv("YT_NATIVE_MANAGEMENT_CHANNEL", raising=False)
    with pytest.raises(Refused):
        a.schedule(profile, apply=True)


def test_noninteractive_refused(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(a, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False)))
    with pytest.raises(Refused):
        a.confirm({}, "x")
