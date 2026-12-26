"""Single finite migration. No local approval rows or standing-policy changes."""

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from typing import Literal

from youtube_mcp import jobs, native_passkey, standing
from youtube_mcp.api import Json
from youtube_mcp.config import Profile, require, secret
from youtube_mcp.tools.publishing import Input, Upload
from youtube_mcp.utils.quota import database

PURPOSE = "legacy-six-public-v1"


class Request(Input):
    channel: str
    action: Literal["preview", "activate", "status"]
    owner: Json | None = None
    decision: str | None = None


def enabled(p: Profile) -> bool:
    return (
        p.mode == "stage" and p.fresh_enabled and os.getenv("YT_LEGACY_BATCH_CHANNEL") == p.channel
    )


def scope(p: Profile) -> tuple[Json, Json]:
    require(enabled(p))
    owner = json.loads(secret(p.secrets / "standing-owner.json"))
    require(set(owner) == {"channel", "since", "passkey"} and owner["channel"] == p.channel)
    native_passkey.validate(owner)
    pin = json.loads(secret(p.secrets / "legacy-six.json"))
    require(
        set(pin) == {"channel", "issued", "until", "queue_key", "entries", "batch_sha256"}
        and pin["channel"] == p.channel
    )
    require(all(type(x) is int for x in (owner["since"], pin["issued"], pin["until"])))
    require(
        0 <= owner["since"] <= pin["issued"] <= time.time() < pin["until"] <= pin["issued"] + 21600
    )
    require(re.fullmatch("[a-f0-9]{64}", pin["queue_key"]))
    require(type(pin["entries"]) is list and len(pin["entries"]) == 6)
    require(re.fullmatch("[a-f0-9]{64}", pin["batch_sha256"]))
    entries = []
    for item in pin["entries"]:
        require(set(item) == {"plan", "source"})
        src = item["source"]
        require(set(src) == {"id", "revision"} and re.fullmatch("[A-Za-z0-9_-]{1,128}", src["id"]))
        require(
            src["revision"].endswith("Z")
            and datetime.fromisoformat(src["revision"]).timestamp() <= pin["issued"]
        )
        plan = item["plan"]
        require(
            set(plan)
            == set(
                "channel action metadata video_sha256 privacy notify_subscribers intent publish_at".split()
            )
        )
        require(
            plan["channel"] == p.channel
            and plan["action"] == "fresh"
            and plan["notify_subscribers"] is True
        )
        spec = Upload.model_validate(plan["metadata"], strict=True)
        require(standing.canonical(spec.model_dump()) == standing.canonical(plan["metadata"]))
        require(
            re.fullmatch("[0-9a-f]{64}", plan["video_sha256"])
            and spec.file == "release-" + plan["video_sha256"] + ".mp4"
        )
        require(
            re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", plan["publish_at"]
            )
        )
        require(plan["privacy"] == "private" and plan["intent"] == "NEW_PRODUCTION_PUBLIC_RELEASE")
        entries.append({**item, "plan": plan})
    require(
        len({x["source"]["id"] for x in entries})
        == len({x["plan"]["video_sha256"] for x in entries})
        == 6
    )
    slots = [x["plan"]["publish_at"] for x in entries]
    require(len(set(slots)) == 6 and slots == sorted(slots))
    return owner, {
        **pin,
        "entries": entries,
        "purpose": PURPOSE,
        "enrollment": standing.digest(owner),
    }


def dispatch(p: Profile, r: Request) -> Json:
    require(r.channel == p.channel)
    owner, data = scope(p)
    decision = standing.digest(data)
    now = int(time.time())
    if r.action == "status":
        require(r.owner is None and r.decision is None)
        path = p.state / "publisher.sqlite"
        if not path.exists():
            return dict(state="not_authorized")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='legacy_six'"
            ).fetchone():
                return dict(state="not_authorized")
            require(db.execute("SELECT channel FROM binding WHERE id=1").fetchone() == (p.channel,))
            saved = db.execute(
                "SELECT decision,activated FROM legacy_six WHERE singleton=1"
            ).fetchone()
            if not saved:
                return dict(state="not_authorized")
            require(saved[0] == decision and data["issued"] <= saved[1] <= now < data["until"])
            return dict(state="authorized", decision=decision, until=data["until"])
    require(not os.getenv("YT_LEGACY_NOTIFY_JOB"))
    for entry in data["entries"]:
        jobs.fresh_deadline(entry["plan"]["publish_at"])
    with database(p) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS legacy_six(singleton INTEGER PRIMARY KEY CHECK(singleton=1),decision TEXT UNIQUE,activated INTEGER,evidence TEXT)"
        )
        require(not db.execute("SELECT 1 FROM legacy_six").fetchone())
        if r.action == "activate":
            require(r.owner and r.decision == decision)
            issued = native_passkey.check(db, owner, decision, r.owner or {}, consume=True)
            require(data["issued"] <= issued <= now < data["until"])
            db.execute(
                "INSERT INTO legacy_six VALUES(1,?,?,?)",
                (decision, now, standing.digest(r.owner or {})),
            )
            return dict(state="authorized", decision=decision, until=data["until"])
    require(r.owner is None and r.decision is None)
    expires = min(now + 30, data["until"])
    return {
        **data,
        "decision": decision,
        "expires": expires,
        **native_passkey.issue(p, owner, decision, expires, purpose=PURPOSE),
    }


