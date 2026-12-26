"""Verify channel-specific offline owner consent and one fresh reservation."""

import hashlib
import json
import os
import re
import sqlite3
import time
from datetime import datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from youtube_mcp import jobs
from youtube_mcp.api import Json
from youtube_mcp.config import Profile, secret
from youtube_mcp.config import require as check
from youtube_mcp.tools.publishing import Input, Upload
from youtube_mcp.utils.quota import database


class Proof(Input):
    lease: Json
    claim: Json
    census: Json
    signatures: dict[str, str]


def enabled(p: Profile) -> bool:
    return p.fresh_enabled and os.environ.get("YT_STANDING_CHANNEL") == p.channel


def canonical(obj: Json) -> bytes:
    return jobs.canonical(obj).encode()


def digest(obj: Json) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def verify(key: bytes, role: str, data: Json, signature: bytes) -> None:
    Ed25519PublicKey.from_public_bytes(key).verify(
        signature, b"publisher/standing/v1/" + role.encode() + b"\0" + canonical(data)
    )


def validate(
    pins: dict[str, list[bytes]],
    channel: str,
    plan: Json,
    lease: Json,
    claim: Json,
    census: Json,
    signatures: dict[str, bytes],
    now: int,
    created: int,
    media_sha: str,
    *,
    lease_role: str = "lease",
) -> None:
    check(
        len(pins) == 3
        and channel in pins
        and all(re.fullmatch(r"UC[\w-]{22}", x, re.ASCII) for x in pins)
    )
    check(
        len({k for keys in pins.values() for k in keys}) == 9
        and all(len(keys) == 3 for keys in pins.values())
    )
    for key, role, data in zip(
        pins[channel], ("lease", "claim", "census"), (lease, claim, census), strict=True
    ):
        verify(key, lease_role if role == "lease" else role, data, signatures[role])
    check(set(lease) == set("channel start end limit horizon jobs purpose".split()))
    check(lease["channel"] == channel and lease["purpose"] == "standing-fresh-production-v1")
    start, end, limit, horizon = (lease[k] for k in ("start", "end", "limit", "horizon"))
    check(
        all(
            type(x) is int
            for x in (start, end, limit, horizon, created, now, claim["issued"], census["checked"])
        )
    )
    check(start < created <= claim["issued"] <= census["checked"] <= now < end <= start + 7 * 86400)
    check(now - claim["issued"] <= 60 and now - census["checked"] <= 30)
    check(1 <= limit <= 10 and 3600 < horizon <= 7 * 86400)
    job, lid = digest(plan), digest(lease)
    check(type(lease["jobs"]) is list and 1 <= len(lease["jobs"]) <= 10 and job in lease["jobs"])
    check(len(set(lease["jobs"])) == len(lease["jobs"]))
    check(all(re.fullmatch("[a-f0-9]{64}", x) for x in lease["jobs"]))
    meta, slot = plan["metadata"], plan["publish_at"]
    check(canonical(Upload.model_validate(meta, strict=True).model_dump()) == canonical(meta))
    check(re.fullmatch("[a-f0-9]{64}", media_sha) and meta["file"] == f"release-{media_sha}.mp4")
    check(
        meta["thumbnail"] is None
        or (
            re.fullmatch(r"production-lease/[a-f0-9]{64}", lease_role) is not None
            and re.fullmatch(r"thumbnail-[a-f0-9]{64}\.(jpg|png)", meta["thumbnail"]) is not None
        )
    )
    check(not re.search(r"\b(test|dummy|fixture|smoke|sample)\b", meta["title"], re.I))
    check(
        canonical(plan)
        == canonical(
            dict(
                channel=channel,
                action="fresh",
                metadata=meta,
                video_sha256=media_sha,
                privacy="private",
                notify_subscribers=False,
                intent="NEW_PRODUCTION_PUBLIC_RELEASE",
                publish_at=slot,
            )
        )
    )
    check(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", slot))
    check(now + 3600 < datetime.fromisoformat(slot).timestamp() <= min(end, now + horizon))
    check(re.fullmatch("[0-9a-f]{64}", claim["id"]))
    link = dict(channel=channel, lease=lid, job=job, media=media_sha, slot=slot, id=claim["id"])
    check(
        canonical(claim)
        == canonical(dict(**link, issued=claim["issued"], state="durably_reserved_new_production"))
    )
    check(
        canonical(census)
        == canonical(
            dict(
                **link,
                checked=census["checked"],
                complete=True,
                evidence=census["evidence"],
                conflict=False,
                held=False,
                prior_attempt=False,
            )
        )
    )
    check(re.fullmatch("[0-9a-f]{64}", census["evidence"]))


class Stop(Input):
    lease: str
    signature: str


def stop(p: Profile, request: Stop) -> Json:
    check(enabled(p) and re.fullmatch("[0-9a-f]{64}", request.lease))
    pins = json.loads(secret(p.secrets / "standing.json"))
    verify(
        bytes.fromhex(pins["profiles"][p.channel][0]),
        "stop",
        dict(channel=p.channel, lease=request.lease, event="stop"),
        bytes.fromhex(request.signature),
    )
    with database(p) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS standing_stops(lease TEXT PRIMARY KEY, at_s INTEGER, proof TEXT)"
        )
        db.execute(
            "INSERT OR IGNORE INTO standing_stops VALUES(?,?,?)",
            (request.lease, int(time.time()), request.signature),
        )
    return {"stopped": request.lease}


