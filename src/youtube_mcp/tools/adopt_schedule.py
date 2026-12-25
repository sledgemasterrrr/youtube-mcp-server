"""Attended one-shot native scheduling. No stage credentials or remote write endpoint."""

import json
import os
import re
import stat
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

import httpx

from youtube_mcp import auth, native_broker, native_passkey, standing
from youtube_mcp import qualify_private as q
from youtube_mcp.api import DATA, Json
from youtube_mcp.config import VIDEO, Profile, Refused, require
from youtube_mcp.jobs import canonical
from youtube_mcp.management import candidate_only
from youtube_mcp.media import opened
from youtube_mcp.qualification import _check_files, _ledger
from youtube_mcp.tools.adoption import disclosure
from youtube_mcp.tools.publishing import Upload
from youtube_mcp.tools.queue_review import check_etag, preserved
from youtube_mcp.utils.quota import quota


def owned(p: Profile, http: httpx.Client, video: str) -> Json:
    for endpoint, params in (
        ("channels", {"mine": "true", "maxResults": "2", "part": "id"}),
        ("videos", {"id": video, "part": "snippet,status,fileDetails"}),
    ):
        quota(p, endpoint + ".list")
        response = http.get(DATA + endpoint, params=params)
        require(response.status_code == 200)
        data = response.json()
        require(
            not data.get("nextPageToken")
            and isinstance(data["items"], list)
            and len(data["items"]) == 1
        )
        row: Json = data["items"][0]
        if endpoint == "channels":
            require(row["id"] == p.channel)
    check_etag(row["etag"])
    preserved(row, p.channel, video)
    return row


def protected(name: str) -> Json:
    path = Path("/native") / name
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        st = os.fstat(stream.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1)
        require(st.st_mode & 0o777 == 0o444 and os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY)
        require(0 < st.st_size <= 65536)
        result: Json = json.loads(stream.read(65537))
        return result


def confirm(plan: Json, digest: str) -> None:
    require(sys.stdin.isatty() and sys.stdout.isatty() and os.ttyname(0) == os.ttyname(1))
    print("PUBLIC RELEASE AT THE EXACT UTC TIME BELOW. Review current and proposed metadata.")
    print(canonical(plan), digest)
    require(input("Enter video ID: ") == plan["body"]["id"])
    require(
        input("Type SCHEDULE EXISTING followed by a space and the decision digest: ")
        == "SCHEDULE EXISTING " + digest
    )


def reservation(pin: Json, decision: str, envelope: Json | None = None) -> Json:
    if envelope is None:
        envelope = protected("reservation.json")
    claim = envelope["claim"]
    require(set(claim) == {"id", "decision", "checked", "state"})
    require(claim["state"] == "native_exclusive_clear_v1" and claim["decision"] == decision)
    require(re.fullmatch("[a-f0-9]{64}", claim["id"]))
    require(
        type(claim["checked"]) is int and claim["checked"] <= time.time() < claim["checked"] + 30
    )
    standing.verify(
        bytes.fromhex(pin["queue_key"]),
        "native-reservation",
        claim,
        bytes.fromhex(envelope["signature"]),
    )
    return dict(claim)


def run(apply: bool) -> None:
    require(os.geteuid() == os.getegid() == 10001)
    root = Path("/candidate")
    p = Profile(
        os.environ["YT_CHANNEL_ID"], root / "state", root / "media", root / "secrets", "schedule"
    )
    try:
        print(schedule(p, apply=apply))
    except (Exception, KeyboardInterrupt):
        sys.exit(
            "Native operation blocked or uncertain. Check the ledger and owned status. Do not retry."
        )


