"""Isolated HTTP profile. No stage tools or CLI approval fallback."""

import os
import re
import time
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import Field

from youtube_mcp import native_passkey, standing
from youtube_mcp.api import Json
from youtube_mcp.config import Profile, Refused, require, secret
from youtube_mcp.qualification import _check_files, _ledger
from youtube_mcp.tools.publishing import Input


class Broker(Profile):
    def bearer(self) -> bytes:
        token = secret(Path("/broker/mcp.token"))
        require(re.fullmatch("[a-f0-9]{64}", token))
        return b"Bearer " + token.encode()


class Request(Input):
    action: Literal["preview", "submit", "receipt", "fixture_preview", "fixture_probe"]
    channel: str
    video: str = Field(pattern=r"^[a-zA-Z0-9_-]{11}$")
    decision: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    owner: Json | None = None
    reservation: Json | None = None


def enabled(p: Profile) -> bool:
    return isinstance(p, Broker) and p.channel == os.getenv(
        "YT_NATIVE_BROKER_CHANNEL"
    ) == os.getenv("YT_NATIVE_MANAGEMENT_CHANNEL")


def load() -> Broker:
    require(os.geteuid() == os.getegid() == 10001)
    root = Path("/candidate")
    p = Broker(
        os.environ["YT_CHANNEL_ID"], root / "state", root / "media", root / "secrets", "schedule"
    )
    require(enabled(p))
    _check_files(p)
    secret(p.state / "management-grant.json")
    return p


def enrollment(p: Profile) -> Json:
    from youtube_mcp.tools.adopt_schedule import protected

    require(enabled(p))
    config = protected("enrollment.json")
    require(config["channel"] == p.channel and config["enabled"] is True)
    require(type(config["since"]) is int and config["since"] <= time.time())
    require(all(re.fullmatch("[0-9a-f]{64}", config[k]) for k in ("queue_key", "client_sha256")))
    if "passkey" in config:
        native_passkey.validate(config)
    else:
        require(re.fullmatch("[0-9a-f]{64}", config["owner_key"]))
        require(config["owner_key"] != config["queue_key"])
    return config


def authorize(p: Profile, r: Request, pin: Json, decision: str, *, claimed: bool = False) -> Json:
    from youtube_mcp.tools.adopt_schedule import reservation

    config = enrollment(p)
    require(
        r.action == "submit"
        and r.channel == p.channel
        and r.video == pin["video"]
        and r.decision == decision
    )
    require(config["conditional_qualified"] is True and pin["conditional_qualified"] is True)
    require(
        config["queue_key"] == pin["queue_key"] and config["client_sha256"] == pin["client_sha256"]
    )
    if r.owner is None or r.reservation is None:
        raise Refused("Both proofs required")
    if "passkey" in config:
        with closing(_ledger(p)) as db, db:
            issued = native_passkey.check(db, config, decision, r.owner, claimed=claimed)
        claim = reservation(pin, decision, r.reservation)
        require(
            claim["id"] == decision
            and max(config["since"], pin["issued"]) <= issued <= claim["checked"]
        )
        return claim
    owner = r.owner["claim"]
    require(set(owner) == {"purpose", "channel", "decision", "issued", "nonce"})
    require(
        owner["purpose"] == "approve-native-public-v1"
        and owner["channel"] == p.channel
        and owner["decision"] == decision
    )
    require(re.fullmatch("[0-9a-f]{64}", owner["nonce"]))
    require(
        type(owner["issued"]) is int
        and max(config["since"], pin["issued"])
        <= owner["issued"]
        <= time.time()
        < owner["issued"] + 120
    )
    standing.verify(
        bytes.fromhex(config["owner_key"]),
        "native-owner",
        owner,
        bytes.fromhex(r.owner["signature"]),
    )
    claim = reservation(pin, decision, r.reservation)
    require(claim["id"] == decision and owner["issued"] <= claim["checked"])
    return claim


def dispatch(p: Profile, r: Request) -> Json:
    from youtube_mcp.tools.adopt_schedule import schedule

    require(enabled(p) and r.channel == p.channel)
    if r.action in ("fixture_preview", "fixture_probe"):
        from youtube_mcp.fixture_probe import probe

        return probe(p, r)
    require(not os.getenv("YT_NATIVE_FIXTURE"))
    if r.action == "receipt":
        require(r.decision and r.owner is None and r.reservation is None)
        enrollment(p)
        _check_files(p)
        with p.exclusive(), closing(_ledger(p)) as db, db:
            row = db.execute(
                """SELECT video,media,slot,state,etag FROM native_schedule
                JOIN native_receipts USING(decision) WHERE decision=? AND video=?""",
                (r.decision, r.video),
            ).fetchone()
            require(row and row[3] == "verified" and row[4])
            return dict(
                channel=p.channel,
                video=row[0],
                media=row[1],
                target=row[2],
                decision=r.decision,
                state=row[3],
                etag=row[4],
            )
    result = schedule(p, apply=r.action == "submit", broker=r)
    if not isinstance(result, dict):
        raise Refused("Unverified receipt")
    return dict(result)
