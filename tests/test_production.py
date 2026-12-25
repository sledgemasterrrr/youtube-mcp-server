"""Exercise private HTTP dispatch with ephemeral signing keys and a mock YouTube endpoint."""

import json
import secrets

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient

from tests.test_fresh import case
from youtube_mcp import server, standing


@pytest.mark.parametrize(
    "fault",
    [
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

        first = submit()
        second = submit()
        if fault in ("ok", "b", "c", "time", "lost"):
            expected = (
                "check_studio" if fault in ("time", "lost") else "scheduled_processing_unverified"
            )
            assert second["structuredContent"]["state"] == expected
            assert calls.count("POST") == calls.count("PUT") == 1
        else:
            assert first["isError"] and second["isError"]
            assert "POST" not in calls
