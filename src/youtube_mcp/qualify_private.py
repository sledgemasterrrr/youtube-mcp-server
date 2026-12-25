"""One attended private qualification. No server entry point or general API client."""

import hashlib
import json
import logging
import os
import re
import secrets
import stat
import sys
import time
from contextlib import closing
from pathlib import Path

import httpx

from youtube_mcp import auth
from youtube_mcp.api import DATA, Json
from youtube_mcp.config import VIDEO, Profile, require, secret
from youtube_mcp.jobs import canonical
from youtube_mcp.management import candidate_only
from youtube_mcp.qualification import TITLE, _check_files, _ledger
from youtube_mcp.tools.queue_review import check_etag, preserved
from youtube_mcp.utils.quota import quota

PURPOSE = "studio-disposable-never-public-unqueued-unscheduled-disable-embedding-v1"
PHRASE = "DISABLE EMBEDDING ON PRIVATE FIXTURE ONLY"
FIELDS = (
    "license",
    "privacyStatus",
    "embeddable",
    "publicStatsViewable",
    "selfDeclaredMadeForKids",
)


def _attestation() -> Json:
    path = Path("/fixture.json")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0)
        require(info.st_mode & 0o777 == 0o444 and os.fstatvfs(f.fileno()).f_flag & os.ST_RDONLY)
        require(0 < info.st_size <= 2048)
        proof: Json = json.loads(f.read(2049))
        return proof


def _check(p: Profile, proof: Json, *, purpose: str = PURPOSE) -> None:
    require(set(proof) == {"purpose", "channel", "video", "client_sha256", "disclosure", "issued"})
    candidate_only(p, proof["channel"])
    require(proof["purpose"] == purpose and re.fullmatch(VIDEO, proof["video"]))
    require(type(proof["disclosure"]) is bool and type(proof["issued"]) is int)
    require(proof["issued"] <= time.time() < proof["issued"] + 300)


def _authorize(p: Profile, proof: Json, http: httpx.Client) -> None:
    path = p.state / "management-grant.json"
    record = json.loads(secret(path))
    client = auth.desktop(p)
    require(set(record) == {"channel", "client_id", "refresh_token", "scopes"})
    require(hashlib.sha256(client["client_id"].encode()).hexdigest() == proof["client_sha256"])
    require(record["channel"] == p.channel and record["client_id"] == client["client_id"])
    require(record["scopes"] == auth.scopes(p) and record["refresh_token"])
    response = http.post(
        auth.OAUTH_ENDPOINT,
        data={
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "grant_type": "refresh_token",
            "refresh_token": record["refresh_token"],
        },
    )
    require(response.status_code == 200)
    token = response.json()
    require(token["scope"].split() == auth.scopes(p) and "Bearer" == token["token_type"])
    require(token["expires_in"] > 300 and token["access_token"])
    if "refresh_token" in token:
        require(isinstance(token["refresh_token"], str) and token["refresh_token"])
        auth.save(path, {**record, "refresh_token": token["refresh_token"]})
    http.headers["Authorization"] = "Bearer " + token["access_token"]


def _owned(p: Profile, proof: Json, http: httpx.Client) -> Json:
    return _owned_title(p, proof, http, TITLE)


