"""Terminal-only decision for one synthetic private edit. No network transport or MCP tool."""

import hashlib
import os
import secrets
import sqlite3
import stat
import sys
import time
from contextlib import closing
from dataclasses import asdict, replace

import httpx

from youtube_mcp.api import DATA, Json
from youtube_mcp.config import Profile, require
from youtube_mcp.jobs import canonical
from youtube_mcp.management import PrivateFixture, _owned_fixture
from youtube_mcp.tools.queue_review import preserved

PHRASE = "CONFIRM PRIVATE TEST ONLY"
TITLE = "PRIVATE QUALIFICATION FIXTURE"
PURPOSE = "offline-private-disable-embedding-v1"


def _plan(
    p: Profile, pin: PrivateFixture, transport: httpx.BaseTransport, enabled: bool, disclosure: bool
) -> tuple[str, Json, Json]:
    require(type(disclosure) is bool)
    row = _owned_fixture(p, pin, transport, enabled=enabled)
    # Never add rehearsal state to a provisioned management candidate.
    require((p.state / "management-grant.json").lstat().st_size == 0)
    require((p.secrets / "desktop.json").lstat().st_size == 0)
    require(row["snippet"]["title"] == TITLE)
    status = row["status"]
    require(status["embeddable"] is True)
    require(
        set(status)
        <= {
            "privacyStatus",
            "uploadStatus",
            "license",
            "publicStatsViewable",
            "embeddable",
            "selfDeclaredMadeForKids",
            "madeForKids",
        }
    )
    target = {**row, "status": {**status, "embeddable": False}}
    expected = preserved(target, pin.channel, pin.video)
    require(expected != pin.preserved_digest)
    review = {
        "purpose": PURPOSE,
        "pin": asdict(pin),
        "title": TITLE,
        "privacy": "private",
        "embeddable": False,
        "expected_disclosure": disclosure,
        "target_digest": expected,
    }
    return hashlib.sha256(canonical(review).encode()).hexdigest(), review, target


def _ledger(p: Profile) -> sqlite3.Connection:
    db = sqlite3.connect((p.state / "publisher.sqlite").as_uri() + "?mode=rw", uri=True, timeout=0)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        require(db.execute("SELECT id,channel FROM binding").fetchall() == [(1, p.channel)])
        return db
    except Exception:
        db.close()
        raise


def _check_files(p: Profile) -> None:
    for name in ("publisher.sqlite", "publisher.lock"):
        info = (p.state / name).lstat()
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077
        )


def operator_decision(
    p: Profile,
    pin: PrivateFixture,
    transport: httpx.BaseTransport,
    *,
    disclosure: bool,
    enabled: bool = False,
) -> str:
    """The caller cannot supply an answer. Rehearsal decisions never authorize live work."""
    require(sys.stdin.isatty() and sys.stdout.isatty())
    require(os.ttyname(sys.stdin.fileno()) == os.ttyname(sys.stdout.fileno()))
    issued = int(time.time())
    digest, review, _ = _plan(p, pin, transport, enabled, disclosure)
    _check_files(p)
    print("OFFLINE ONLY. Confirm a disposable unscheduled private test. Disable embedding only.")
    print(canonical({**review, "expires": issued + 120, "decision": digest}))
    require(input("Type the exact test video ID: ") == pin.video)
    require(input("Type " + PHRASE + ": ") == PHRASE)
    nonce = secrets.token_hex(32)
    with p.exclusive(), closing(_ledger(p)) as db, db:
        require(issued <= time.time() < issued + 120)
        db.execute("""CREATE TABLE IF NOT EXISTS offline_private_decision(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), nonce TEXT UNIQUE NOT NULL,
            digest TEXT NOT NULL, issued INTEGER NOT NULL, state TEXT NOT NULL)""")
        result = db.execute(
            "INSERT OR IGNORE INTO offline_private_decision VALUES(1,?,?,?,'approved')",
            (nonce, digest, issued),
        )
        require(result.rowcount == 1)
    return nonce


def rehearse(
    p: Profile,
    pin: PrivateFixture,
    transport: httpx.BaseTransport,
    nonce: str,
    *,
    disclosure: bool,
    enabled: bool = False,
) -> str:
    """Commit a durable hold before the one conditional mock call. Never retry."""
    require(enabled is True and type(transport) is httpx.MockTransport)
    digest, review, target = _plan(p, pin, transport, enabled, disclosure)
    _check_files(p)
    with p.exclusive():
        require(_plan(p, pin, transport, enabled, disclosure)[0] == digest)
        with closing(_ledger(p)) as db, db:
            row = db.execute(
                "SELECT issued FROM offline_private_decision WHERE singleton=1 AND state='approved' AND nonce=? AND digest=?",
                (nonce, digest),
            ).fetchone()
            require(row and row[0] <= time.time() < row[0] + 120)
            require(
                db.execute(
                    "UPDATE offline_private_decision SET state='held_offline' WHERE singleton=1 AND state='approved'"
                ).rowcount
                == 1
            )
        status = target["status"]
        body = {
            k: status[k]
            for k in (
                "license",
                "embeddable",
                "privacyStatus",
                "publicStatsViewable",
                "selfDeclaredMadeForKids",
            )
        }
        try:
            with httpx.Client(
                transport=transport, trust_env=False, follow_redirects=False, timeout=5
            ) as client:
                require(row[0] <= time.time() < row[0] + 120)
                response = client.put(
                    DATA + "videos",
                    params={"part": "status"},
                    headers={"If-Match": pin.etag},
                    json={"id": pin.video, "status": body},
                )
            require(response.status_code == 200)
            receipt = response.json()
            require(receipt["id"] == pin.video and receipt["etag"] != pin.etag)
            require(
                canonical(receipt["status"])
                == canonical({**status, "containsSyntheticMedia": disclosure})
            )
            after = replace(pin, etag=receipt["etag"], preserved_digest=review["target_digest"])
            actual = _owned_fixture(p, after, transport, enabled=enabled)
            require(canonical(actual) == canonical({**target, "etag": after.etag}))
            with closing(_ledger(p)) as db, db:
                require(
                    db.execute(
                        "UPDATE offline_private_decision SET state='verified_offline' WHERE nonce=? AND digest=? AND state='held_offline'",
                        (nonce, digest),
                    ).rowcount
                    == 1
                )
            return "verified_offline"
        except Exception:
            return "held_offline"
