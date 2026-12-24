"""Local management bridge. Only in-memory qualification until conditional writes are proven."""

import hashlib
import re
import time
from contextlib import closing
from datetime import datetime

import httpx

from youtube_mcp import qualify_private as q
from youtube_mcp.api import DATA, Json, YouTube
from youtube_mcp.config import Profile, require
from youtube_mcp.jobs import canonical
from youtube_mcp.management import candidate_only
from youtube_mcp.qualification import _check_files, _ledger
from youtube_mcp.tools.adoption import review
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


def schedule(
    stage: YouTube,
    p: Profile,
    video: str,
    target: str,
    spec: Upload,
    *,
    transport: httpx.MockTransport,
    enabled: bool = False,
) -> str:
    require(enabled is True and type(transport) is httpx.MockTransport)
    candidate_only(p, stage.profile.channel)
    require(p.state != stage.profile.state and p.secrets != stage.profile.secrets)
    _check_files(p)
    with (
        stage.profile.exclusive(),
        p.exclusive(),
        httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=10
        ) as http,
    ):
        plan = review(stage, video, target, enabled=True)
        require(
            spec.thumbnail is None
            and not re.search(r"\b(test|dummy|fixture|sample|smoke)\b", spec.title, re.I)
        )
        proof = q._attestation()
        require(
            proof["purpose"] == "adopt-production-schedule-v1"
            and proof["channel"] == p.channel
            and proof["video"] == video
        )
        require(
            type(proof["issued"]) is int and proof["issued"] <= time.time() < proof["issued"] + 120
        )
        with closing(_ledger(p)) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS native_schedule(video TEXT PRIMARY KEY,media TEXT UNIQUE,slot TEXT UNIQUE,decision TEXT UNIQUE,state TEXT)"""
            )
            require(
                not db.execute(
                    "SELECT 1 FROM native_schedule WHERE video=? OR media=? OR slot=?",
                    (video, plan["sha256"], target),
                ).fetchone()
            )
        q._authorize(p, proof, http)
        before = owned(p, http, video)
        require(
            before["etag"] == plan["etag"]
            and preserved(before, p.channel, video) == plan["snapshot"]
        )
        status = before["status"]
        require(status["privacyStatus"] == "private" and "publishAt" not in status)
        require(
            set(status) <= set(q.FIELDS) | {"uploadStatus", "madeForKids", "containsSyntheticMedia"}
        )
        require(
            status["containsSyntheticMedia"] is spec.synthetic_media
            and status["selfDeclaredMadeForKids"] is spec.made_for_kids
        )
        require(spec.file == before["fileDetails"]["fileName"])
        snippet = spec.metadata()["snippet"]
        if "defaultLanguage" in before["snippet"]:
            snippet["defaultLanguage"] = before["snippet"]["defaultLanguage"]
        change = {k: status[k] for k in (*q.FIELDS, "containsSyntheticMedia")}
        change["publishAt"] = target
        body = dict(id=video, snippet=snippet, status=change)
        decision = hashlib.sha256(
            canonical(
                dict(
                    channel=p.channel,
                    media=plan["sha256"],
                    snapshot=plan["snapshot"],
                    etag=plan["etag"],
                    body=body,
                )
            ).encode()
        ).hexdigest()
        require(proof["decision"] == decision)
        require(canonical(owned(p, http, video)) == canonical(before))
        quota(p, "videos.update")
        with closing(_ledger(p)) as db, db:
            db.execute(
                "INSERT INTO native_schedule VALUES(?,?,?,?,'held')",
                (video, plan["sha256"], target, decision),
            )
        require(
            q._attestation() == proof
            and proof["issued"] <= time.time() < min(plan["expires"], proof["issued"] + 120)
        )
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
        for result in (echo, owned(p, http, video)):
            require(result["id"] == video and result["snippet"]["channelId"] == p.channel)
            require(canonical(result["status"]) == canonical({**status, "publishAt": target}))
            require(all(result["snippet"].get(k) == v for k, v in snippet.items()))
        with closing(_ledger(p)) as db, db:
            require(
                db.execute(
                    "UPDATE native_schedule SET state='verified' WHERE decision=? AND state='held'",
                    (decision,),
                ).rowcount
                == 1
            )
        return "verified_synthetic"