def _owned_title(p: Profile, proof: Json, http: httpx.Client, title: str) -> Json:
    video = proof["video"]
    for endpoint, params in (
        ("channels", {"part": "id", "mine": "true", "maxResults": "2"}),
        ("videos", {"part": "snippet,status", "id": video}),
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
    preserved(row, p.channel, video)
    check_etag(row["etag"])
    require(row["snippet"]["title"] == title)
    status = row["status"]
    require(
        status["privacyStatus"] == "private"
        and set(status) <= set(FIELDS) | {"uploadStatus", "madeForKids", "containsSyntheticMedia"}
    )
    if "containsSyntheticMedia" in status:
        require(status["containsSyntheticMedia"] is proof["disclosure"])
    return row


def _match(row: Json) -> str:
    return '"' + str(row["etag"]).strip('"') + '"'


def _run(p: Profile, *, transport: httpx.MockTransport | None = None) -> None:
    require(os.environ.get("YT_PRIVATE_QUALIFICATION") == "one-disposable-edit")
    require(sys.stdin.isatty() and sys.stdout.isatty())
    require(os.ttyname(sys.stdin.fileno()) == os.ttyname(sys.stdout.fileno()))
    if transport is None:
        require(os.geteuid() == os.getegid() == 10001)
        require(
            (p.state, p.media, p.secrets)
            == (Path("/candidate/state"), Path("/candidate/media"), Path("/candidate/secrets"))
        )
    else:
        require(type(transport) is httpx.MockTransport)
    proof = _attestation()
    _check(p, proof)
    require(
        {x.name for x in p.state.iterdir()}
        == {"publisher.lock", "publisher.sqlite", "management-grant.json"}
    )
    require(
        {x.name for x in p.secrets.iterdir()} == {"desktop.json"} and not any(p.media.iterdir())
    )
    _check_files(p)
    with (
        p.exclusive(),
        httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=10
        ) as http,
    ):
        with closing(_ledger(p)) as db, db:
            require(
                all(
                    r[0] in ("binding", "usage", "sqlite_autoindex_usage_1")
                    for r in db.execute("SELECT name FROM sqlite_master")
                )
            )
        _authorize(p, proof, http)
        row = _owned(p, proof, http)
        require(row["status"]["embeddable"] is True)
        target = {**row["status"], "embeddable": False}
        body = {"id": proof["video"], "status": {k: target[k] for k in FIELDS}}
        start = int(time.time())
        deadline = min(start + 120, proof["issued"] + 300)
        _check(p, proof)
        review = {
            "proof": proof,
            "title": TITLE,
            "before": row["status"],
            "after": target,
            "snapshot": hashlib.sha256(canonical(row).encode()).hexdigest(),
            "etag": row["etag"],
            "request": body,
            "expires": deadline,
            "nonce": secrets.token_hex(32),
        }
        digest = hashlib.sha256(canonical(review).encode()).hexdigest()
        print(json.dumps(review, sort_keys=True, ensure_ascii=True))
        print("LIVE private edit. Confirm Studio evidence and decision", digest)
        require(input("Enter the exact disposable video ID: ") == proof["video"])
        require(input("Type " + PHRASE + ": ") == PHRASE)
        require(start <= time.time() < deadline and _attestation() == proof)
        require(canonical(_owned(p, proof, http)) == canonical(row))
        quota(p, "videos.update")
        with closing(_ledger(p)) as db, db:
            require(start <= time.time() < deadline)
            db.execute("""CREATE TABLE private_qualification(
                single INTEGER PRIMARY KEY CHECK(single=1), digest TEXT, review TEXT,
                state TEXT, receipt TEXT)""")
            db.execute(
                "INSERT INTO private_qualification VALUES(1,?,?,'held',NULL)",
                (digest, canonical(review)),
            )
        require(start <= time.time() < deadline and _attestation() == proof)
        response = http.put(
            DATA + "videos", params={"part": "status"}, headers={"If-Match": _match(row)}, json=body
        )
        require(response.status_code == 200)
        echo = response.json()
        check_etag(echo["etag"])
        require(echo["id"] == proof["video"] and _match(echo) != _match(row))
        require(
            canonical(echo["status"])
            == canonical({**target, "containsSyntheticMedia": proof["disclosure"]})
        )
        after = _owned(p, proof, http)
        require(canonical(after) == canonical({**row, "status": target, "etag": echo["etag"]}))
        with closing(_ledger(p)) as db, db:
            require(
                db.execute(
                    "UPDATE private_qualification SET state='verified',receipt=? WHERE digest=? AND state='held'",
                    (after["etag"], digest),
                ).rowcount
                == 1
            )


def main() -> None:
    logging.disable(logging.CRITICAL)
    os.umask(0o077)
    try:
        require(sys.argv[1:] == ["--qualify-private"])
        root = Path("/candidate")
        _run(
            Profile(
                os.environ["YT_CHANNEL_ID"],
                root / "state",
                root / "media",
                root / "secrets",
                "schedule",
            )
        )
    except (Exception, KeyboardInterrupt):
        sys.exit("Qualification refused or uncertain. Inspect ledger and Studio. Never repeat.")
    print("Private embedding edit verified. Conditional conflict handling remains unqualified.")


if __name__ == "__main__":
    main()
