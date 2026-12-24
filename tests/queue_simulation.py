"""Offline protocol exercise. Excluded from runtime. Never accept an approval from a request."""

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from youtube_mcp.config import Refused, require
from youtube_mcp.jobs import canonical
from youtube_mcp.tools.queue_review import Review, check_etag, recovery, review


@dataclass(frozen=True)
class Intent:
    plan: Review
    disclosures: tuple[bool, ...]  # independent trusted baseline, not inferred from list


class Simulator(Protocol):
    def snapshot(self) -> tuple[str, list[dict]]:
        """Current verified channel and complete synthetic native queue."""
        ...

    def replace_status(self, video: str, if_match: str, status: dict) -> dict:
        """Conditional single attempt. Return id, new etag and status including disclosure."""
        ...


def encode(intent):
    plan = intent.plan
    return canonical(
        dict(
            version=1,
            action=plan.action,
            expires=plan.expires.isoformat(),
            changes=[asdict(c) for c in plan.changes],
            disclosures=list(intent.disclosures),
        )
    )


def digest(intent):
    return hashlib.sha256(encode(intent).encode()).hexdigest()


def setup(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE decisions(nonce TEXT PRIMARY KEY, digest TEXT NOT NULL, purpose TEXT NOT NULL,
          issued TEXT NOT NULL, expires TEXT NOT NULL);
        CREATE TABLE attempts(digest TEXT PRIMARY KEY, nonce TEXT UNIQUE NOT NULL, intent TEXT NOT NULL,
          state TEXT NOT NULL);
        CREATE TABLE claims(channel TEXT, resource TEXT, digest TEXT, PRIMARY KEY(channel,resource));
        CREATE TABLE legs(digest TEXT, ordinal INTEGER, started TEXT, receipt TEXT, PRIMARY KEY(digest,ordinal));
        """)


def fresh(plan, now):
    require(now.tzinfo is UTC and plan.expires.tzinfo is UTC)
    require(plan.expires - timedelta(minutes=2) <= now < plan.expires)
    for c in plan.changes:
        for slot in (c.source.scheduled, c.target):
            if slot:
                require(datetime.fromisoformat(slot) > now + timedelta(minutes=15))


def reserve(db, intent, nonce, now):
    plan = intent.plan
    key = digest(intent)
    require(plan.action in {"reschedule", "post_now", "swap"})
    require(len(plan.changes) == len(intent.disclosures) == (2 if plan.action == "swap" else 1))
    require(all(type(x) is bool for x in intent.disclosures))
    fresh(plan, now)
    channel = plan.changes[0].source.channel
    resources = set()
    for c in plan.changes:
        require(c.source.channel == channel and c.source.provenance == "owner_reviewed_production")
        resources.update(("video:" + c.source.video, "slot:" + c.source.scheduled))
        if c.target:
            resources.add("slot:" + c.target)
    with db:
        db.execute("BEGIN IMMEDIATE")
        decision = db.execute(
            "SELECT digest,purpose,issued,expires FROM decisions WHERE nonce=?", (nonce,)
        ).fetchone()
        purpose = "PUBLIC NOW" if plan.action == "post_now" else plan.action
        require(decision and decision[:2] == (key, purpose))
        require(plan.expires - timedelta(minutes=2) <= datetime.fromisoformat(decision[2]) <= now)
        require(now < datetime.fromisoformat(decision[3]) <= plan.expires)
        db.execute("INSERT INTO attempts VALUES (?,?,?,'held')", (key, nonce, encode(intent)))
        db.executemany("INSERT INTO claims VALUES (?,?,?)", [(channel, x, key) for x in resources])
    return datetime.fromisoformat(decision[3])


def snapshot(sim, plan):
    channel, rows = sim.snapshot()
    require(channel == plan.changes[0].source.channel)
    by_id = {r["id"]: r for r in rows}
    require(len(by_id) == len(rows))
    selected = {c.source.video for c in plan.changes}
    slots = {s for c in plan.changes for s in (c.target, c.source.scheduled) if s}
    for vid, row in by_id.items():
        require(row["snippet"]["channelId"] == channel)
        if vid not in selected:
            slot = row["status"]["publishAt"]
            instant = datetime.fromisoformat(slot)
            require(
                instant.tzinfo is not None
                and instant not in {datetime.fromisoformat(t) for t in slots}
            )
            if plan.action == "swap":
                require(
                    not min(slots)
                    < instant.astimezone(UTC)
                    .isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z")
                    < max(slots)
                )
    return [by_id[c.source.video] for c in plan.changes]


def execute(path, intent, nonce, sim: Simulator, clock):
    plan = intent.plan
    key = digest(intent)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA synchronous=FULL")
        try:
            started = clock()
            deadline = reserve(db, intent, nonce, started)
        except (Refused, sqlite3.IntegrityError):
            return "refused"
        state = "held"
        try:
            initial = snapshot(sim, plan)
            sources = tuple(c.source for c in plan.changes)
            target = plan.changes[0].target if plan.action == "reschedule" else None
            require(
                review(
                    sources[0].channel,
                    plan.action,
                    sources,
                    initial,
                    plan.expires - timedelta(minutes=2),
                    clock(),
                    target=target,
                )
                == plan
            )
            for item in initial:
                old = item["status"]
                require(
                    set(old)
                    <= {
                        "uploadStatus",
                        "privacyStatus",
                        "publishAt",
                        "license",
                        "embeddable",
                        "publicStatsViewable",
                        "selfDeclaredMadeForKids",
                        "madeForKids",
                    }
                )
            expected = initial.copy()
            for i, c in enumerate(plan.changes):
                require(canonical(snapshot(sim, plan)) == canonical(expected))
                old = initial[i]["status"]
                body = {
                    k: old[k]
                    for k in (
                        "license",
                        "embeddable",
                        "publicStatsViewable",
                        "selfDeclaredMadeForKids",
                    )
                }
                body["privacyStatus"] = c.privacy
                if c.target:
                    body["publishAt"] = c.target
                with db:
                    db.execute(
                        "INSERT INTO legs VALUES (?,?,?,NULL)", (key, i, clock().isoformat())
                    )
                now = clock()
                fresh(plan, now)
                require(started <= now < deadline)
                receipt = sim.replace_status(c.source.video, c.source.etag, body.copy())
                require(set(receipt) == {"id", "etag", "status"})
                check_etag(receipt["etag"])
                require(receipt["id"] == c.source.video and receipt["etag"] != c.source.etag)
                expected_status = {**old, **body}
                if not c.target:
                    expected_status.pop("publishAt")
                echo = {**expected_status, "containsSyntheticMedia": intent.disclosures[i]}
                require(canonical(receipt["status"]) == canonical(echo))
                expected[i] = {**initial[i], "status": expected_status, "etag": receipt["etag"]}
                live = snapshot(sim, plan)
                require(canonical(live) == canonical(expected))
                if i + 1 == len(plan.changes):
                    require(recovery(plan, live, clock()) == "target_observed")
                    next_state = "confirmed"
                else:
                    next_state = "partial_recovery"
                with db:
                    db.execute(
                        "UPDATE legs SET receipt=? WHERE digest=? AND ordinal=?",
                        (canonical(receipt), key, i),
                    )
                    db.execute(
                        "UPDATE attempts SET state=? WHERE digest=? AND state=?",
                        (next_state, key, state),
                    )
                state = next_state
        except Exception:
            # Never retry. A process crash leaves the precommitted state in SQLite.
            return state
        return state
