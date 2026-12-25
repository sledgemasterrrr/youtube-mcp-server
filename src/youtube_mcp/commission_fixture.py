"""Local disposable fixture only. Never imported by the broker or MCP server."""

import logging
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import httpx

from youtube_mcp import native_passkey, standing
from youtube_mcp import qualify_private as q
from youtube_mcp.api import DATA, Json
from youtube_mcp.config import Profile, require
from youtube_mcp.jobs import canonical
from youtube_mcp.qualification import _check_files, _ledger
from youtube_mcp.tools.adopt_schedule import protected
from youtube_mcp.utils.quota import quota

ROLE = "operator-fixture-conflict-v1"
PURPOSE = "disposable-private-if-match-v1"


def _unused(db: sqlite3.Connection) -> None:
    # A prior rehearsal, claim or unrecognized schema requires manual reconciliation.
    require(
        all(
            name in {"binding", "usage", "sqlite_autoindex_usage_1"}
            for (name,) in db.execute("SELECT name FROM sqlite_master")
        )
    )


def _pins(p: Profile) -> tuple[Json, Json, Json]:
    require(
        not any(
            os.getenv(name)
            for name in (
                "YT_NATIVE_EXECUTE",
                "YT_NATIVE_FIXTURE",
                "YT_NATIVE_BROKER_CHANNEL",
                "YT_PRIVATE_QUALIFICATION",
            )
        )
    )
    require(os.getenv("YT_NATIVE_MANAGEMENT_CHANNEL") == p.channel)
    config = protected("enrollment.json")
    native_passkey.validate(config)
    require(config["enabled"] is False and config["conditional_qualified"] is False)
    pin = protected("fixture.json")
    require(re.fullmatch(r"Private silent test pattern [A-Z]", pin["title"]))
    require(pin["disclosure"] is False)
    q._check(p, {k: v for k, v in pin.items() if k != "title"}, purpose=PURPOSE)
    require(
        config["channel"] == p.channel
        and type(config["since"]) is int
        and config["since"] <= pin["issued"]
    )
    require(config["client_sha256"] == pin["client_sha256"])
    operator = protected("commissioner.json")
    facts = {"never_public", "unqueued", "silent", "disposable"}
    require(set(operator) == {"channel", "video", "title", "client_sha256", "operator_key"} | facts)
    require(all(operator[k] is True for k in facts))
    require(all(operator[k] == pin[k] for k in ("channel", "video", "title", "client_sha256")))
    require(os.getenv("YT_COMMISSION_FIXTURE") == pin["video"])
    key = operator["operator_key"]
    require(
        re.fullmatch("[0-9a-f]{64}", key)
        and re.fullmatch("[0-9a-f]{64}", config["queue_key"])
        and key != config["queue_key"]
    )
    return config, pin, operator


def _permit(operator: Json, decision: str) -> None:
    permit = protected("commission-once.json")
    require(type(decision) is str and re.fullmatch("[0-9a-f]{64}", decision))
    require(set(permit) == {"decision", "signature"} and permit["decision"] == decision)
    standing.verify(
        bytes.fromhex(operator["operator_key"]),
        ROLE,
        {"decision": decision},
        bytes.fromhex(permit["signature"]),
    )


def _run(p: Profile, *, apply: bool, transport: httpx.MockTransport | None = None) -> Json:
    if transport is None:
        require(os.geteuid() == os.getegid() == 10001)
        require(
            (p.state, p.secrets, p.media)
            == (Path("/candidate/state"), Path("/candidate/secrets"), Path("/candidate/media"))
        )
    else:
        require(type(transport) is httpx.MockTransport)
    require(type(p) is Profile and type(apply) is bool)
    _check_files(p)
    with (
        p.exclusive(),
        httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=10
        ) as http,
    ):
        pins = _pins(p)
        config, pin, operator = pins
        with closing(_ledger(p)) as db, db:
            _unused(db)
        if apply:
            _permit(operator, protected("commission-once.json")["decision"])
        q._authorize(p, pin, http)
        row = q._owned_title(p, pin, http, pin["title"])
        status = row["status"]
        require(status["embeddable"] is True)
        quota(p, "videos.list")
        duration = http.get(DATA + "videos", params={"part": "contentDetails", "id": pin["video"]})
        require(duration.status_code == 200)
        data = duration.json()
        require(not data.get("nextPageToken") and len(data["items"]) == 1)
        item = data["items"][0]
        require(item["id"] == pin["video"] and item["contentDetails"]["duration"] == "PT3S")
        etag = q._match(row)
        stale = '"' + ("A" if etag[1] != "A" else "B") + etag[2:]
        require(stale != etag)
        body = dict(
            id=pin["video"],
            status={
                **{k: status[k] for k in q.FIELDS},
                "embeddable": False,
                "containsSyntheticMedia": pin["disclosure"],
            },
        )
        review = dict(
            purpose=ROLE,
            fixture=pin,
            enrollment=standing.digest(config),
            operator=standing.digest(operator),
            duration="PT3S",
            snapshot=standing.digest(row),
            before=status,
            request=body,
            ifMatch=stale,
            expires=pin["issued"] + 300,
        )
        decision = standing.digest(review)
        require(_pins(p) == pins)
        if not apply:
            return dict(review=review, decision=decision)
        _permit(operator, decision)
        require(canonical(q._owned_title(p, pin, http, pin["title"])) == canonical(row))
        quota(p, "videos.update")
        with closing(_ledger(p)) as db, db:
            _unused(db)
            require(_pins(p) == pins)
            _permit(operator, decision)
            db.execute(
                "CREATE TABLE stale_probe(singleton INTEGER PRIMARY KEY CHECK(singleton=1), decision TEXT UNIQUE, video TEXT, state TEXT)"
            )
            db.execute("INSERT INTO stale_probe VALUES(1,?,?,'held')", (decision, pin["video"]))
        require(_pins(p) == pins)
        _permit(operator, decision)
        response = http.put(
            DATA + "videos", params={"part": "status"}, headers={"If-Match": stale}, json=body
        )
        after = q._owned_title(p, pin, http, pin["title"])
        require(response.status_code == 412 and canonical(after) == canonical(row))
        with closing(_ledger(p)) as db, db:
            require(
                db.execute(
                    "UPDATE stale_probe SET state='rejected_unchanged' WHERE decision=? AND state='held'",
                    (decision,),
                ).rowcount
                == 1
            )
        return dict(state="rejected_unchanged", decision=decision, http_status=412)


def main() -> None:
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        require(sys.argv[1:] in (["--review"], ["--probe"]))
        root = Path("/candidate")
        p = Profile(
            os.environ["YT_CHANNEL_ID"],
            root / "state",
            root / "media",
            root / "secrets",
            "schedule",
        )
        print(canonical(_run(p, apply=sys.argv[1] == "--probe")))
    except (Exception, KeyboardInterrupt):
        sys.exit("Fixture refused or uncertain. Inspect the existing ledger before any action.")


if __name__ == "__main__":
    main()
