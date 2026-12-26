"""Exercise private HTTP dispatch with ephemeral signing keys and a mock YouTube endpoint."""

import hashlib
import json
import secrets

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient

from tests.test_fresh import IMAGE_SHA, case
from youtube_mcp import jobs, server, standing
from youtube_mcp.config import Refused


@pytest.mark.parametrize(
    "fault",
    [
        *[
            "device_" + x
            for x in (
                "ok",
                "thumbnail",
                "thumbnail_stop",
                "expired",
                "other",
                "inactive",
                "mutate",
                "rollback",
                "downgrade",
                "origin",
                "uv",
                "renew",
                "signer",
                "claim",
                "census",
                "producer",
                "revoked",
                "owner",
                "wrong_channel",
                "tamper",
                "off",
            )
        ],
        "ok",
        "b",
        "c",
        "lost",
        "identity",
        "time",
        "tamper",
        "scope",
        "off",
        "old",
        "blocked",
        "stopped",
        "missing",
        "forged",
        "audience",
        "category",
        "daily",
        "total",
        "shared",
        "substitute",
        "stale",
        "held",
        "wrong_role",
        "renewal",
        "wrong_policy",
    ],
)
def test_production(profile, monkeypatch, fault):
    p, api, r, args, calls, clock = case(
        profile,
        monkeypatch,
        fault if fault in ("b", "c") else "a",
        fault,
        intake=fault != "missing",
        thumbnail=fault.startswith("device_thumbnail"),
    )
    monkeypatch.setattr(server, "YouTube", lambda *args: api)
    monkeypatch.setenv("YT_STANDING_CHANNEL", p.channel)
    monkeypatch.setenv("YT_PRODUCTION_CHANNEL", "disabled" if fault == "off" else p.channel)
    keys = {"UC" + x * 22: [Ed25519PrivateKey.generate() for _ in range(3)] for x in "abc"}
    owner, reserver, census = keys[p.channel]
    signer = reserver if fault == "shared" else Ed25519PrivateKey.generate()

    def public(key):
        return key.public_key().public_bytes_raw().hex()

    def sign(key, role, obj):
        return key.sign(
            b"publisher/standing/v1/" + role.encode() + b"\0" + standing.canonical(obj)
        ).hex()

    now = clock[0]
    policy = dict(
        channel=p.channel,
        purpose="new-production-only-v1",
        signer=public(signer),
        claim_key=public(reserver),
        census_key=public(census),
        start=now - 100000,
        end=now + 86400 * 30,
        limit=5,
        daily=1,
        horizon=86400,
        category="22" if fault == "category" else "28",
        made_for_kids=fault == "audience",
        excluded=[args["sha256"]] if fault == "blocked" else [],
    )
    if fault == "scope":
        policy["channel"] = "UC" + "z" * 22
    if fault == "renewal":
        policy["end"] = now + 86400 * 91
    pid = standing.digest(policy)
    pins = dict(
        profiles={ch: [public(k) for k in group] for ch, group in keys.items()},
        active=pid,
        since=now - 200000,
        policy=policy,
        signature=sign(signer if fault == "forged" else owner, "production-policy", policy),
    )
    if fault == "substitute":
        reserver = Ed25519PrivateKey.generate()
        pins["profiles"][p.channel][1] = public(reserver)
    if fault == "tamper":
        policy["limit"] = 6
    token = secrets.token_hex(32)
    for name, value in [("standing.json", json.dumps(pins)), ("mcp.token", token)]:
        path = p.secrets / name
        path.touch(mode=0o600)
        path.write_text(value)
    lease = dict(
        purpose="standing-fresh-production-v1",
        channel=p.channel,
        jobs=[r.job_id],
        start=now - 1,
        end=now + 86000,
        limit=1,
        horizon=86400,
    )
    link = dict(
        channel=p.channel,
        lease=standing.digest(lease),
        job=r.job_id,
        media=args["sha256"],
        slot=args["publish_at"],
        id=secrets.token_hex(32),
    )
    claim = dict(**link, state="durably_reserved_new_production", issued=now)
    evidence = dict(
        **link,
        checked=now,
        evidence="e" * 64,
        complete=True,
        conflict=False,
        held=fault == "held",
        prior_attempt=False,
    )
    role = "production-lease/" + pid
    if fault == "wrong_role":
        role = "lease"
    if fault == "wrong_policy":
        role = "production-lease/" + "0" * 64
    proof = dict(
        lease=lease,
        claim=claim,
        census=evidence,
        signatures=dict(
            lease=sign(signer, role, lease),
            claim=sign(reserver, "claim", claim),
            census=sign(census, "census", evidence),
        ),
    )
    if fault == "stopped":
        server.dispatch(
            p,
            "stop_standing",
            dict(
                lease=pid,
                signature=sign(owner, "stop", dict(channel=p.channel, lease=pid, event="stop")),
            ),
        )
    if fault == "stale":
        clock[0] += 31
    if fault in ("daily", "total", "old"):
        with standing.database(p) as db:
            if fault == "old":
                db.execute("UPDATE intake_seals SET at_s=?", (policy["start"],))
            else:
                db.execute(
                    "CREATE TABLE standing_claims(job TEXT PRIMARY KEY,claim TEXT UNIQUE,lease TEXT,started INTEGER,evidence TEXT)"
                )
                db.executemany(
                    "INSERT INTO standing_claims VALUES(?,?,?,?,?)",
                    [
                        (
                            str(i),
                            str(i),
                            "other",
                            now - (90000 if fault == "total" else 42),
                            "digest",
                        )
                        for i in range(5 if fault == "total" else 1)
                    ],
                )
    with TestClient(server.PrivateHTTP(p, 8000), base_url="http://localhost:8000") as client:

        def submit():
            resp = client.post(
                "/mcp",
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json, text/event-stream",
                },
                json=dict(
                    jsonrpc="2.0",
                    method="tools/call",
                    id=1,
                    params=dict(
                        name="execute_standing", arguments=dict(**r.model_dump(), proof=proof)
                    ),
                ),
            )
            return resp.json()["result"]

        if fault.startswith("device_"):
            import cbor2
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.asymmetric import ec

            from youtube_mcp.native_passkey import enc

            original = json.dumps(pins)
            del pins["signature"]
            pins["generation"] = 7
            config = p.secrets / "standing.json"
            config.write_text(json.dumps(pins))
            device = ec.generate_private_key(ec.SECP256R1())
            point = device.public_key().public_numbers()
            rp = "review.example"
            credential = dict(
                id=enc(b"fixture"),
                rpId=rp,
                userHandle=enc(b"owner"),
                counter=0,
                publicKey=enc(
                    cbor2.dumps(
                        {1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32), -3: point.y.to_bytes(32)}
                    )
                ),
            )
            enrollment = dict(channel=p.channel, since=pins["since"], passkey=credential)
            owner_path = p.secrets / "standing-owner.json"
            owner_path.touch(mode=0o600)
            owner_path.write_text(json.dumps(enrollment))
            if fault != "device_off":
                monkeypatch.setenv("YT_POLICY_CHANNEL", p.channel)
            clock[0] = policy["start"] - 60

            def rpc(action, **kwargs):
                res = client.post(
                    "/mcp",
                    headers={
                        "Authorization": "Bearer " + token,
                        "Accept": "application/json, text/event-stream",
                    },
                    json=dict(
                        jsonrpc="2.0",
                        method="tools/call",
                        id=2,
                        params=dict(
                            name="standing_policy",
                            arguments=dict(channel=p.channel, action=action, **kwargs),
                        ),
                    ),
                )
                return res.json()["result"]

            if fault == "device_off":
                assert "standing_policy" not in server.catalog(p)
                assert submit()["isError"]
                return
            preview = rpc("preview")["structuredContent"]
            assert preview["policy"] == policy and preview["policyId"] == pid
            assert not rpc("status")["structuredContent"]["commissioned"]
            options = preview["publicKey"]
            client_data = json.dumps(
                dict(
                    type="webauthn.get",
                    origin="https://" + ("wrong.example" if fault == "device_origin" else rp),
                    challenge=options["challenge"],
                )
            ).encode()
            auth_data = hashlib.sha256(rp.encode()).digest() + bytes(
                [1 if fault == "device_uv" else 5, 0, 0, 0, 1]
            )
            sig = device.sign(
                auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
            )
            assertion = dict(
                id=credential["id"],
                rawId=credential["id"],
                type="public-key",
                response=dict(
                    clientDataJSON=enc(client_data),
                    authenticatorData=enc(auth_data),
                    signature=enc(sig),
                ),
            )

            def activate():
                return rpc("activate", decision=preview["decision"], owner=assertion)

            if fault == "device_expired":
                clock[0] += 30
            if fault == "device_other":
                rpc("preview")
            if fault == "device_mutate":
                config.write_text(json.dumps({**pins, "generation": 8}))
            if fault == "device_wrong_channel":
                owner_path.write_text(json.dumps({**enrollment, "channel": "UC" + "z" * 22}))
            if fault in (
                "device_wrong_channel",
                "device_expired",
                "device_other",
                "device_mutate",
                "device_origin",
                "device_uv",
            ):
                assert activate()["isError"] and not calls
                return
            if fault != "device_inactive":
                assert activate()["structuredContent"]["commissioned"]
                assert activate()["isError"]
                assert not calls
            if fault == "device_renew":
                config.write_text(json.dumps({**pins, "generation": 8}))
                assert rpc("preview")["isError"]
                return
            clock[0] = now
            if fault == "device_rollback":
                config.write_text(json.dumps({**pins, "generation": 6}))
            if fault == "device_downgrade":
                config.write_text(original)
            if fault == "device_owner":
                owner_path.write_text(json.dumps({**enrollment, "since": pins["since"] + 1}))
            if fault == "device_tamper":
                config.write_text(json.dumps({**pins, "since": pins["since"] + 1}))
            if fault == "device_signer":
                pins["profiles"][p.channel][0] = public(Ed25519PrivateKey.generate())
                config.write_text(json.dumps(pins))
            if fault == "device_revoked":
                server.dispatch(
                    p,
                    "stop_standing",
                    dict(
                        lease=pid,
                        signature=sign(
                            owner, "stop", dict(channel=p.channel, lease=pid, event="stop")
                        ),
                    ),
                )
            if fault in ("device_claim", "device_census", "device_producer"):
                proof["signatures"][
                    {
                        "device_claim": "claim",
                        "device_census": "census",
                        "device_producer": "lease",
                    }[fault]
                ] = "0" * 128
            if fault == "device_ok":
                assert rpc("status")["structuredContent"]["active"]
        first = submit()
        second = submit()
        if fault.startswith("device_thumbnail") or fault in (
            "ok",
            "device_ok",
            "b",
            "c",
            "time",
            "lost",
        ):
            expected = (
                "check_studio" if fault in ("time", "lost") else "scheduled_processing_unverified"
            )
            assert second["structuredContent"]["state"] == expected
            assert calls.count("POST") == calls.count("PUT") == 1
            if fault == "device_thumbnail_stop":
                owned = api.owned

                def stop_after_read(*args, **kwargs):
                    resource = owned(*args, **kwargs)
                    standing.stop(
                        p,
                        standing.Stop(
                            lease=pid,
                            signature=sign(
                                owner, "stop", dict(channel=p.channel, lease=pid, event="stop")
                            ),
                        ),
                    )
                    return resource

                monkeypatch.setattr(api, "owned", stop_after_read)
                with pytest.raises(Refused):
                    server.dispatch(p, "finish_fresh_thumbnail", {"job_id": r.job_id})
                assert not jobs.thumbnail_attempted(p, r.job_id)
                assert calls.count("POST") == 1
            if fault == "device_thumbnail":
                result = server.dispatch(p, "finish_fresh_thumbnail", {"job_id": r.job_id})
                assert result["thumbnail_sha256"] == IMAGE_SHA
        else:
            assert first["isError"] and second["isError"]
            assert "POST" not in calls
