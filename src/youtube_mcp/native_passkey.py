"""Owner-pinned, top-level WebAuthn for a single native schedule decision."""

import base64
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Any

from youtube_mcp import standing
from youtube_mcp.api import Json
from youtube_mcp.config import Profile, Refused, require
from youtube_mcp.qualification import _ledger


def enc(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def decode(value: str) -> bytes:
    require(isinstance(value, str) and 1 <= len(value) <= 4096)
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    require(enc(raw) == value)
    return raw


def validate(config: Json) -> None:
    import cbor2

    key = config["passkey"]
    require(
        "owner_key" not in config
        and set(key) == {"rpId", "id", "publicKey", "userHandle", "counter"}
    )
    require(re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}", key["rpId"]))
    require(len(decode(key["id"])) <= 1023 and len(decode(key["userHandle"])) <= 64)
    cose = cbor2.loads(decode(key["publicKey"]))
    require(set(cose) == {1, 3, -1, -2, -3} and (cose[1], cose[3], cose[-1]) == (2, -7, 1))
    require(all(isinstance(cose[i], bytes) and len(cose[i]) == 32 for i in (-2, -3)))
    require(type(key["counter"]) is int and 0 <= key["counter"] < 2**32)


def issue(
    p: Profile,
    config: Json,
    decision: str,
    expires: int,
    *,
    purpose: str = "approve-native-public-webauthn-v1",
) -> Json:
    if "passkey" not in config:
        return {}
    key = config["passkey"]
    issued = int(time.time())
    require(issued < expires <= issued + 30)
    challenge = standing.digest(
        dict(
            purpose=purpose,
            decision=decision,
            channel=p.channel,
            enrollment=standing.digest(config),
            issued=issued,
            expires=expires,
            nonce=secrets.token_hex(32),
        )
    )
    with closing(_ledger(p)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS native_prompt(singleton INTEGER PRIMARY KEY,decision TEXT,enrollment TEXT,challenge TEXT,issued INTEGER,expires INTEGER,evidence TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS native_counts(credential TEXT PRIMARY KEY,counter INTEGER)"
        )
        db.execute(
            "INSERT OR REPLACE INTO native_prompt VALUES(1,?,?,?,?,?,NULL)",
            (decision, standing.digest(config), challenge, issued, expires),
        )
    return {
        "publicKey": dict(
            challenge=enc(bytes.fromhex(challenge)),
            rpId=key["rpId"],
            userVerification="required",
            timeout=(expires - issued) * 1000,
            allowCredentials=[dict(type="public-key", id=key["id"])],
        )
    }


def unique(items: list[tuple[str, Any]]) -> Json:
    result = dict(items)
    require(len(result) == len(items))
    return result


def check(
    db: sqlite3.Connection,
    config: Json,
    decision: str,
    owner: Json,
    *,
    consume: bool = False,
    claimed: bool = False,
) -> int:
    try:
        from webauthn import verify_authentication_response

        key = config["passkey"]
        row = db.execute(
            "SELECT challenge,issued,expires,evidence FROM native_prompt WHERE singleton=1 AND decision=? AND enrollment=?",
            (decision, standing.digest(config)),
        ).fetchone()
        require(row and row[1] <= time.time() < row[2])
        challenge, issued, _, evidence = row
        if claimed:
            require(evidence == standing.digest(owner))
            return int(issued)
        require(evidence is None and set(owner) == {"id", "rawId", "response", "type"})
        require(owner["id"] == owner["rawId"] == key["id"] and owner["type"] == "public-key")
        response = owner["response"]
        client = json.loads(decode(response["clientDataJSON"]).decode(), object_pairs_hook=unique)
        require(client.get("crossOrigin", False) is False and "topOrigin" not in client)
        require(response.get("userHandle") in (None, key["userHandle"]))
        count = db.execute(
            "SELECT counter FROM native_counts WHERE credential=?", (key["id"],)
        ).fetchone()
        result = verify_authentication_response(
            credential=owner,
            expected_challenge=bytes.fromhex(challenge),
            expected_rp_id=key["rpId"],
            expected_origin="https://" + key["rpId"],
            credential_public_key=decode(key["publicKey"]),
            credential_current_sign_count=max(key["counter"], count[0] if count else 0),
            require_user_verification=True,
        )
        require(result.user_verified and result.credential_id == decode(key["id"]))
        if consume:
            db.execute(
                "INSERT OR REPLACE INTO native_counts VALUES(?,?)",
                (key["id"], result.new_sign_count),
            )
            require(
                db.execute(
                    "UPDATE native_prompt SET evidence=? WHERE singleton=1 AND evidence IS NULL",
                    (standing.digest(owner),),
                ).rowcount
                == 1
            )
        return int(issued)
    except Exception:
        raise Refused("Owner assertion unavailable or invalid") from None