def policy_bounds(p: Profile, pins: Json, keys: dict[str, list[bytes]]) -> None:
    policy = pins["policy"]
    pid = digest(policy)
    check(pins["active"] == pid and type(pins["since"]) is int)
    check(
        set(policy)
        == set(
            "purpose channel signer claim_key census_key start end limit daily horizon category made_for_kids excluded".split()
        )
    )
    check(policy["purpose"] == "new-production-only-v1" and policy["channel"] == p.channel)
    check(
        policy["claim_key"] == keys[p.channel][1].hex()
        and policy["census_key"] == keys[p.channel][2].hex()
    )
    check(re.fullmatch("[0-9a-f]{64}", policy["signer"]))
    signer = bytes.fromhex(policy["signer"])
    check(all(signer not in group for group in keys.values()))
    check(len(keys[p.channel]) == 3 and len({k for group in keys.values() for k in group}) == 9)
    start, end, limit, daily, horizon = (
        policy[k] for k in ("start", "end", "limit", "daily", "horizon")
    )
    check(all(type(v) is int for v in (start, end, limit, daily, horizon)))
    check(1 <= daily <= 3 and daily <= limit <= 90 and 3600 < horizon <= 604800)
    check(pins["since"] <= start < end <= start + 90 * 86400)
    check(
        type(policy["made_for_kids"]) is bool
        and re.fullmatch("[1-9][0-9]{0,2}", policy["category"])
    )
    check(
        type(policy["excluded"]) is list
        and all(re.fullmatch("[a-f0-9]{64}", x) for x in policy["excluded"])
    )


