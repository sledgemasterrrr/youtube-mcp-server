import hashlib
import json
import sqlite3
from contextlib import closing

import cbor2
import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.test_management import fixture
from youtube_mcp import commission_fixture as cli
from youtube_mcp import native_broker, server
from youtube_mcp.config import Refused
from youtube_mcp.native_passkey import enc


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "busy",
        "history",
        "scope",
        "channel",
        "foreign",
        "title",
        "production",
        "duration",
        "disclosure",
        "public",
        "pending",
        "scheduled",
        "expired",
        "late",
        "operator",
        "queue",
        "bad",
        "missing",
        "stale",
        "held",
        "empty",
        "broker",
        "wrong_client",
        "ignored",
        "lost",
        "redirect",
        "drift",
        "readback",
        "revoked",
        "prior",
    ],
)
def test_local_only(profile, monkeypatch, case):
    p, pin, row = fixture(profile)
    title = "Private silent test pattern " + chr(90)
    row["snippet"]["title"] = title
    path = p.state / "publisher.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE binding(id INTEGER PRIMARY KEY,channel)")
        db.execute("INSERT INTO binding VALUES(1,?)", (p.channel,))
        if case in ("empty", "held"):
            db.execute("CREATE TABLE stale_probe(state TEXT)")
            if case == "held":
                db.execute("INSERT INTO stale_probe VALUES('held')")
        if case == "prior":
            db.execute("CREATE TABLE private_qualification(state TEXT)")

    def state():
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT state FROM stale_probe").fetchone()[0]

    now = [1000]
    monkeypatch.setattr(cli.q.time, "time", lambda: now[0])
    monkeypatch.setenv("YT_COMMISSION_FIXTURE", pin.video)
    monkeypatch.setenv("YT_NATIVE_MANAGEMENT_CHANNEL", p.channel)
    if case == "broker":
        monkeypatch.setenv("YT_NATIVE_BROKER_CHANNEL", p.channel)
    sk = Ed25519PrivateKey.generate()
    key = sk.public_key().public_bytes_raw().hex()
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()
    credential = dict(
        id=enc(b"test"),
        rpId="review.example",
        userHandle=enc(b"owner"),
        counter=0,
        publicKey=enc(
            cbor2.dumps({1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32), -3: point.y.to_bytes(32)})
        ),
    )
    client = hashlib.sha256(b"fixture").hexdigest()
    common = dict(channel=p.channel, video=pin.video, title=title, client_sha256=client)
    files = {
        "fixture.json": dict(**common, purpose=cli.PURPOSE, disclosure=False, issued=1000),
        "enrollment.json": dict(
            enabled=False,
            conditional_qualified=False,
            passkey=credential,
            channel=p.channel,
            client_sha256=client,
            since=999,
            queue_key=key if case == "queue" else "1" * 64,
        ),
        "commissioner.json": dict(
            **common,
            operator_key=key,
            never_public=True,
            unqueued=True,
            silent=True,
            disposable=True,
        ),
    }
    monkeypatch.setattr(cli, "protected", lambda name: dict(files[name]))
    cli.q.auth.save(
        p.secrets / "desktop.json",
        dict(
            installed=dict(
                client_id="fixture",
                client_secret="placeholder",  # noqa: S106 - synthetic HTTP fixture
                token_uri=cli.q.auth.OAUTH_ENDPOINT,
                auth_uri="https://accounts.google.com/o/oauth2/auth",
            )
        ),
    )
    cli.q.auth.save(
        p.state / "management-grant.json",
        dict(
            channel=p.channel,
            client_id="fixture",
            refresh_token="placeholder",  # noqa: S106 - synthetic HTTP fixture
            scopes=cli.q.auth.scopes(p),
        ),
    )
    writes = []

    def send(req):
        if req.method == "POST":
            assert str(req.url) == cli.q.auth.OAUTH_ENDPOINT
            return httpx.Response(
                200,
                json=dict(
                    scope="wrong" if case == "scope" else cli.q.auth.scopes(p)[0],
                    token_type="Bearer",  # noqa: S106 - synthetic HTTP fixture
                    access_token="synthetic",  # noqa: S106 - synthetic HTTP fixture
                    expires_in=3600,
                ),
            )
        if req.method == "GET":
            if req.url.path.endswith("/channels"):
                return httpx.Response(
                    200, json={"items": [{"id": "wrong" if case == "channel" else p.channel}]}
                )
            assert req.url.params["id"] == pin.video
            if req.url.params["part"] == "contentDetails":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            dict(
                                id=pin.video,
                                contentDetails=dict(
                                    duration="PT4S" if case == "duration" else "PT3S"
                                ),
                            )
                        ]
                    },
                )
            if writes and case == "readback":
                row["etag"] = "changed"
            return httpx.Response(200, json={"items": [row]})
        assert req.method == "PUT" and str(req.url) == cli.DATA + "videos?part=status"
        assert state() == "held" and req.headers["If-Match"] != pin.etag
        assert json.loads(req.content) == dict(
            id=pin.video,
            status={
                **{k: row["status"][k] for k in cli.q.FIELDS},
                "embeddable": False,
                "containsSyntheticMedia": False,
            },
        )
        writes.append(1)
        if case == "lost":
            raise httpx.ReadTimeout("lost")
        return httpx.Response({"ignored": 200, "redirect": 307}.get(case, 412))

    def run(apply):
        return cli._run(p, apply=apply, transport=httpx.MockTransport(send))

    if case == "busy":
        with p.exclusive(), pytest.raises(Refused):
            run(False)
        assert not writes
        return
    if case == "history":
        files["commissioner.json"]["unqueued"] = False
    if case == "title":
        row["snippet"]["title"] = "Different"
    if case == "production":
        for name in ("fixture.json", "commissioner.json"):
            files[name]["title"] = "Production"
        row["snippet"]["title"] = "Production"
    if case == "disclosure":
        row["status"]["containsSyntheticMedia"] = True
    if case == "public":
        row["status"]["privacyStatus"] = "public"
    if case == "pending":
        row["status"]["uploadStatus"] = "uploaded"
    if case == "scheduled":
        row["status"]["publishAt"] = "2040-01-01T00:00:00Z"
    if case == "foreign":
        row["snippet"]["channelId"] = "wrong"
    if case == "expired":
        now[0] += 300
    if case == "operator":
        files["commissioner.json"]["video"] = "x" * 11
    if case == "wrong_client":
        for item in files.values():
            item["client_sha256"] = "0" * 64
    if case in (
        "ok",
        "late",
        "bad",
        "missing",
        "stale",
        "ignored",
        "lost",
        "redirect",
        "drift",
        "readback",
        "revoked",
    ):
        preview = run(False)
        assert not writes and preview["decision"] == cli.standing.digest(preview["review"])
        decision = preview["decision"] if case != "stale" else "a" * 64
        payload = {"decision": decision}
        if case == "bad":
            sk = Ed25519PrivateKey.generate()
        if case != "missing":
            files["commission-once.json"] = dict(
                **payload,
                signature=sk.sign(
                    b"publisher/standing/v1/operator-fixture-conflict-v1\0"
                    + cli.canonical(payload).encode()
                ).hex(),
            )
        if case == "late":
            now[0] += 300
        if case == "revoked":
            files["enrollment.json"]["enabled"] = True
        if case == "drift":
            row["etag"] = "new"
    else:
        with pytest.raises(Refused):
            run(False)
        assert not writes
        return
    if case == "ok":
        assert run(True)["state"] == state() == "rejected_unchanged"
    else:
        with pytest.raises((Refused, KeyError, InvalidSignature, httpx.ReadTimeout)):
            run(True)
    if case in ("ok", "ignored", "lost", "redirect", "readback"):
        assert len(writes) == 1
        if case != "ok":
            assert state() == "held"
        with pytest.raises(Refused):
            run(True)
        assert len(writes) == 1
    else:
        assert not writes


def test_no_rpc(profile, monkeypatch):
    b = native_broker.Broker(
        profile.channel, profile.state, profile.media, profile.secrets, "schedule"
    )
    for name in ("YT_NATIVE_MANAGEMENT_CHANNEL", "YT_NATIVE_BROKER_CHANNEL"):
        monkeypatch.setenv(name, b.channel)
    assert list(server.catalog(b)) == ["native_schedule"]
    with pytest.raises(ValueError):
        native_broker.Request(channel=b.channel, video="x" * 11, action="commission")
    monkeypatch.setattr(cli.sys, "argv", ["commission_fixture"])
    with pytest.raises(SystemExit):
        cli.main()
