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
        "missing_disclosure",
        "set_true",
        "set_false",
        "wrong_echo",
        "no_echo",
        "wrong_list",
        "wrong_source",
        "wrong_etag",
        "wrong_value",
        "broker_proof_change",
        "channel",
        "readback",
        "grant",
        "held",
        "tty",
        "broker",
        *[
            "broker_pk_" + case
            for case in (
                "ok",
                "origin",
                "rp",
                "frame",
                "uv",
                "up",
                "wrong",
                "expired",
                "queue",
                "changed",
                "replaced",
                "count",
                "credential",
                "legacy",
            )
        ],
        *[
            "broker_pk_status_" + f
            for f in (
                "new",
                "move",
                "etag",
                "domain",
                "qualification",
                "off",
                "occupied",
                "disclosure",
                "lost",
                "stale",
                "drift",
                "slot",
                "no_owner",
                "unsafe",
                "set_true",
                "set_false",
                "missing_echo",
                "wrong_echo",
                "changed_answer",
            )
        ],
        "broker_old",
        "broker_wrong",
        "broker_tamper",
        "broker_queue",
        "broker_off",
        "broker_lost",
        "broker_stop",
        "broker_missing",
        "broker_same",
        "broker_revoke",
    ],
)
def test_once(profile, monkeypatch, tmp_path, fault):
    p, pin, item = fixture(profile)
    special = fault.startswith("broker_pk_status_")
    variant = fault.removeprefix("broker_pk_status_")
    video = pin.video
    setting = fault in ("set_true", "set_false", "wrong_echo", "no_echo", "broker_pk_ok")
    synthetic = fault in ("set_true", "broker_pk_ok")
    item["status"].pop("containsSyntheticMedia", None)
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
        synthetic_media=synthetic,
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
    if fault != "missing_disclosure":
        proof["disclosure_etag"] = "old" if fault == "wrong_etag" else item["etag"]
        proof["disclosure"] = dict(
            mode="set" if setting else "preserve",
            source="owner_decision" if setting or fault == "wrong_source" else "studio",
            value=True if fault == "wrong_value" else synthetic,
            evidence="3" * 64,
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
    status = {k: item["status"][k] for k in a.q.FIELDS}
    if setting:
        status["containsSyntheticMedia"] = synthetic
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
        if special:
            assert req.url.params["part"] == "status" and "snippet" not in body
            if variant in ("set_true", "set_false", "missing_echo", "wrong_echo"):
                assert body["status"]["containsSyntheticMedia"] is (variant == "set_true")
            else:
                assert "containsSyntheticMedia" not in body["status"]
            writes.append(1)
            if variant == "lost":
                raise httpx.ReadTimeout("fixture")
            if variant == "stale":
                return httpx.Response(412)
            item["etag"] = "updated"
            item["status"].update(body["status"])
            if variant == "drift":
                item["snippet"]["title"] = "edited"
            echo = item["status"].copy()
            item["status"].pop("containsSyntheticMedia", None)
            if variant == "missing_echo":
                echo.pop("containsSyntheticMedia")
            if variant == "wrong_echo":
                echo["containsSyntheticMedia"] = True
            return httpx.Response(200, json=dict(etag=item["etag"], id=video, status=echo))
        writes.append(1)
        if fault in ("lost", "broker_lost"):
            raise httpx.ReadTimeout("fixture")
        if fault == "stale":
            return httpx.Response(412)
        item["etag"] = "updated"
        item["snippet"].update(body["snippet"])
        item["status"].update(body["status"])
        echoed = item["status"].copy()
        item["status"].pop("containsSyntheticMedia", None)
        if fault == "wrong_list":
            item["status"]["containsSyntheticMedia"] = True
        if fault == "wrong_echo":
            echoed["containsSyntheticMedia"] = True
        if fault == "no_echo":
            echoed.pop("containsSyntheticMedia")
        return httpx.Response(
            200, json={**item, "status": echoed, "id": "wrong" if fault == "echo" else video}
        )

    if fault.startswith("broker"):
        from youtube_mcp import native_broker as nb
        from youtube_mcp import server

        b = nb.Broker(p.channel, p.state, p.media, p.secrets, "schedule")
        assert "native_schedule" not in server.catalog(p)
        if fault == "broker_off":
            with pytest.raises(Refused):
                server.catalog(b)
            return
        monkeypatch.setenv("YT_NATIVE_BROKER_CHANNEL", p.channel)
        assert list(server.catalog(b)) == ["native_schedule"]
        owner = Ed25519PrivateKey.generate()
        records["enrollment.json"] = dict(
            channel=p.channel,
            enabled=True,
            since=1899999900,
            queue_key=proof["queue_key"],
            owner_key=owner.public_key().public_bytes_raw().hex(),
            client_sha256=proof["client_sha256"],
            conditional_qualified=True,
        )
        original = a.schedule

        def simulated(*args, **kwargs):
            return original(*args, **kwargs, transport=httpx.MockTransport(send))

        monkeypatch.setattr(a, "schedule", simulated)
        monkeypatch.setattr(a, "confirm", lambda *_: pytest.fail("Unexpected terminal path"))

        tool = "native_schedule"
        if special:
            from youtube_mcp import native_status

            tool = "native_status_schedule"
            assert tool not in server.catalog(b)
            monkeypatch.delenv("YT_NATIVE_EXECUTE")
            monkeypatch.setenv("YT_NATIVE_STATUS_CHANNEL", p.channel)
            if variant != "off":
                monkeypatch.setenv("YT_NATIVE_STATUS_EXECUTE", "one-existing-status")
            assert list(server.catalog(b)) == [tool]
            origin = "2030-12-01T00:00:00Z" if variant == "move" else None
            if origin or variant == "occupied":
                item["status"]["publishAt"] = "2030-12-01T00:00:00Z"
            body.pop("snippet")
            status_pin = {k: v for k, v in proof.items() if k not in ("metadata", "sha256")}
            status_pin.update(
                purpose=native_status.PURPOSE, production=True, unscheduled=origin is None
            )
            status_pin["from"] = origin
            records["status.json"] = status_pin
            if variant in ("set_true", "set_false", "missing_echo", "wrong_echo", "changed_answer"):
                proof["disclosure"].update(
                    mode="set", source="owner_decision", value=variant == "set_true"
                )
                body["status"]["containsSyntheticMedia"] = variant == "set_true"
            if variant == "disclosure":
                status_pin["disclosure"] = {
                    **status_pin["disclosure"],
                    "mode": "set",
                    "source": "studio",
                }
            if variant == "unsafe":
                item["snippet"]["title"] = "PRIVATE TEST"
            dispatch = native_status.dispatch
            monkeypatch.setattr(
                native_status,
                "dispatch",
                lambda p, r: dispatch(p, r, transport=httpx.MockTransport(send)),
            )

        def call(action, **kwargs):
            return server.dispatch(
                b, tool, dict(channel=p.channel, video=video, action=action, **kwargs)
            )

        pk = fault.startswith("broker_pk_")
        if pk:
            import cbor2
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.asymmetric import ec

            from youtube_mcp.native_passkey import enc

            device = ec.generate_private_key(ec.SECP256R1())
            point = device.public_key().public_numbers()
            rp = "review.example"
            credential = enc(b"fixture-id")
            enrollment = records["enrollment.json"]
            del enrollment["owner_key"]
            enrollment["passkey"] = dict(
                id=credential,
                userHandle=enc(b"fixture-owner"),
                counter=1,
                rpId=rp,
                publicKey=enc(
                    cbor2.dumps(
                        {1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32), -3: point.y.to_bytes(32)}
                    )
                ),
            )
        if variant in ("disclosure", "occupied", "unsafe") and special:
            with pytest.raises(Refused):
                call("preview")
            assert not writes
            return
        preview = call("preview")
        decision = preview["decision"]
        assert preview["body"] == body and not writes
        assert preview["disclosure"] == proof["disclosure"]
        assert "containsSyntheticMedia" not in preview["prior"]

        def sign(role, sk, claim):
            message = (
                b"publisher/standing/v1/" + role.encode() + b"\0" + a.canonical(claim).encode()
            )
            return dict(claim=claim, signature=sk.sign(message).hex())

        approval = sign(
            "native-owner",
            key if fault == "broker_wrong" else owner,
            dict(
                purpose="approve-native-public-v1",
                channel=p.channel,
                decision=decision,
                issued=1899999800 if fault == "broker_old" else 1900000000,
                nonce="c" * 64,
            ),
        )
        res = sign(
            "native-status-reservation"
            if special and variant != "domain"
            else "native-reservation",
            owner if fault == "broker_queue" else key,
            dict(
                state="native_status_exclusive_clear_v1"
                if special
                else "native_exclusive_clear_v1",
                decision=decision,
                id=decision,
                checked=1900000000,
            ),
        )
        if pk and fault != "broker_pk_legacy":
            case = fault.removeprefix("broker_pk_")
            opts = preview["publicKey"]
            assert (
                opts["userVerification"] == "required"
                and opts["allowCredentials"][0]["id"] == credential
            )
            client = json.dumps(
                dict(
                    type="webauthn.get",
                    origin="https://" + ("wrong.example" if case == "origin" else rp),
                    crossOrigin=case == "frame",
                    challenge=opts["challenge"],
                )
            ).encode()
            data = (
                hashlib.sha256(("wrong.example" if case == "rp" else rp).encode()).digest()
                + bytes([{"uv": 1, "up": 4}.get(case, 5)])
                + (1 if case == "count" else 2).to_bytes(4)
            )
            sig = device.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
            if case == "credential":
                credential = enc(b"other")
            approval = dict(
                id=credential,
                rawId=credential,
                type="public-key",
                response=dict(
                    clientDataJSON=enc(client),
                    authenticatorData=enc(data),
                    signature=enc(sig if case != "wrong" else b"invalid"),
                    userHandle=None,
                ),
            )
            if case == "expired":
                monkeypatch.setattr(a.time, "time", lambda: 1900000030)
                res = sign("native-reservation", key, {**res["claim"], "checked": 1900000030})
            if case == "queue":
                res = sign("native-reservation", owner, res["claim"])
            if case == "changed":
                decision = "d" * 64
                res = sign(
                    "native-reservation",
                    key,
                    {**res["claim"], "id": decision, "decision": decision},
                )
            if case == "replaced":
                assert call("preview")["publicKey"]["challenge"] != opts["challenge"]
        if special:
            if variant == "changed_answer":
                records["status.json"]["disclosure"]["value"] = True
            if variant == "etag":
                item["etag"] = "changed"
            if variant == "slot":
                records["status.json"]["target"] = "2031-01-02T00:00:00Z"
            if variant == "qualification":
                records["enrollment.json"]["conditional_qualified"] = False
            if variant == "no_owner":
                approval = None
        if fault == "broker_proof_change":
            proof["disclosure"]["evidence"] = "4" * 64
        if fault == "broker_tamper":
            item["etag"] = "tampered"
        if fault == "broker_stop":
            records["enrollment.json"]["enabled"] = False
        if fault == "broker_same":
            records["enrollment.json"]["owner_key"] = proof["queue_key"]
        if fault == "broker_revoke":
            records["enrollment.json"]["conditional_qualified"] = False

        def submit():
            return call(
                "submit",
                decision=decision,
                owner=None if fault == "broker_missing" else approval,
                reservation=res,
            )

        if (
            fault in ("broker", "broker_pk_ok")
            or special
            and variant in ("new", "move", "set_true", "set_false")
        ):
            receipt = submit()
            assert receipt["state"] == "verified" and receipt == call("receipt", decision=decision)
        else:
            with pytest.raises((Refused, InvalidSignature, httpx.ReadTimeout)):
                submit()
        if writes:
            with pytest.raises(Refused):
                submit()
        assert len(writes) == int(
            fault in ("broker", "broker_lost", "broker_pk_ok")
            or special
            and variant
            in (
                "new",
                "move",
                "lost",
                "stale",
                "drift",
                "set_true",
                "set_false",
                "missing_echo",
                "wrong_echo",
            )
        )
        return

    def execute():
        return a.schedule(p, transport=httpx.MockTransport(send), apply=fault != "preview")

    if fault == "preview":
        assert execute() == "preview" and not writes
        return
    if fault in ("ok", "set_true", "set_false"):
        assert execute() == "verified_synthetic"
    else:
        with pytest.raises((Refused, httpx.ReadTimeout, InvalidSignature)):
            execute()
    if writes:
        with pytest.raises(Refused):
            execute()
    assert len(writes) == int(
        fault
        in (
            "ok",
            "stale",
            "lost",
            "echo",
            "readback",
            "set_true",
            "set_false",
            "wrong_echo",
            "no_echo",
            "wrong_list",
        )
    )