def guard(
    p: Profile,
    job: str,
    decision: str,
    reservation: Json,
    *,
    consume: bool = False,
    continuing: bool = False,
) -> None:
    _, data = scope(p)
    require(standing.digest(data) == decision and os.getenv("YT_LEGACY_NOTIFY_JOB") == job)
    plan = jobs.status(p, job)["plan"]
    fixed = dict(plan)
    require(re.fullmatch("[a-f0-9]{64}", fixed.pop("legacy_handoff_digest", "")))
    match = [
        i
        for i, item in enumerate(data["entries"])
        if jobs.canonical(item["plan"]) == jobs.canonical(fixed)
    ]
    require(len(match) == 1)
    idx = match[0]
    claim = reservation["claim"]
    checked = claim["checked"]
    require(type(checked) is int and not (consume and continuing))
    expected: Json = dict(
        decision=decision, job_id=job, checked=checked, state="legacy_exclusive_clear_v1"
    )
    deadline = checked + 30
    if "transfer_until" in claim:
        end = claim["transfer_until"]
        require(type(end) is int and deadline < end <= min(checked + 900, data["until"]))
        expected["transfer_until"] = end
        if continuing:
            deadline = end
    require(claim == expected)
    standing.verify(
        bytes.fromhex(data["queue_key"]),
        "legacy-six-reservation",
        claim,
        bytes.fromhex(reservation["signature"]),
    )
    with database(p) as db:
        row = db.execute(
            "SELECT activated FROM legacy_six WHERE decision=?", (decision,)
        ).fetchone()
        require(row and row[0] <= checked <= time.time() < min(deadline, data["until"]))
        db.execute(
            "CREATE TABLE IF NOT EXISTS legacy_consumed(position INTEGER PRIMARY KEY,job TEXT UNIQUE,proof TEXT UNIQUE)"
        )
        done = [x[0] for x in db.execute("SELECT job FROM legacy_consumed ORDER BY position")]
        require(len(done) == idx or (not consume and len(done) == idx + 1 and done[-1] == job))
        if continuing or len(done) > idx:
            require(
                len(done) == idx + 1
                and db.execute(
                    "SELECT 1 FROM legacy_consumed WHERE position=? AND job=? AND proof=?",
                    (idx, job, standing.digest(reservation)),
                ).fetchone()
            )
            require(
                db.execute(
                    "SELECT 1 FROM jobs WHERE id=? AND plan=? AND state='check_studio' AND video IS NULL",
                    (job, jobs.canonical(plan)),
                ).fetchone()
            )
            require(
                db.execute(
                    "SELECT count(*) FROM attempts WHERE fingerprint IN (?,?)",
                    ("upload:" + plan["video_sha256"], "fresh-slot:" + plan["publish_at"]),
                ).fetchone()[0]
                == 2
            )
        for previous in done[:idx]:
            require(
                db.execute(
                    "SELECT 1 FROM jobs WHERE id=? AND state='scheduled_processed' AND video IS NOT NULL",
                    (previous,),
                ).fetchone()
            )
        if consume:
            db.execute(
                "INSERT INTO legacy_consumed VALUES(?,?,?)",
                (idx, job, standing.digest(reservation)),
            )
            for key in ("upload:" + plan["video_sha256"], "fresh-slot:" + plan["publish_at"]):
                db.execute("INSERT INTO attempts VALUES(?)", (key,))
            require(
                db.execute(
                    "UPDATE jobs SET state='check_studio',expires=NULL WHERE id=? AND state='preview' AND expires>? AND plan=?",
                    (job, time.time(), jobs.canonical(plan)),
                ).rowcount
                == 1
            )