def production_role(
    p: Profile,
    plan: Json,
    proof: Proof,
    created: int,
    db: sqlite3.Connection,
    pins: Json,
    keys: dict[str, list[bytes]],
) -> str:
    """Authorize a single new production job under an independently pinned owner mandate."""
    check(os.getenv("YT_PRODUCTION_CHANNEL") == p.channel)
    check(os.getenv("YT_INTAKE_CHANNEL") == p.channel)
    policy_bounds(p, pins, keys)
    policy = pins["policy"]
    pid = digest(policy)
    if "generation" in pins:
        from youtube_mcp.policy_device import authorized

        authorized(p, pins, db)
    else:
        check(set(pins) == {"profiles", "active", "since", "policy", "signature"})
        verify(keys[p.channel][0], "production-policy", policy, bytes.fromhex(pins["signature"]))
    signer = bytes.fromhex(policy["signer"])
    start, end, limit, daily, horizon = (
        policy[k] for k in ("start", "end", "limit", "daily", "horizon")
    )
    lease = proof.lease
    now = int(time.time())
    check(
        pins["since"]
        <= start
        <= lease["start"]
        < created
        <= now
        < lease["end"]
        <= end
        <= start + 90 * 86400
    )
    check(lease["jobs"] == [digest(plan)] and lease["limit"] == 1 and lease["horizon"] <= horizon)
    meta = plan["metadata"]
    check(
        meta["category_id"] == policy["category"]
        and meta["made_for_kids"] is policy["made_for_kids"]
    )
    excluded = policy["excluded"]
    check(type(excluded) is list and all(re.fullmatch("[0-9a-f]{64}", x) for x in excluded))
    sha = plan["video_sha256"]
    check(sha not in excluded)
    check(
        db.execute(
            "SELECT 1 FROM intake JOIN intake_seals USING(sha) WHERE sha=? AND sealed=1 AND at_s>? AND at_s<=?",
            (sha, start, created),
        ).fetchone()
    )
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='standing_stops'").fetchone():
        check(not db.execute("SELECT 1 FROM standing_stops WHERE lease=?", (pid,)).fetchone())
    # Count held attempts too, even when a new one-job lease is issued.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='standing_claims'").fetchone():
        for since, cap in ((start, limit), (now - 86400, daily)):
            check(
                db.execute(
                    "SELECT count(*) FROM standing_claims WHERE started>=? AND job<>?",
                    (since, digest(plan)),
                ).fetchone()[0]
                < cap
            )
    keys[p.channel][0] = signer
    return "production-lease/" + pid


def guard(
    p: Profile, plan: Json, proof: Proof, created: int, *, db: sqlite3.Connection | None = None
) -> str:
    if db is None:
        with database(p) as conn:
            return guard(p, plan, proof, created, db=conn)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='standing_stops'").fetchone():
        check(
            not db.execute(
                "SELECT 1 FROM standing_stops WHERE lease=?", (digest(proof.lease),)
            ).fetchone()
        )
    check(enabled(p))
    pins = json.loads(secret(p.secrets / "standing.json"))
    check(set(proof.signatures) == {"lease", "claim", "census"})
    keys = {ch: [bytes.fromhex(k) for k in group] for ch, group in pins["profiles"].items()}
    if (
        "generation" not in pins
        and db.execute("SELECT 1 FROM sqlite_master WHERE name='policy_decisions'").fetchone()
    ):
        check(not db.execute("SELECT 1 FROM policy_decisions").fetchone())
    role = "lease"
    if "policy" in pins:
        role = production_role(p, plan, proof, created, db, pins, keys)
    else:
        check(set(pins) == {"profiles", "active", "since"})
        check(
            pins["active"] == digest(proof.lease)
            and type(pins["since"]) is int
            and pins["since"] <= proof.lease["start"]
        )
    validate(
        keys,
        p.channel,
        plan,
        proof.lease,
        proof.claim,
        proof.census,
        {k: bytes.fromhex(v) for k, v in proof.signatures.items()},
        int(time.time()),
        created,
        plan["video_sha256"],
        lease_role=role,
    )
    return digest(pins)


