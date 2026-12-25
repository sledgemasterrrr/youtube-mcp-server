"""Commission only the protected stage policy. No request can supply trust or content."""

import hashlib
import json
import os
import re
import sqlite3
import time
from typing import Literal

from pydantic import Field

from youtube_mcp import native_passkey, standing
from youtube_mcp.api import Json
from youtube_mcp.config import Profile, Refused, require, secret
from youtube_mcp.tools.publishing import Input
from youtube_mcp.utils.quota import database

PURPOSE = "commission-new-production-webauthn-v1"


class Request(Input):
    channel: str
    action: Literal["preview", "activate", "status"]
    decision: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    owner: Json | None = None


def enabled(p: Profile) -> bool:
    return standing.enabled(p) and all(
        os.getenv(k) == p.channel
        for k in ("YT_POLICY_CHANNEL", "YT_PRODUCTION_CHANNEL", "YT_INTAKE_CHANNEL")
    )


def review(p: Profile, pins: Json) -> tuple[Json, Json]:
    require(enabled(p))
    require(set(pins) == {"profiles", "active", "since", "policy", "generation"})
    generation = pins["generation"]
    require(type(generation) is int and 0 < generation < 2**53)
    owner = json.loads(secret(p.secrets / "standing-owner.json"))
    require(set(owner) == {"channel", "since", "passkey"} and owner["channel"] == p.channel)
    require(type(owner["since"]) is int and 0 <= owner["since"] <= time.time())
    native_passkey.validate(owner)
    profiles = pins["profiles"]
    require(
        type(profiles) is dict
        and len(profiles) == 3
        and all(re.fullmatch(r"UC[a-zA-Z0-9_-]{22}", ch) for ch in profiles)
        and all(type(group) is list and len(group) == 3 for group in profiles.values())
    )
    keys = {ch: [bytes.fromhex(k) for k in group] for ch, group in profiles.items()}
    require(all(len(k) == 32 for group in keys.values() for k in group))
    require(0 <= pins["since"] <= time.time())
    standing.policy_bounds(p, pins, keys)
    policy = pins["policy"]
    fingerprints = {
        k: hashlib.sha256(bytes.fromhex(v)).hexdigest()
        for k, v in dict(
            producer=policy["signer"],
            claim=policy["claim_key"],
            census=policy["census_key"],
            stop=profiles[p.channel][0],
        ).items()
    }
    data = dict(
        channel=p.channel,
        purpose=PURPOSE,
        policy=policy,
        policyId=pins["active"],
        generation=generation,
        fingerprints=fingerprints,
        enrollment=standing.digest(owner),
        pins=standing.digest(pins),
    )
    return owner, dict(**data, decision=standing.digest(data))


def stopped(db: sqlite3.Connection, pid: str) -> bool:
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE name='standing_stops'").fetchone()
        and db.execute("SELECT 1 FROM standing_stops WHERE lease=?", (pid,)).fetchone()
    )


def current(db: sqlite3.Connection, data: Json) -> bool:
    row = db.execute(
        "SELECT generation,decision FROM policy_decisions ORDER BY generation DESC LIMIT 1"
    ).fetchone()
    return bool(
        row
        and tuple(row) == (data["generation"], data["decision"])
        and not stopped(db, data["policyId"])
    )


def authorized(p: Profile, pins: Json, db: sqlite3.Connection) -> None:
    _, data = review(p, pins)
    require(current(db, data))


def dispatch(p: Profile, r: Request) -> Json:
    require(r.channel == p.channel and enabled(p))
    pins = json.loads(secret(p.secrets / "standing.json"))
    owner, data = review(p, pins)
    policy = data["policy"]
    now = int(time.time())
    pid = data["policyId"]
    with database(p) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS policy_decisions(
            generation INTEGER PRIMARY KEY,decision TEXT UNIQUE,policy TEXT UNIQUE,
            approved INTEGER,evidence TEXT,ends INTEGER)""")
        if r.action != "activate":
            require(r.owner is None and r.decision is None)
        if r.action == "status":
            return dict(
                channel=p.channel,
                policyId=pid,
                generation=data["generation"],
                decision=data["decision"],
                commissioned=current(db, data),
                stopped=stopped(db, pid),
                active=current(db, data) and policy["start"] <= now < policy["end"],
            )
        require(now < policy["start"] and not stopped(db, pid))
        last = db.execute(
            "SELECT generation,ends,policy FROM policy_decisions ORDER BY generation DESC LIMIT 1"
        ).fetchone()
        if last:
            require(
                data["generation"] > last[0]
                and (policy["start"] >= last[1] or stopped(db, last[2]))
            )
        if r.action == "activate":
            if r.owner is None or r.decision is None or r.decision != data["decision"]:
                raise Refused("Exact owner proof required")
            native_passkey.check(db, owner, r.decision, r.owner, consume=True)
            require(review(p, json.loads(secret(p.secrets / "standing.json"))) == (owner, data))
            require(time.time() < policy["start"])
            db.execute(
                "INSERT INTO policy_decisions VALUES(?,?,?,?,?,?)",
                (data["generation"], r.decision, pid, now, standing.digest(r.owner), policy["end"]),
            )
            return dict(
                channel=p.channel,
                policyId=pid,
                generation=data["generation"],
                decision=r.decision,
                commissioned=True,
            )
    expires = min(now + 30, policy["start"])
    return dict(
        **data,
        expires=expires,
        **native_passkey.issue(p, owner, data["decision"], expires, purpose=PURPOSE),
    )
