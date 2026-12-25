"""Separate, opt-in passkey operation for one exact owned native video."""

import os
import re
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

import httpx

from youtube_mcp import native_broker as broker
from youtube_mcp import native_passkey, standing
from youtube_mcp import qualify_private as q
from youtube_mcp.api import DATA, Json
from youtube_mcp.config import Profile, require
from youtube_mcp.jobs import canonical
from youtube_mcp.management import candidate_only
from youtube_mcp.qualification import _check_files, _ledger
from youtube_mcp.tools import adopt_schedule as native
from youtube_mcp.tools.adoption import disclosure
from youtube_mcp.tools.queue_review import check_etag
from youtube_mcp.utils.quota import quota

PURPOSE = "native-status-schedule-v1"


def future(slot: str) -> None:
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", slot))
    require(datetime.fromisoformat(slot).timestamp() > time.time() + 3600)


def plan(pin: Json, row: Json) -> Json:
    prior = row["status"]
    current = row["snippet"]
    require(prior["privacyStatus"] == "private" and pin["never_public"] is True)
    require(
        set(prior)
        <= set(q.FIELDS) | {"uploadStatus", "madeForKids", "containsSyntheticMedia", "publishAt"}
    )
    require(
        pin["production"] is True
        and not re.search(r"\b(test|fixture|sample|dummy|smoke)\b", current["title"], re.I)
    )
    source = pin["from"]
    target = pin["target"]
    future(target)
    if source is None:
        require(pin["unscheduled"] is True and "publishAt" not in prior)
    else:
        future(source)
        require(pin["unscheduled"] is False and source == prior["publishAt"] and source != target)
    proof = disclosure(pin, row)
    status = {k: prior[k] for k in q.FIELDS}
    status["publishAt"] = target
    if proof["mode"] == "set":
        status["containsSyntheticMedia"] = proof["value"]
    return {
        **{k: pin[k] for k in ("purpose", "channel", "video", "from", "target")},
        "etag": row["etag"],
        "current": current,
        "prior": prior,
        "disclosure": proof,
        "body": {"id": pin["video"], "status": status},
    }


def authorize(
    p: Profile, pin: Json, cfg: Json, r: broker.Request, decision: str, *, claimed: bool = False
) -> None:
    require(os.getenv("YT_NATIVE_STATUS_EXECUTE") == "one-existing-status")
    require(native.protected("status.json") == pin and broker.enrollment(p) == cfg)
    require(r.action == "submit" and decision == r.decision and r.owner and r.reservation)
    envelope = r.reservation or {}
    claim = envelope["claim"]
    checked = claim["checked"]
    require(
        type(checked) is int
        and claim
        == dict(
            id=decision,
            decision=decision,
            checked=checked,
            state="native_status_exclusive_clear_v1",
        )
    )
    standing.verify(
        bytes.fromhex(cfg["queue_key"]),
        "native-status-reservation",
        claim,
        bytes.fromhex(envelope["signature"]),
    )
    with closing(_ledger(p)) as db, db:
        issued = native_passkey.check(db, cfg, decision, r.owner or {}, claimed=claimed)
    require(
        max(pin["issued"], cfg["since"])
        <= issued
        <= checked
        <= time.time()
        < min(checked + 30, pin["issued"] + 900)
    )
    future(pin["target"])
    if pin["from"] is not None:
        future(pin["from"])