def schedule(
    p: Profile,
    *,
    apply: bool,
    transport: httpx.MockTransport | None = None,
    broker: native_broker.Request | None = None,
) -> str | Json:
    require(os.getenv("YT_NATIVE_MANAGEMENT_CHANNEL") == p.channel)
    require(transport is None or type(transport) is httpx.MockTransport)
    require(p.state == Path("/candidate/state") or transport is not None)
    pin = protected("owner.json")
    require(isinstance(p, native_broker.Broker) == (broker is not None))
    if broker is not None:
        require(broker.channel == p.channel and broker.video == pin["video"])
        config = native_broker.enrollment(p)
        require(
            config["client_sha256"] == pin["client_sha256"]
            and config["queue_key"] == pin["queue_key"]
        )
        if apply:
            require(broker.decision is not None)
            native_broker.authorize(p, broker, pin, broker.decision or "")
        else:
            require(
                broker.action == "preview"
                and broker.decision is None
                and broker.owner is None
                and broker.reservation is None
            )
    candidate_only(p, pin["channel"])
    require(
        pin["purpose"] == "native-production-v1"
        and pin["never_public"] is True
        and pin["unscheduled"] is True
    )
    require(type(pin["issued"]) is int and pin["issued"] <= time.time() < pin["issued"] + 900)
    video, target = pin["video"], pin["target"]
    require(
        re.fullmatch(VIDEO, video)
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", target)
    )
    require(datetime.fromisoformat(target).timestamp() > time.time() + 3600)
    spec = Upload.model_validate(pin["metadata"], strict=True)
    require(
        spec.thumbnail is None
        and not re.search(r"\b(test|fixture|sample|dummy|smoke)\b", spec.title, re.I)
    )
    require({x.name for x in p.secrets.iterdir()} == {"desktop.json"})
    require(
        {x.name for x in p.state.iterdir()}
        == {"publisher.sqlite", "publisher.lock", "management-grant.json"}
    )
    _check_files(p)
    with (
        p.exclusive(),
        httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=10
        ) as http,
    ):
        with opened(p.media, spec.file) as media:
            require(media.digest == pin["sha256"])
            size = media.size
        with closing(_ledger(p)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS native_schedule(video TEXT PRIMARY KEY,media TEXT UNIQUE,slot TEXT UNIQUE,decision TEXT UNIQUE,state TEXT)"
            )
            require(
                not db.execute(
                    "SELECT 1 FROM native_schedule WHERE video=? OR media=? OR slot=?",
                    (video, pin["sha256"], target),
                ).fetchone()
            )
        q._authorize(p, pin, http)
        checked = int(time.time())
        before = owned(p, http, video)
        require(before["fileDetails"]["fileSize"] == str(size))
        require(
            not re.search(
                r"\b(test|fixture|sample|dummy|smoke)\b", before["snippet"]["title"], re.I
            )
        )
        require("defaultAudioLanguage" not in before["snippet"])
        status = before["status"]
        require(status["privacyStatus"] == "private" and "publishAt" not in status)
        require(
            set(status) <= set(q.FIELDS) | {"uploadStatus", "madeForKids", "containsSyntheticMedia"}
        )
        evidence = disclosure(pin, before)
        require(evidence["value"] is spec.synthetic_media)
        require(status["selfDeclaredMadeForKids"] is spec.made_for_kids)
        require(spec.file == before["fileDetails"]["fileName"])
        snippet = spec.metadata()["snippet"]
        if "defaultLanguage" in before["snippet"]:
            snippet["defaultLanguage"] = before["snippet"]["defaultLanguage"]
        change = {k: status[k] for k in q.FIELDS}
        if evidence["mode"] == "set":
            change["containsSyntheticMedia"] = spec.synthetic_media
        change["publishAt"] = target
        body = dict(id=video, snippet=snippet, status=change)
        plan = dict(
            channel=p.channel,
            media=pin["sha256"],
            disclosure=evidence,
            snapshot=preserved(before, p.channel, video),
            etag=before["etag"],
            body=body,
            current=before["snippet"],
            purpose="native-schedule-v1",
        )
        decision = standing.digest(plan)
        if not apply:
            if broker is not None:
                require(time.time() < checked + 30)
                return {
                    **plan,
                    **native_passkey.issue(
                        p, config, decision, min(checked + 30, pin["issued"] + 900)
                    ),
                    "prior": status,
                    "decision": decision,
                    "expires": min(checked + 30, pin["issued"] + 900),
                }
            if os.getenv("YT_NATIVE_CAPABILITY_EXPORT") == p.channel:
                out = Path("/handoff")
                info = out.lstat()
                require(
                    stat.S_ISDIR(info.st_mode)
                    and info.st_uid == os.geteuid()
                    and not info.st_mode & 0o077
                )
                require(checked <= time.time() < checked + 30)
                auth.save(
                    out / "native-capability.json",
                    dict(
                        channel=p.channel,
                        checked=checked,
                        scopes=auth.scopes(p),
                        purpose="verified-management-readback-v1",
                    ),
                )
            print(canonical(plan), decision)
            return "preview"
        require(
            os.getenv("YT_NATIVE_EXECUTE") == "one-existing-release"
            and pin["conditional_qualified"] is True
        )
        if broker is None:
            confirm(plan, decision)
            claim = reservation(pin, decision)
        else:
            claim = native_broker.authorize(p, broker, pin, decision)
        approved = time.time()
        require(canonical(owned(p, http, video)) == canonical(before))
        quota(p, "videos.update")
        with closing(_ledger(p)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS native_receipts(claim TEXT PRIMARY KEY,decision TEXT UNIQUE,approved REAL,etag TEXT)"
            )
            if broker is not None:
                if "passkey" in config:
                    if broker.owner is None:
                        raise Refused("Owner assertion required")
                    native_passkey.check(db, config, decision, broker.owner, consume=True)
                db.execute(
                    "CREATE TABLE IF NOT EXISTS native_owner_decisions(decision TEXT PRIMARY KEY, evidence TEXT UNIQUE)"
                )
                db.execute(
                    "INSERT INTO native_owner_decisions VALUES(?,?)",
                    (decision, standing.digest(broker.model_dump())),
                )
            db.execute(
                "INSERT INTO native_receipts VALUES(?,?,?,NULL)", (claim["id"], decision, approved)
            )
            db.execute(
                "INSERT INTO native_schedule VALUES(?,?,?,?,'held')",
                (video, pin["sha256"], target, decision),
            )
        require(protected("owner.json") == pin)
        if broker is None:
            require(reservation(pin, decision) == claim)
        else:
            require(
                native_broker.enrollment(p) == config
                and native_broker.authorize(p, broker, pin, decision, claimed=True) == claim
            )
        require(approved <= time.time() < min(approved + 120, pin["issued"] + 900))
        require(datetime.fromisoformat(target).timestamp() > time.time() + 3600)
        response = http.put(
            DATA + "videos",
            params={"part": "snippet,status"},
            headers={"If-Match": q._match(before)},
            json=body,
        )
        require(response.status_code == 200)
        echo = response.json()
        check_etag(echo["etag"])
        require(q._match(echo) != q._match(before))
        expected = {**status, "publishAt": target}
        expected.pop("containsSyntheticMedia", None)
        for result in (echo, owned(p, http, video)):
            require(result["id"] == video and result["snippet"]["channelId"] == p.channel)
            observed = result["status"].copy()
            if "containsSyntheticMedia" in observed or (
                result is echo and evidence["mode"] == "set"
            ):
                require(observed.pop("containsSyntheticMedia", None) is spec.synthetic_media)
            require(canonical(observed) == canonical(expected))
            require(all(result["snippet"].get(k) == v for k, v in snippet.items()))
        require(result["etag"] == echo["etag"])
        with closing(_ledger(p)) as db, db:
            db.execute(
                "UPDATE native_receipts SET etag=? WHERE decision=?", (echo["etag"], decision)
            )
            require(
                db.execute(
                    "UPDATE native_schedule SET state='verified' WHERE decision=? AND state='held'",
                    (decision,),
                ).rowcount
                == 1
            )
        if broker is not None:
            return dict(
                channel=p.channel,
                video=video,
                media=pin["sha256"],
                target=target,
                decision=decision,
                state="verified",
                etag=echo["etag"],
            )
        return "verified_synthetic" if transport is not None else "scheduled_verified"
