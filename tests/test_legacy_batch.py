import hashlib
import json
from datetime import UTC, datetime

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from tests.test_fresh import case
from youtube_mcp import jobs, legacy_batch, media, server, standing
from youtube_mcp.config import Refused
from youtube_mcp.native_passkey import enc
from youtube_mcp.tools import fresh


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "uv",
        "scope",
        "notify",
        "expired",
        "tamper",
        "order",
        "queue",
        "slow",
        "no_lease",
        "timeout",
    ],
)
def test_batch(profile, monkeypatch, fault):
    slow = fault in ("slow", "no_lease", "timeout")
    if slow:
        monkeypatch.setattr(media, "CHUNK", 24)
    p, api, r, _, calls, clock = case(
        profile, monkeypatch, legacy=True, failure="expired_final" if slow else ""
    )
    assert "legacy_batch" not in server.catalog(p)
    monkeypatch.setenv("YT_LEGACY_BATCH_CHANNEL", p.channel)
    key = ed25519.Ed25519PrivateKey.generate()
    plan = jobs.status(p, r.job_id)["plan"]
    del plan["legacy_handoff_digest"]
    entries = []
    for i in range(6):
        item = json.loads(json.dumps(plan))
        item["publish_at"] = datetime.fromtimestamp(clock[0] + 7200 + i * 86400, UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        if i:
            item["video_sha256"] = f"{i:064x}"
            item["metadata"]["file"] = "release-" + item["video_sha256"] + ".mp4"
        entries.append(dict(source=dict(id=str(i), revision="2025-01-01T00:00:00Z"), plan=item))
    pin = dict(
        issued=clock[0],
        until=clock[0] + 3600,
        channel=p.channel,
        batch_sha256="c" * 64,
        entries=entries,
        queue_key=key.public_key().public_bytes_raw().hex(),
    )
    path = p.secrets / "legacy-six.json"
    path.touch(mode=0o600)
    if fault == "notify":
        plan = entries[0]["plan"]
        plan["notify_subscribers"] = False
    path.write_text(json.dumps(pin))
    device = ec.generate_private_key(ec.SECP256R1())
    point = device.public_key().public_numbers()
    rp = "review.example"
    credential = dict(
        id=enc(b"fixture"),
        rpId=rp,
        userHandle=enc(b"owner"),
        counter=0,
        publicKey=enc(
            cbor2.dumps({1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32), -3: point.y.to_bytes(32)})
        ),
    )
    enrollment = dict(channel=p.channel, since=clock[0], passkey=credential)
    owner_path = p.secrets / "standing-owner.json"
    owner_path.touch(mode=0o600)
    owner_path.write_text(json.dumps(enrollment))

    def call(action, **kwargs):
        return server.dispatch(p, "legacy_batch", dict(channel=p.channel, action=action, **kwargs))

    if fault == "notify":
        with pytest.raises(Refused):
            call("preview")
        return
    assert call("status") == {"state": "not_authorized"}
    preview = call("preview")
    decision = preview["decision"]
    options = preview["publicKey"]
    client_data = json.dumps(
        dict(
            type="webauthn.get",
            origin="https://" + ("wrong.example" if fault == "device_origin" else rp),
            challenge=options["challenge"],
        )
    ).encode()
    auth_data = hashlib.sha256(rp.encode()).digest() + bytes(
        [1 if fault == "uv" else 5, 0, 0, 0, 1]
    )
    sig = device.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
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
    if fault == "scope":
        entries[5]["source"]["id"] = "other"
        path.write_text(json.dumps(pin))

    def activate():
        return call("activate", decision=decision, owner=assertion)

    if fault in ("scope", "uv"):
        with pytest.raises(Refused):
            activate()
        return
    assert (
        activate()
        == call("status")
        == dict(state="authorized", decision=decision, until=pin["until"])
    )
    with pytest.raises(Refused):
        activate()
    if fault == "expired":
        clock[0] += 3601
    job = r.job_id
    if fault in ("tamper", "order"):
        payload = dict(entries[int(fault == "order")]["plan"], legacy_handoff_digest="b" * 64)
        if fault == "tamper":
            payload["metadata"]["title"] = "different"
        job = jobs.preview(p, "fresh", payload)["job_id"]
    monkeypatch.setenv("YT_LEGACY_NOTIFY_JOB", job)
    claim = dict(decision=decision, job_id=job, checked=clock[0], state="legacy_exclusive_clear_v1")
    if fault in ("slow", "timeout", "queue"):
        claim["transfer_until"] = clock[0] + (31 if fault == "timeout" else 900)
    sig = key.sign(b"publisher/standing/v1/legacy-six-reservation\0" + standing.canonical(claim))
    reservation = dict(claim=claim, signature=sig.hex())
    if fault == "queue":
        clock[0] += 31
    if fault != "ok" and not slow:
        with pytest.raises(Refused):
            legacy_batch.guard(p, job, decision, reservation, consume=True)
        return
    req = fresh.Legacy(**r.model_dump(), decision=decision, reservation=reservation)
    if fault in ("no_lease", "timeout"):
        with pytest.raises(Refused):
            fresh.execute(api, req)
        assert fresh.execute(api, req)["state"] == "check_studio"
        assert calls.count("POST") == calls.count("PUT") == 1
        return
    assert fresh.execute(api, req)["state"] == "scheduled_processing_unverified"
    assert fresh.execute(api, req)["state"] == "scheduled_processing_unverified"
    assert calls.count("PUT") == (2 if slow else 1)
    with pytest.raises(Refused):
        legacy_batch.guard(p, job, decision, reservation, consume=True)
    assert calls.count("POST") == 1
    if fault == "ok":
        next_job = jobs.preview(
            p, "fresh", dict(entries[1]["plan"], legacy_handoff_digest="d" * 64)
        )["job_id"]
        monkeypatch.setenv("YT_LEGACY_NOTIFY_JOB", next_job)
        claim["job_id"] = next_job
        sig = key.sign(
            b"publisher/standing/v1/legacy-six-reservation\0" + standing.canonical(claim)
        )
        second = dict(claim=claim, signature=sig.hex())
        with pytest.raises(Refused):
            legacy_batch.guard(p, next_job, decision, second, consume=True)
        jobs.progress(p, job, "abcdefghijk", "scheduled_processed")
        legacy_batch.guard(p, next_job, decision, second, consume=True)
        with pytest.raises(Refused):
            legacy_batch.guard(p, next_job, decision, second, consume=True)
        assert calls.count("POST") == 1