def dispatch(
    p: Profile, r: broker.Request, *, transport: httpx.MockTransport | None = None
) -> Json:
    require(transport is None or type(transport) is httpx.MockTransport)
    require(p.state == Path("/candidate/state") or transport is not None)
    require(broker.enabled(p) and os.getenv("YT_NATIVE_STATUS_CHANNEL") == p.channel == r.channel)
    require(not os.getenv("YT_NATIVE_FIXTURE") and not os.getenv("YT_NATIVE_EXECUTE"))
    candidate_only(p, r.channel)
    _check_files(p)
    cfg = broker.enrollment(p)
    require("passkey" in cfg and cfg["conditional_qualified"] is True)
    with (
        p.exclusive(),
        httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=10
        ) as http,
    ):
        if r.action == "receipt":
            require(r.decision and r.owner is None and r.reservation is None)
            with closing(_ledger(p)) as db, db:
                receipt = db.execute(
                    """SELECT slot,etag FROM native_schedule JOIN status_receipts USING(decision)
                    WHERE decision=? AND video=? AND media IS NULL AND state='verified'""",
                    (r.decision, r.video),
                ).fetchone()
                require(receipt and receipt[1])
                return dict(
                    channel=p.channel,
                    video=r.video,
                    target=receipt[0],
                    decision=r.decision,
                    state="verified",
                    etag=receipt[1],
                )
        require(r.action in ("preview", "submit"))
        pin = native.protected("status.json")
        require(
            set(pin)
            == set(
                "channel video purpose from target never_public production unscheduled issued conditional_qualified disclosure disclosure_etag client_sha256 queue_key".split()
            )
        )
        require(
            pin["purpose"] == PURPOSE and pin["channel"] == p.channel and pin["video"] == r.video
        )
        require(
            pin["conditional_qualified"] is True
            and all(pin[k] == cfg[k] for k in ("client_sha256", "queue_key"))
        )
        require(type(pin["issued"]) is int and pin["issued"] <= time.time() < pin["issued"] + 900)
        if r.action == "preview":
            require(r.owner is None and r.reservation is None and r.decision is None)
        else:
            authorize(p, pin, cfg, r, r.decision or "")
        with closing(_ledger(p)) as db, db:
            # Same unique video and slot fences as adoption. No fabricated media digest.
            db.execute(
                "CREATE TABLE IF NOT EXISTS native_schedule(video TEXT PRIMARY KEY,media TEXT UNIQUE,slot TEXT UNIQUE,decision TEXT UNIQUE,state TEXT)"
            )
            require(
                not db.execute(
                    "SELECT 1 FROM native_schedule WHERE video=? OR slot=?",
                    (r.video, pin["target"]),
                ).fetchone()
            )
        q._authorize(p, pin, http)
        checked = int(time.time())
        before = native.owned(p, http, r.video)
        exact = plan(pin, before)
        decision = standing.digest(exact)
        if r.action == "preview":
            expires = min(checked + 30, pin["issued"] + 900)
            return {
                **exact,
                "decision": decision,
                "expires": expires,
                **native_passkey.issue(p, cfg, decision, expires, purpose=PURPOSE),
            }
        authorize(p, pin, cfg, r, decision)
        require(canonical(native.owned(p, http, r.video)) == canonical(before))
        quota(p, "videos.update")
        with closing(_ledger(p)) as db, db:
            native_passkey.check(db, cfg, decision, r.owner or {}, consume=True)
            db.execute(
                "CREATE TABLE IF NOT EXISTS status_receipts(decision TEXT PRIMARY KEY,evidence TEXT UNIQUE,etag TEXT)"
            )
            db.execute(
                "INSERT INTO status_receipts VALUES(?,?,NULL)",
                (decision, standing.digest(r.model_dump())),
            )
            db.execute(
                "INSERT INTO native_schedule VALUES(?,NULL,?,?,'held')",
                (r.video, pin["target"], decision),
            )
        authorize(p, pin, cfg, r, decision, claimed=True)
        response = http.put(
            DATA + "videos",
            params={"part": "status"},
            headers={"If-Match": q._match(before)},
            json=exact["body"],
        )
        require(response.status_code == 200)
        echo = response.json()
        check_etag(echo["etag"])
        require(q._match(echo) != q._match(before))
        after = native.owned(p, http, r.video)
        require(
            after["etag"] == echo["etag"]
            and canonical(after["snippet"]) == canonical(before["snippet"])
        )
        expected = {**before["status"], "publishAt": pin["target"]}
        expected.pop("containsSyntheticMedia", None)
        for result in (echo, after):
            require(result["id"] == r.video)
            observed = result["status"].copy()
            if "containsSyntheticMedia" in observed or (
                result is echo and exact["disclosure"]["mode"] == "set"
            ):
                require(
                    observed.pop("containsSyntheticMedia", None) is exact["disclosure"]["value"]
                )
            require(canonical(observed) == canonical(expected))
        with closing(_ledger(p)) as db, db:
            require(
                db.execute(
                    "UPDATE status_receipts SET etag=? WHERE decision=? AND etag IS NULL",
                    (echo["etag"], decision),
                ).rowcount
                == 1
            )
            require(
                db.execute(
                    "UPDATE native_schedule SET state='verified' WHERE decision=? AND state='held'",
                    (decision,),
                ).rowcount
                == 1
            )
        return dict(
            channel=p.channel,
            video=r.video,
            target=pin["target"],
            decision=decision,
            state="verified",
            etag=echo["etag"],
        )
