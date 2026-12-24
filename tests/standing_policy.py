"""Offline standing-policy contract. Never grants publisher approval or sends requests."""

import hashlib
import re
from datetime import datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from youtube_mcp import jobs
from youtube_mcp.tools.publishing import Upload


def check(ok):
    if not ok:
        raise ValueError("standing policy refused")


def canonical(obj):
    return jobs.canonical(obj).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def verify(key, role, data, signature):
    Ed25519PublicKey.from_public_bytes(key).verify(
        signature, b"publisher/standing/v1/" + role.encode() + b"\0" + canonical(data)
    )


def init(db):
    check(db.execute("PRAGMA database_list").fetchall() == [(0, "main", "")])
    db.executescript("""
    CREATE TABLE IF NOT EXISTS policy_events(
        channel TEXT, lease TEXT, event TEXT, at_s INTEGER, proof TEXT,
        PRIMARY KEY(channel,lease,event));
    CREATE TABLE IF NOT EXISTS policy_holds(
        channel TEXT, lease TEXT, claim TEXT PRIMARY KEY, job TEXT UNIQUE,
        media TEXT UNIQUE, slot TEXT, at_s INTEGER, receipt TEXT,
        UNIQUE(channel,slot));
    """)


def pause(db, owner, channel, lease, signature, now):
    # Terminal per lease. A replacement needs new owner consent.
    body = dict(channel=channel, lease=lease, event="stop")
    verify(owner, "stop", body, signature)
    with db:
        db.execute(
            "INSERT OR IGNORE INTO policy_events VALUES(?,?,?,?,?)",
            (channel, lease, "stop", now, signature.hex()),
        )


def reserve_fixture(
    db,
    pins,
    channel,
    plan,
    lease,
    claim,
    census,
    signatures,
    *,
    now,
    created,
    local_state,
    media_sha,
    enabled=False,
):
    """Synthetic DB only. Pins, clock, job state and measured media are trusted local inputs."""
    check(enabled is True and local_state == "preview")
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
        verify(key, role, data, signatures[role])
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
        and not re.search(r"\b(test|dummy|fixture|smoke|sample)\b", meta["title"], re.I)
    )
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
    check(db.execute("PRAGMA database_list").fetchall() == [(0, "main", "")])
    with db:
        db.execute("BEGIN IMMEDIATE")
        check(
            not db.execute(
                "SELECT 1 FROM policy_events WHERE channel=? AND lease=? AND event='stop'",
                (channel, lid),
            ).fetchone()
        )
        check(
            db.execute(
                "SELECT count(*) FROM policy_holds WHERE channel=? AND lease=?", (channel, lid)
            ).fetchone()[0]
            < limit
        )
        db.execute(
            "INSERT OR IGNORE INTO policy_events VALUES(?,?,?,?,?)",
            (channel, lid, "consent", now, signatures["lease"].hex()),
        )
        db.execute(
            "INSERT INTO policy_holds VALUES(?,?,?,?,?,?,?,?)",
            (channel, lid, claim["id"], job, media_sha, slot, now, digest([claim, census])),
        )
    return "simulation_held"
