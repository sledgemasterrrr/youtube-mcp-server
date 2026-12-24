import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock

import httpx
import pytest

from tests.test_management import fixture
from youtube_mcp import auth
from youtube_mcp.config import Refused
from youtube_mcp.tools import adopt_schedule as a


@pytest.mark.parametrize(
    "fault", ["ok", "lost", "wrong", "approval", "scope", "off", "echo", "stale"]
)
def test_once(profile, monkeypatch, tmp_path, fault):
    p, pin, item = fixture(profile)
    video = pin.video
    item["status"]["containsSyntheticMedia"] = False
    item["fileDetails"] = {"fileName": "source.mp4"}
    item["snippet"]["title"] = "Documentary"
    for path in (tmp_path / "other", tmp_path / "private"):
        path.mkdir(mode=0o700)
    stage = Mock()
    stage.profile = replace(p, state=tmp_path / "other", secrets=tmp_path / "private", mode="stage")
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
    snap = a.preserved(item, p.channel, video)
    plan = dict(snapshot=snap, sha256="a" * 64, etag=item["etag"], expires=1900000030)
    monkeypatch.setattr(a, "review", lambda *args, **kw: plan)
    status = {k: item["status"][k] for k in (*a.q.FIELDS, "containsSyntheticMedia")}
    body = dict(
        id=video, snippet=spec.metadata()["snippet"], status={**status, "publishAt": target}
    )
    decision = hashlib.sha256(
        a.canonical(
            dict(
                channel=p.channel, media=plan["sha256"], snapshot=snap, etag=item["etag"], body=body
            )
        ).encode()
    ).hexdigest()
    proof = dict(
        channel=p.channel,
        video=video,
        issued=1900000000,
        purpose="adopt-production-schedule-v1",
        decision="bad" if fault == "approval" else decision,
        client_sha256=hashlib.sha256(b"fixture").hexdigest(),
    )
    monkeypatch.setattr(a.q, "_attestation", lambda: proof)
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
            "scopes": auth.scopes(p),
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
        return a.schedule(
            stage,
            p,
            video,
            target,
            spec,
            transport=httpx.MockTransport(send),
            enabled=fault != "off",
        )

    if fault == "ok":
        assert execute() == "verified_synthetic"
    else:
        with pytest.raises((Refused, httpx.ReadTimeout)):
            execute()
    with pytest.raises(Refused):
        execute()
    assert len(writes) == int(fault in ("ok", "stale", "lost", "echo"))
