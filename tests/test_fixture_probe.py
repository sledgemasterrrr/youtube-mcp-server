import hashlib
import json
import sqlite3
from contextlib import closing

import cbor2
import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from tests.test_management import fixture
from youtube_mcp import fixture_probe as f
from youtube_mcp import native_broker as nb
from youtube_mcp.config import Refused
from youtube_mcp.native_passkey import enc


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "card",
        "silent",
        "suffix",
        "arbitrary",
        "mismatch",
        "unpinned",
        "ignored",
        "redirect",
        "lost",
        "changed",
        "wrong",
        "scheduled",
        "public",
        "title",
        "disabled",
        "missing",
        "bad",
        "expired",
        "unprocessed",
        "revoked",
        "drift",
    ],
)
def test_conflict_only(profile, monkeypatch, case):
    p, pin, row = fixture(profile)
    b = nb.Broker(p.channel, p.state, p.media, p.secrets, "schedule")
    with closing(sqlite3.connect(p.state / "publisher.sqlite")) as db, db:
        db.execute("CREATE TABLE binding(id INTEGER PRIMARY KEY,channel)")
        db.execute("INSERT INTO binding VALUES(1,?)", (p.channel,))
    row["snippet"]["title"] = f.q.TITLE
    for name in ("YT_NATIVE_BROKER_CHANNEL", "YT_NATIVE_MANAGEMENT_CHANNEL"):
        monkeypatch.setenv(name, p.channel)
    monkeypatch.setenv("YT_NATIVE_FIXTURE", pin.video if case != "disabled" else "")
    monkeypatch.delenv("YT_NATIVE_EXECUTE", raising=False)
    now = [1000]
    monkeypatch.setattr(f.time, "time", lambda: now[0])
    device = ec.generate_private_key(ec.SECP256R1())
    pt = device.public_key().public_numbers()
    rp = "review.example"
    key = dict(
        id=enc(b"sample"),
        rpId=rp,
        userHandle=enc(b"owner"),
        counter=0,
        publicKey=enc(
            cbor2.dumps({1: 2, 3: -7, -1: 1, -2: pt.x.to_bytes(32), -3: pt.y.to_bytes(32)})
        ),
    )
    config = dict(
        passkey=key,
        channel=b.channel,
        enabled=False,
        conditional_qualified=False,
        since=999,
        client_sha256="a" * 64,
    )
    proof = dict(
        channel=b.channel,
        video=pin.video,
        issued=1000,
        client_sha256="a" * 64,
        disclosure=False,
        purpose="disposable-private-if-match-v1",
    )
    monkeypatch.setattr(
        f, "protected", lambda name: dict({"fixture.json": proof, "enrollment.json": config}[name])
    )
    monkeypatch.setattr(f.q, "_authorize", lambda *_: None)
    writes = []

    def send(req):
        if req.method == "GET":
            if req.url.path.endswith("/channels"):
                return httpx.Response(200, json={"items": [{"id": p.channel}]})
            assert req.url.params["id"] == pin.video
            if writes and case == "changed":
                row["etag"] = "changed"
            return httpx.Response(200, json={"items": [row]})
        assert req.method == "PUT" and str(req.url) == f.DATA + "videos?part=status"
        assert req.headers["If-Match"] == preview["plan"]["ifMatch"] != pin.etag
        assert json.loads(req.content) == {
            "id": pin.video,
            "status": {
                **{k: row["status"][k] for k in f.q.FIELDS},
                "containsSyntheticMedia": False,
                "embeddable": False,
            },
        }
        writes.append(1)
        if case == "lost":
            raise httpx.ReadTimeout("fixture")
        return httpx.Response({"ignored": 200, "redirect": 307}.get(case, 412))

    original = f.probe
    monkeypatch.setattr(
        f, "probe", lambda p, r: original(p, r, transport=httpx.MockTransport(send))
    )

    def call(action, **kw):
        return nb.dispatch(b, nb.Request(action=action, video=pin.video, channel=p.channel, **kw))

    if case in ("card", "silent", "suffix", "arbitrary", "mismatch", "unpinned"):
        title = "PRIVATE TEST - Example publisher verification"
        if case in ("silent", "suffix"):
            title = "Private silent test pattern " + ("ZZ" if case == "suffix" else chr(90))
        if case == "arbitrary":
            title = "PRIVATE TEST - Latest episode"
        row["snippet"]["title"] = title
        with httpx.Client(transport=httpx.MockTransport(send)) as http, pytest.raises(Refused):
            f.q._owned(b, proof, http)
        if case != "unpinned":
            proof["title"] = title
        if case == "mismatch":
            proof["title"] = "PRIVATE TEST - Other publisher verification"
        if case not in ("card", "silent"):
            with pytest.raises(Refused):
                call("fixture_preview")
            assert not writes
            return
    if case in ("wrong", "scheduled", "public", "title", "disabled", "unprocessed"):
        if case == "wrong":
            proof["video"] = "x" * 11
        if case == "scheduled":
            row["status"]["publishAt"] = "2030-01-01T00:00:00Z"
        if case == "public":
            row["status"]["privacyStatus"] = "public"
        if case == "title":
            row["snippet"]["title"] = "other"
        if case == "unprocessed":
            row["status"]["uploadStatus"] = "uploaded"
        with pytest.raises(Refused):
            call("fixture_preview")
        assert not writes
        return
    preview = call("fixture_preview")
    assert preview["plan"]["title"] == row["snippet"]["title"]
    client = json.dumps(
        dict(
            type="webauthn.get", origin="https://" + rp, challenge=preview["publicKey"]["challenge"]
        )
    ).encode()
    data = hashlib.sha256(rp.encode()).digest() + bytes([5, 0, 0, 0, 1])
    signature = device.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
    owner = dict(
        id=key["id"],
        rawId=key["id"],
        type="public-key",
        response=dict(
            clientDataJSON=enc(client),
            authenticatorData=enc(data),
            signature=enc(signature if case != "bad" else b"invalid"),
        ),
    )
    if case == "expired":
        now[0] += 30
    if case == "revoked":
        config["enabled"] = True
    if case == "drift":
        row["etag"] = "different"

    def submit():
        return call(
            "fixture_probe",
            decision=preview["decision"],
            owner=None if case == "missing" else owner,
        )

    if case in ("ok", "card", "silent"):
        assert submit()["state"] == "rejected_unchanged"
    else:
        with pytest.raises((Refused, httpx.ReadTimeout)):
            submit()
    with pytest.raises(Refused):
        submit()
    expected = case in ("ok", "card", "silent", "changed", "lost", "ignored", "redirect")
    assert len(writes) == int(expected)
