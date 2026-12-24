"""Synthetic assertions, disposable SQLite state and no publisher execution."""

import hashlib
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import cbor2
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from webauthn.helpers import bytes_to_base64url as enc

from tests.owner_proof import Enrollment, consume, issue
from youtube_mcp import jobs
from youtube_mcp.config import Refused
from youtube_mcp.utils.quota import database


@pytest.fixture
def sample(profile):
    p = replace(profile, mode="stage", fresh_channel=profile.channel)
    key = Ed25519PrivateKey.generate()
    public = cbor2.dumps({1: 1, 3: -8, -1: 6, -2: key.public_key().public_bytes_raw()})
    pin = Enrollment(
        secrets.token_bytes(32),
        secrets.token_bytes(32),
        public,
        "review.example.invalid",
        p.channel,
        1,
    )
    plan = dict(
        intent="NEW_PRODUCTION_PUBLIC_RELEASE",
        privacy="private",
        notify_subscribers=False,
        video_sha256="a" * 64,
        publish_at="2099-01-01T00:00:00Z",
        metadata={"title": "Ice"},
    )
    job = jobs.preview(p, "fresh", plan)["job_id"]

    def sign(ch, flags=5, origin=None, rp=None, cross=False, corrupt=False, owner=None, count=0):
        client = json.dumps(
            {
                "type": "webauthn.get",
                "challenge": enc(ch),
                "origin": origin or "https://" + pin.rp,
                "crossOrigin": cross,
            }
        ).encode()
        auth = (
            hashlib.sha256((rp or pin.rp).encode()).digest()
            + bytes([flags])
            + count.to_bytes(4, "big")
        )
        sig = key.sign(auth + hashlib.sha256(client).digest())
        return json.dumps(
            dict(
                type="public-key",
                id=enc(pin.credential),
                rawId=enc(pin.credential),
                response=dict(
                    authenticatorData=enc(auth),
                    clientDataJSON=enc(client),
                    signature=enc(sig[:-1] if corrupt else sig),
                    userHandle=enc(owner or pin.owner),
                ),
            )
        ).encode()

    return p, pin, job, plan, sign


@pytest.mark.parametrize(
    "options",
    [
        dict(flags=1),
        dict(flags=4),
        dict(origin="https://other.invalid"),
        dict(rp="other.invalid"),
        dict(cross=True),
        dict(corrupt=True),
        dict(owner=b"other"),
    ],
)
def test_invalid(sample, options):
    p, pin, job, _, sign = sample
    ch = issue(p, pin, job)
    with pytest.raises(Refused, match="^Owner proof rejected$"):
        consume(p, pin, job, sign(ch, **options))
    assert jobs.status(p, job)["state"] == "preview"


@pytest.mark.parametrize(
    "patch",
    [
        dict(video_sha256="b" * 64),
        dict(publish_at="2099-01-02T00:00:00Z"),
        dict(metadata={"title": "Changed"}),
    ],
)
def test_substitution(sample, patch):
    p, pin, job, plan, sign = sample
    proof = sign(issue(p, pin, job))
    other = jobs.preview(p, "fresh", {**plan, **patch})["job_id"]
    issue(p, pin, other)
    with pytest.raises(Refused):
        consume(p, pin, other, proof)


def test_pins_and_expiry(sample, monkeypatch):
    p, pin, job, _, sign = sample
    proof = sign(issue(p, pin, job))
    with pytest.raises(Refused):
        issue(replace(p, fresh_channel=""), pin, job)
    with pytest.raises(Refused):
        consume(replace(p, fresh_channel=""), pin, job, proof)
    for changed in [
        replace(pin, channel="UC" + "z" * 22),
        replace(pin, generation=2),
        replace(pin, initial_counter=1),
    ]:
        with pytest.raises(Refused):
            consume(p, changed, job, proof)
    newer = sign(issue(p, pin, job))
    with pytest.raises(Refused):
        consume(p, pin, job, proof)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 91)
    with pytest.raises(Refused):
        consume(p, pin, job, newer)


def test_race_and_replay(sample):
    p, pin, job, _, sign = sample
    proof = sign(issue(p, pin, job))

    def claim():
        try:
            consume(p, pin, job, proof)
            return True
        except Refused:
            return False

    with ThreadPoolExecutor(2) as pool:
        results = [pool.submit(claim) for _ in range(2)]
    assert sum(r.result() for r in results) == 1
    assert not claim()
    assert jobs.status(p, job)["state"] == "check_studio"
    with database(p) as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 2


def test_slot_conflict_rolls_back(sample):
    p, pin, job, plan, sign = sample
    proof = sign(issue(p, pin, job))
    with database(p) as db:
        db.execute("INSERT INTO attempts VALUES(?)", ("fresh-slot:" + plan["publish_at"],))
    with pytest.raises(Refused):
        consume(p, pin, job, proof)
    with database(p) as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM counters").fetchone()[0] == 0
    assert jobs.status(p, job)["state"] == "preview"
