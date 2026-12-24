"""Offline prototype only. No runtime import, approval transition or Google access."""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass

from webauthn import verify_authentication_response
from webauthn.helpers import parse_authentication_credential_json

from youtube_mcp.config import Profile, Refused, require
from youtube_mcp.jobs import canonical, fresh_deadline
from youtube_mcp.utils.quota import database


@dataclass(frozen=True, repr=False)
class Enrollment:
    # Local trusted inputs only. Never deserialize enrollment from the dashboard.
    owner: bytes
    credential: bytes
    key: bytes
    rp: str
    channel: str
    generation: int
    initial_counter: int = 0


def transaction(db: sqlite3.Connection, p: Profile, pin: Enrollment, job: str) -> dict[str, str]:
    require(p.fresh_enabled and pin.channel == p.channel and pin.generation > 0)
    require(pin.owner and pin.key and pin.credential and pin.initial_counter >= 0)
    require(re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", pin.rp))
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
    require(row and row["state"] == "preview" and row["expires"] > time.time())
    require(hashlib.sha256(row["plan"].encode()).hexdigest() == job)
    plan = json.loads(row["plan"])
    require(plan["action"] == "fresh" and plan["channel"] == p.channel)
    require(plan["intent"] == "NEW_PRODUCTION_PUBLIC_RELEASE" and plan["privacy"] == "private")
    require(plan["notify_subscribers"] is False)
    fresh_deadline(plan["publish_at"])
    return dict(
        domain="owner-release-v1",
        job=job,
        channel=p.channel,
        owner=pin.owner.hex(),
        credential=pin.credential.hex(),
        key=hashlib.sha256(pin.key).hexdigest(),
        generation=str(pin.generation),
        rp=pin.rp,
        origin="https://" + pin.rp,
        media=plan["video_sha256"],
        target=plan["publish_at"],
    )


def challenge(tx: dict[str, str], nonce: str, expires: int) -> bytes:
    return hashlib.sha256(canonical(dict(tx=tx, nonce=nonce, expires=expires)).encode()).digest()


def issue(p: Profile, pin: Enrollment, job: str) -> bytes:
    with database(p) as db:
        tx = transaction(db, p, pin, job)
        db.execute(
            "CREATE TABLE IF NOT EXISTS review(job TEXT PRIMARY KEY,nonce TEXT,expires INTEGER)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS counters(credential BLOB PRIMARY KEY,n INTEGER)")
        nonce = secrets.token_hex(32)
        expires = int(time.time()) + 90
        db.execute("INSERT OR REPLACE INTO review VALUES(?,?,?)", (job, nonce, expires))
        return challenge(tx, nonce, expires)


def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def consume(p: Profile, pin: Enrollment, job: str, assertion: bytes) -> None:
    # The caller has no way to supply an RP, trust key, clock, digest override or verifier.
    try:
        require(0 < len(assertion) <= 16384)
        credential = parse_authentication_credential_json(
            json.loads(assertion, object_pairs_hook=unique)
        )
        require(
            credential.raw_id == pin.credential and credential.response.user_handle == pin.owner
        )
        client = json.loads(credential.response.client_data_json, object_pairs_hook=unique)
        require(client.get("crossOrigin") is False and "topOrigin" not in client)
        with database(p) as db:  # BEGIN IMMEDIATE serializes competing workers
            tx = transaction(db, p, pin, job)
            row = db.execute("SELECT * FROM review WHERE job=?", (job,)).fetchone()
            require(row and time.time() < row["expires"] <= time.time() + 90)
            counter = db.execute(
                "SELECT n FROM counters WHERE credential=?", (pin.credential,)
            ).fetchone()
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge(tx, row["nonce"], row["expires"]),
                expected_origin=tx["origin"],
                expected_rp_id=pin.rp,
                credential_public_key=pin.key,
                require_user_verification=True,
                credential_current_sign_count=max(
                    pin.initial_counter, counter["n"] if counter else 0
                ),
            )
            require(verified.user_verified and verified.credential_id == pin.credential)
            db.execute(
                "INSERT OR REPLACE INTO counters VALUES(?,?)",
                (pin.credential, verified.new_sign_count),
            )
            for key in ("upload:" + tx["media"], "fresh-slot:" + tx["target"]):
                db.execute("INSERT INTO attempts VALUES(?)", (key,))
            fresh_deadline(tx["target"])
            now = time.time()
            require(
                db.execute("DELETE FROM review WHERE job=? AND expires>?", (job, now)).rowcount == 1
            )
            require(
                db.execute(
                    "UPDATE jobs SET state='check_studio',expires=NULL WHERE id=? AND state='preview' AND expires>?",
                    (job, now),
                ).rowcount
                == 1
            )
    except Exception:
        # Never surface verifier errors or assertion material.
        raise Refused("Owner proof rejected") from None
