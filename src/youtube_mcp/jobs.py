"""A preview is immutable. Commit an attempt before touching Google, never replay it."""

import hashlib
import json
import re
import sqlite3
import time
from datetime import datetime

from youtube_mcp.api import Json
from youtube_mcp.config import Profile, Refused, require
from youtube_mcp.utils.quota import database


def canonical(payload: Json) -> str:
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def purge(p: Profile) -> None:
    """Purge API data after 28 days. Keep local attempt digests independent of plan data."""
    with database(p) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, plan TEXT NOT NULL, state TEXT NOT NULL,
                expires INTEGER, video TEXT, created INTEGER NOT NULL)""")
        db.execute("CREATE TABLE IF NOT EXISTS attempts (fingerprint TEXT PRIMARY KEY)")
        db.execute(
            "DELETE FROM jobs WHERE created < ? OR (state='preview' AND expires < ?)",
            (time.time() - 28 * 86400, time.time()),
        )


def preview(p: Profile, kind: str, payload: Json) -> Json:
    document = {"channel": p.channel, "action": kind, **payload}
    plan = canonical(document)
    job = hashlib.sha256(plan.encode()).hexdigest()
    purge(p)
    with database(p) as db:
        require(
            db.execute("SELECT count(*) FROM jobs WHERE state='preview'").fetchone()[0] < 200,
            "Too many pending previews",
        )
        db.execute(
            "INSERT OR IGNORE INTO jobs(id,plan,state,expires,created) VALUES (?,?,'preview',?,?)",
            (job, plan, int(time.time()) + 86400, int(time.time())),
        )
    return status(p, job)


def record(p: Profile, job: str) -> sqlite3.Row:
    with database(p) as db:
        row: sqlite3.Row | None = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
    if row is None:
        raise Refused("Unknown job")
    require(hashlib.sha256(row["plan"].encode()).hexdigest() == job)
    require(json.loads(row["plan"])["channel"] == p.channel)
    return row


def status(p: Profile, job: str) -> Json:
    row = record(p, job)
    plan: Json = json.loads(row["plan"])
    result: Json = {
        "job_id": job,
        "plan": plan,
        "state": row["state"],
        "video_id": row["video"],
        "expires_unix": row["expires"],
    }
    thumbnail = plan.get("metadata", {}).get("thumbnail")
    if plan["action"] == "fresh" and row["state"] == "scheduled_processed" and thumbnail:
        match = re.fullmatch(r"thumbnail-([0-9a-f]{64})\.(jpg|png)", thumbnail)
        if match is None:
            raise Refused("Invalid persisted thumbnail address")
        result["thumbnail_sha256"] = match.group(1)
    return result


def approve(p: Profile, job: str) -> None:
    """Operator CLI only. A second approval cannot reset an attempt."""
    with p.exclusive():
        state = status(p, job)
        action = state["plan"]["action"]
        if action == "fresh":
            require(p.fresh_enabled and state["state"] == "preview")
            fresh_deadline(state["plan"]["publish_at"])
        else:
            require(p.mode == "schedule" or (p.mode == "stage" and action == "stage"))
        require(
            state["state"] in {"preview", "approved"}
            and (state["state"] == "approved" or state["expires_unix"] > time.time())
        )
        with database(p) as db:
            db.execute(
                "UPDATE jobs SET state='approved',expires=? WHERE id=?",
                (int(time.time()) + 900, job),
            )


def fresh_deadline(target: str) -> None:
    require(
        datetime.fromisoformat(target).timestamp() > time.time() + 3600,
        "Need over one hour of lead",
    )


def claim(p: Profile, job: str, key: str, slot: str | None = None) -> None:
    try:
        with database(p) as db:
            db.execute("INSERT INTO attempts VALUES (?)", (key,))
            if slot is not None:
                db.execute("INSERT INTO attempts VALUES (?)", ("fresh-slot:" + slot,))
            result = db.execute(
                """UPDATE jobs SET state='check_studio',expires=NULL
                        WHERE id=? AND state='approved' AND expires>?""",
                (job, time.time()),
            )
            require(result.rowcount == 1, "Missing or expired approval")
    except sqlite3.IntegrityError:
        raise Refused("Already attempted this media or schedule, check Studio") from None


def thumbnail_attempted(p: Profile, job: str) -> bool:
    with database(p) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS fresh_thumbnail_attempts(
                    job TEXT PRIMARY KEY, video TEXT NOT NULL, sha256 TEXT NOT NULL)""")
        row = db.execute("SELECT 1 FROM fresh_thumbnail_attempts WHERE job=?", (job,)).fetchone()
        return row is not None


def claim_thumbnail(p: Profile, job: str, video: str, digest: str) -> None:
    with database(p) as db:
        changed = db.execute(
            "INSERT OR IGNORE INTO fresh_thumbnail_attempts VALUES (?,?,?)", (job, video, digest)
        )
        require(changed.rowcount == 1, "Thumbnail already attempted; check Studio")


def progress(p: Profile, job: str, video: str, state: str) -> None:
    with database(p) as db:
        db.execute("UPDATE jobs SET state=?,video=? WHERE id=?", (state, video, job))