def test_real_command_default_off(profile, monkeypatch):
    monkeypatch.delenv("YT_NATIVE_MANAGEMENT_CHANNEL", raising=False)
    with pytest.raises(Refused):
        a.schedule(profile, apply=True)


def test_noninteractive_refused(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(a, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False)))
    with pytest.raises(Refused):
        a.confirm({}, "x")


def test_broker_transport_isolated(profile, monkeypatch):
    import secrets

    from starlette.testclient import TestClient

    from youtube_mcp import native_broker as nb
    from youtube_mcp import server

    p = nb.Broker(profile.channel, profile.state, profile.media, profile.secrets, "schedule")
    token = "Bearer " + secrets.token_hex(32)
    monkeypatch.setattr(nb.Broker, "bearer", lambda self: token.encode())
    for key in ("YT_NATIVE_BROKER_CHANNEL", "YT_NATIVE_MANAGEMENT_CHANNEL"):
        monkeypatch.setenv(key, p.channel)
    with TestClient(server.PrivateHTTP(p, 8000), base_url="http://localhost:8000") as client:
        assert client.post("/mcp").status_code == 401
        client.headers.update(
            {"Authorization": token, "Accept": "application/json, text/event-stream"}
        )
        listing = client.post("/mcp", json=dict(jsonrpc="2.0", id=1, method="tools/list")).json()
        assert [t["name"] for t in listing["result"]["tools"]] == ["native_schedule"]
        assert listing["result"]["tools"][0]["annotations"]["destructiveHint"]
        assert client.post("/private/media-block").status_code == 404
        for name in ("execute_fresh", "execute_approved", "native_schedule"):
            r = client.post(
                "/mcp",
                json=dict(
                    jsonrpc="2.0",
                    id=2,
                    method="tools/call",
                    params=dict(name=name, arguments={"key": token}),
                ),
            )
            assert r.json()["result"]["isError"] and token not in r.text
