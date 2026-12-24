import hashlib
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest

from tests.test_management import fixture
from youtube_mcp import qualify_private as q
from youtube_mcp.config import Refused


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "disabled",
        "pipe",
        "expired",
        "scope",
        "channel",
        "other",
        "scheduled",
        "public",
        "drift",
        "wrong_answer",
        "proof",
        "timeout",
        "redirect",
        "conflict",
        "lost",
        "disclosure",
        "readback",
        "stage",
        "missing_scope",
    ],
)
def test_attended_private_only(profile, monkeypatch, fault, capsys):
    p, pin, item = fixture(profile)
    item["snippet"]["title"] = q.TITLE
    now = [1000]
    proof = dict(
        channel=p.channel,
        video=pin.video,
        purpose=q.PURPOSE,
        issued=1000,
        client_sha256=hashlib.sha256(b"fixture").hexdigest(),
        disclosure=False,
    )
    if fault == "proof":
        proof["purpose"] = "queue"
    if fault == "expired":
        now[0] += 301
    if fault == "scheduled":
        item["status"]["publishAt"] = "2030-01-01T00:00:00Z"
    if fault == "public":
        item["status"]["privacyStatus"] = "public"
    if fault == "other":
        item["id"] = "z" * 11
    path = p.state / "publisher.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE binding(id INTEGER PRIMARY KEY,channel)")
        db.execute("INSERT INTO binding VALUES(1,?)", (p.channel,))
    if fault == "stage":
        (p.state / "oauth.json").touch()
    q.auth.save(
        p.secrets / "desktop.json",
        dict(
            installed=dict(
                client_id="fixture",
                client_secret="placeholder",  # noqa: S106 - synthetic fixture
                token_uri=q.auth.OAUTH_ENDPOINT,
                auth_uri="https://accounts.google.com/o/oauth2/auth",
            )
        ),
    )
    scope = q.auth.scopes(p)
    q.auth.save(
        p.state / "management-grant.json",
        dict(channel=p.channel, client_id="fixture", refresh_token="placeholder", scopes=scope),  # noqa: S106 - synthetic fixture
    )
    monkeypatch.setenv(
        "YT_PRIVATE_QUALIFICATION", "off" if fault == "disabled" else "one-disposable-edit"
    )
    monkeypatch.setattr(q, "_attestation", lambda: proof.copy())
    tty = SimpleNamespace(isatty=lambda: fault != "pipe", fileno=lambda: 1)
    monkeypatch.setattr(q, "sys", SimpleNamespace(stdin=tty, stdout=tty))
    monkeypatch.setattr(q.os, "ttyname", lambda fd: "fixture")
    monkeypatch.setattr(q, "time", SimpleNamespace(time=lambda: now[0]))
    answers = [pin.video, "no" if fault == "wrong_answer" else q.PHRASE]
    monkeypatch.setattr("builtins.input", lambda prompt: answers.pop(0))
    calls = []

    def state():
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT state FROM private_qualification").fetchone()[0]

    def send(req):
        calls.append(req.method)
        if req.method == "POST":
            assert str(req.url) == q.auth.OAUTH_ENDPOINT and "authorization" not in req.headers
            token = dict(
                scope="invalid" if fault == "scope" else scope[0],
                access_token="synthetic-access",  # noqa: S106 - synthetic fixture
                expires_in=3600,
                token_type="Bearer",  # noqa: S106 - OAuth scheme
            )
            if fault == "missing_scope":
                token.pop("scope")
            return httpx.Response(200, json=token)
        assert req.headers["authorization"] == "Bearer synthetic-access"
        assert req.url.scheme == "https" and req.url.host == "youtube.googleapis.com"
        if req.method == "GET":
            if req.url.path.endswith("/channels"):
                return httpx.Response(
                    200, json={"items": [{"id": "other" if fault == "channel" else p.channel}]}
                )
            assert req.url.params["id"] == pin.video
            if calls.count("GET") == 4:
                if fault == "drift":
                    item["snippet"]["description"] = "changed"
                if fault == "timeout":
                    now[0] += 120
            if fault == "readback" and "PUT" in calls:
                item["id"] = "x" * 11
            return httpx.Response(200, json={"items": [item]})
        assert state() == "held" and req.method == "PUT" and req.headers["If-Match"] == pin.etag
        assert str(req.url) == q.DATA + "videos?part=status"
        assert json.loads(req.content) == {
            "id": pin.video,
            "status": {
                "license": "youtube",
                "privacyStatus": "private",
                "embeddable": False,
                "publicStatsViewable": False,
                "selfDeclaredMadeForKids": False,
            },
        }
        if fault == "lost":
            raise httpx.ReadTimeout("fixture")
        if fault in ("redirect", "conflict"):
            return httpx.Response(
                307 if fault == "redirect" else 412, headers={"Location": "https://example.invalid"}
            )
        item["etag"] = "changed"
        item["status"]["embeddable"] = False
        return httpx.Response(
            200,
            json={
                **item,
                "status": {**item["status"], "containsSyntheticMedia": fault == "disclosure"},
            },
        )

    def run():
        q._run(p, transport=httpx.MockTransport(send))

    if fault == "ok":
        run()
        assert state() == "verified"
    else:
        with pytest.raises((Refused, httpx.ReadTimeout, KeyError)):
            run()
    if fault in ("ok", "lost", "disclosure", "conflict", "redirect", "readback"):
        before = calls.copy()
        with pytest.raises(Refused):
            run()
        assert calls == before and calls.count("PUT") == 1
        if fault != "ok":
            assert state() == "held"
    else:
        assert "PUT" not in calls
    assert "synthetic-access" not in capsys.readouterr().out
