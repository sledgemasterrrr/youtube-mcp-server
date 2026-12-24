"""Owner-local maintenance latch. No MCP transition or automatic timeout."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
from contextlib import closing

from youtube_mcp.config import VIDEO, Profile, require


def idle(p: Profile) -> None:
    """Caller owns the profile lock. Never purge to make an attempt look settled."""
    require((p.state / "publisher.sqlite").is_file(), "Missing ledger")
    uri = (p.state / "publisher.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        require(db.execute("SELECT id,channel FROM binding").fetchall() == [(1, p.channel)])
        expected: set[str] = set()
        for job, raw, state, video in db.execute("SELECT id,plan,state,video FROM jobs"):
            require(hashlib.sha256(raw.encode()).hexdigest() == job)
            plan = json.loads(raw)
            require(plan["channel"] == p.channel)
            require(
                (plan["action"], state)
                in {
                    ("stage", "staged"),
                    ("schedule", "scheduled"),
                    ("fresh", "scheduled_processed"),
                },
                "Unresolved job, review before maintenance",
            )
            require(isinstance(video, str) and re.fullmatch(VIDEO, video))
            if state == "scheduled":
                require(plan["video_id"] == video)
                expected.add("schedule:" + plan["stage_job_id"])
            else:
                expected.add("upload:" + plan["video_sha256"])
            if state == "scheduled_processed":
                expected.add("fresh-slot:" + plan["publish_at"])
        require(
            expected == {row[0] for row in db.execute("SELECT fingerprint FROM attempts")},
            "Unmatched attempts, reconcile in Studio",
        )


def sync_directory(p: Profile) -> None:
    fd = os.open(p.state, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def begin(p: Profile) -> str:
    with p._lock():
        p.require_active()
        idle(p)
        marker = p.channel + ":" + secrets.token_hex(16)
        path = p.state / "maintenance.hold"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
        # A torn marker blocks operations. Never clean it up on an ambiguous failure.
        with os.fdopen(os.open(path, flags, 0o600), "w") as out:
            out.write(marker)
            out.flush()
            os.fsync(out.fileno())
        sync_directory(p)
        require(p.hold() == marker)
        return marker


def end(p: Profile, marker: str) -> None:
    with p._lock():
        require(bool(marker) and p.hold() == marker)
        idle(p)
        (p.state / "maintenance.hold").unlink()
        sync_directory(p)


def operator(p: Profile, command: str) -> None:
    if command == "maintenance-begin":
        print("HELD", begin(p))
        return
    with p._lock():
        marker = p.hold()
        if marker:
            idle(p)
    if command == "maintenance-status":
        print("HELD " + marker if marker else "NO HOLD")
        return
    require(command == "maintenance-end" and marker is not None and sys.stdin.isatty())
    phrase = "RESUME " + str(marker)
    require(input(f"After health, identity and ledger checks type {phrase}: ") == phrase)
    end(p, str(marker))
    print("Maintenance ended")