def reserve(p: Profile, plan: Json, proof: Proof, created: int, measured: str) -> None:
    job, lid = digest(plan), digest(proof.lease)
    check(measured == plan["video_sha256"])
    with database(p) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS standing_claims(
            job TEXT PRIMARY KEY, claim TEXT UNIQUE, lease TEXT, started INTEGER, evidence TEXT)""")
        guard(p, plan, proof, created, db=db)
        check(
            db.execute("SELECT count(*) FROM standing_claims WHERE lease=?", (lid,)).fetchone()[0]
            < proof.lease["limit"]
        )
        check(
            not db.execute(
                "SELECT 1 FROM jobs WHERE id<>? AND json_extract(plan,'$.video_sha256')=? AND state!='preview'",
                (job, measured),
            ).fetchone()
        )
        db.execute(
            "INSERT INTO standing_claims VALUES(?,?,?,?,?)",
            (job, proof.claim["id"], lid, int(time.time()), digest(proof.model_dump())),
        )
        db.execute("INSERT INTO attempts VALUES (?)", ("upload:" + measured,))
        db.execute("INSERT INTO attempts VALUES (?)", ("fresh-slot:" + plan["publish_at"],))
        check(
            db.execute(
                """UPDATE jobs SET state='check_studio',expires=NULL
            WHERE id=? AND state='preview' AND plan=? AND created=? AND expires>?""",
                (job, jobs.canonical(plan), created, time.time()),
            ).rowcount
            == 1
        )
        pin = guard(p, plan, proof, created, db=db)
        if plan["metadata"]["thumbnail"] is not None:
            db.execute("UPDATE jobs SET expires=? WHERE id=?", (proof.lease["end"], job))
            db.execute("""CREATE TABLE IF NOT EXISTS standing_images(
                job TEXT PRIMARY KEY, claim TEXT UNIQUE, lease TEXT, evidence TEXT,
                pins TEXT, ends INTEGER)""")
            db.execute(
                "INSERT INTO standing_images SELECT job,claim,lease,evidence,?,? "
                "FROM standing_claims WHERE job=?",
                (pin, proof.lease["end"], job),
            )


def image_guard(p: Profile, row: Json, *, claim_digest: str | None = None) -> None:
    """Commit of the guarded claim admits the write. A later stop cannot undo it."""
    with database(p) as db:  # BEGIN IMMEDIATE, shared with stop_standing.
        _check_image(p, row, db)
        if claim_digest is not None:
            jobs.claim_thumbnail(db, row["job_id"], row["video_id"], claim_digest)


def _check_image(p: Profile, row: Json, db: sqlite3.Connection) -> None:
    job, plan = row["job_id"], row["plan"]

    def present(table: str) -> bool:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone())

    claim = (
        present("standing_claims")
        and db.execute("SELECT 1 FROM standing_claims WHERE job=?", (job,)).fetchone()
    )
    image = (
        present("standing_images")
        and db.execute("SELECT 1 FROM standing_images WHERE job=?", (job,)).fetchone()
    )
    if not claim and not image and row["expires_unix"] is None:
        return  # Existing separately approved non-standing flow.
    check(claim and image and enabled(p))
    check(os.getenv("YT_PRODUCTION_CHANNEL") == p.channel)
    check(os.getenv("YT_INTAKE_CHANNEL") == p.channel)
    check(plan["notify_subscribers"] is False and "legacy_handoff_digest" not in plan)
    check(os.getenv("YT_LEGACY_NOTIFY_JOB") is None)
    check(row["state"] == "scheduled_processing_unverified")
    pins = json.loads(secret(p.secrets / "standing.json"))
    now = int(time.time())
    bound = db.execute(
        """SELECT c.lease FROM standing_claims c
        JOIN standing_images i USING(job,claim,lease,evidence)
        JOIN jobs j ON j.id=c.job
        WHERE c.job=? AND i.pins=? AND i.ends=j.expires AND i.ends>? AND j.video=? AND j.state=?""",
        (job, digest(pins), now, row["video_id"], row["state"]),
    ).fetchone()
    check(bound and digest(plan) == job)
    policy = pins["policy"]
    check(pins["active"] == digest(policy) and policy["start"] <= now < policy["end"])
    if present("standing_stops"):
        check(
            not db.execute(
                "SELECT 1 FROM standing_stops WHERE lease IN (?,?)", (pins["active"], bound[0])
            ).fetchone()
        )
    if "generation" in pins:
        from youtube_mcp.policy_device import authorized

        authorized(p, pins, db)
    else:
        if present("policy_decisions"):
            check(not db.execute("SELECT 1 FROM policy_decisions").fetchone())
        key = bytes.fromhex(pins["profiles"][p.channel][0])
        verify(key, "production-policy", policy, bytes.fromhex(pins["signature"]))
