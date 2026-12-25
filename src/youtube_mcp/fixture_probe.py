"""Single-use private fixture conflict check. Never sets a release time."""

import os
import re
import time
from contextlib import closing

import httpx

from youtube_mcp import native_broker, native_passkey, standing
from youtube_mcp import qualify_private as q
from youtube_mcp.api import DATA, Json
from youtube_mcp.config import Profile, Refused, require
from youtube_mcp.jobs import canonical
from youtube_mcp.qualification import TITLE, _check_files, _ledger
from youtube_mcp.tools.adopt_schedule import protected
from youtube_mcp.utils.quota import quota


def probe(
    p: Profile, r: native_broker.Request, *, transport: httpx.MockTransport | None = None
) -> Json:
    require(native_broker.enabled(p) and r.channel == p.channel and r.reservation is None)
    require(transport is None or type(transport) is httpx.MockTransport)
    require(os.getenv("YT_NATIVE_FIXTURE") == r.video and not os.getenv("YT_NATIVE_EXECUTE"))
    config = protected("enrollment.json")
    require(config["enabled"] is False and config["conditional_qualified"] is False)
    require(config["channel"] == p.channel and type(config["since"]) is int)
    native_passkey.validate(config)
    pin = protected("fixture.json")
    title = pin.get("title", TITLE)
    require(
        title == TITLE
        or re.fullmatch(r"Private silent test pattern [A-Z]", title)
        or re.fullmatch(
            r"PRIVATE TEST - (?:[A-Za-z0-9]{1,16} ){0,3}[Pp]ublisher verification", title
        )
    )
    proof = {k: v for k, v in pin.items() if k != "title"}
    require(pin["purpose"] == "disposable-private-if-match-v1" and pin["video"] == r.video)
    require(config["client_sha256"] == pin["client_sha256"] and config["since"] <= pin["issued"])
    q._check(p, proof, purpose="disposable-private-if-match-v1")
    _check_files(p)
    with (
        p.exclusive(),
        httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=10
        ) as http,
    ):
        with closing(_ledger(p)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS stale_probe(singleton INTEGER PRIMARY KEY CHECK(singleton=1), decision TEXT UNIQUE, video TEXT, state TEXT)"
            )
            require(not db.execute("SELECT 1 FROM stale_probe").fetchone())
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='native_schedule'").fetchone():
                require(
                    not db.execute(
                        "SELECT 1 FROM native_schedule WHERE video=?", (r.video,)
                    ).fetchone()
                )
            if r.action == "fixture_probe":
                if r.owner is None or r.decision is None:
                    raise Refused("Device proof required")
                native_passkey.check(db, config, r.decision, r.owner)
            else:
                require(r.action == "fixture_preview" and r.owner is None and r.decision is None)
        q._authorize(p, pin, http)
        row = q._owned_title(p, proof, http, title)
        status = row["status"]
        require(status["embeddable"] is True)
        body = {
            "id": r.video,
            "status": {
                **{k: status[k] for k in q.FIELDS},
                "embeddable": False,
                "containsSyntheticMedia": pin["disclosure"],
            },
        }
        etag = q._match(row)
        mismatch = '"' + ("A" if etag[1] != "A" else "B") + etag[2:]
        require(mismatch != etag)
        plan = dict(
            purpose=pin["purpose"],
            fixture=pin,
            title=title,
            before=status,
            request=body,
            ifMatch=mismatch,
            snapshot=standing.digest(row),
        )
        decision = standing.digest(plan)
        q._check(p, proof, purpose="disposable-private-if-match-v1")
        if r.action == "fixture_preview":
            expires = min(int(time.time()) + 30, pin["issued"] + 300)
            return dict(
                plan=plan,
                decision=decision,
                expires=expires,
                **native_passkey.issue(p, config, decision, expires),
            )
        require(r.decision == decision)
        if r.owner is None:
            raise Refused("Device proof required")
        quota(p, "videos.update")
        with closing(_ledger(p)) as db, db:
            native_passkey.check(db, config, decision, r.owner, consume=True)
            db.execute("INSERT INTO stale_probe VALUES(1,?,?,'held')", (decision, r.video))
        require(protected("fixture.json") == pin and protected("enrollment.json") == config)
        q._check(p, proof, purpose="disposable-private-if-match-v1")
        with closing(_ledger(p)) as db, db:
            native_passkey.check(db, config, decision, r.owner, claimed=True)
        response = http.put(
            DATA + "videos", params={"part": "status"}, headers={"If-Match": mismatch}, json=body
        )
        after = q._owned_title(p, proof, http, title)
        require(response.status_code == 412 and canonical(row) == canonical(after))
        with closing(_ledger(p)) as db, db:
            require(
                db.execute(
                    "UPDATE stale_probe SET state='rejected_unchanged' WHERE decision=? AND state='held'",
                    (decision,),
                ).rowcount
                == 1
            )
        return dict(
            state="rejected_unchanged",
            decision=decision,
            channel=p.channel,
            video=r.video,
            http_status=412,
        )
