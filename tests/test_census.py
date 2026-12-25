import hashlib
import secrets
import time
from dataclasses import replace

import httpx
import pytest
from starlette.testclient import TestClient

from youtube_mcp import jobs, server
from youtube_mcp.api import YouTube
from youtube_mcp.config import Refused
from youtube_mcp.tools import census
from youtube_mcp.utils.quota import database


@pytest.fixture
def scan(profile, monkeypatch):
    p = replace(profile, mode="stage", analytics=False)
    jobs.purge(p)
    monkeypatch.setattr(census, "_scan", {})
    monkeypatch.setenv("YT_CENSUS_CHANNEL", p.channel)
    monkeypatch.setattr("youtube_mcp.api.access", lambda *_: ("test", time.time() + 3600))
    calls = []
    control = {"n": 101, "fault": ""}

    def fake(self, method, url, **kwargs):
        endpoint = url.split("/")[-1]
        calls.append((method, endpoint))
        args = kwargs["params"]
        fault = control["fault"]
        if endpoint == "channels":
            return httpx.Response(
                200,
                json=dict(
                    items=[
                        dict(
                            id=p.channel, contentDetails=dict(relatedPlaylists=dict(uploads="list"))
                        )
                    ]
                ),
            )
        if endpoint == "playlistItems":
            start = int(args.get("pageToken", "0"))
            n = control["n"]
            items = [
                dict(contentDetails=dict(videoId=f"{i:011}"))
                for i in range(start, min(n, start + 50))
            ]
            result = dict(items=items, pageInfo=dict(totalResults=n))
            if start + 50 < n:
                result["nextPageToken"] = str(start + 50)
            if fault == "loop":
                result["nextPageToken"] = "50"
            if fault == "count":
                result["pageInfo"]["totalResults"] += 1
            if fault == "drift" and not start and len(calls) > 3:
                items.reverse()
            return httpx.Response(200, json=result)
        assert endpoint == "videos"
        if fault == "quota":
            return httpx.Response(403)
        items = [
            dict(
                id=vid,
                snippet=dict(channelId=p.channel, title="never return"),
                status=dict(privacyStatus="private", uploadStatus="processed"),
            )
            for vid in args["id"].split(",")
        ]
        if fault == "missing":
            items.pop()
        if fault == "other":
            items[0]["snippet"]["channelId"] = "other"
        if fault == "duplicate":
            items.append(items[0])
        if items:
            items[0]["status"]["publishAt"] = "2099-01-01T00:00:00Z"
        return httpx.Response(200, json=dict(items=items))

    monkeypatch.setattr(YouTube, "request", fake)

    def call(cursor=None):
        return server.dispatch(p, "channel_census", dict(channel=p.channel, cursor=cursor))

    return p, control, calls, call


def populate(p):
    with database(p) as db:
        for i in range(65):
            media = f"{i:064x}"
            plan = jobs.canonical(dict(channel=p.channel, action="stage", video_sha256=media))
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,NULL,?,0)",
                (
                    hashlib.sha256(plan.encode()).hexdigest(),
                    plan,
                    "staged" if i else "check_studio",
                    f"{i + 200:011}" if i else None,
                ),
            )
            db.execute("INSERT INTO attempts VALUES(?)", ("upload:" + media,))
        db.execute("INSERT INTO attempts VALUES(?)", ("fresh-slot:2030-01-01T00:00:00Z",))
        db.execute("INSERT INTO attempts VALUES(?)", ("schedule:" + "f" * 64,))
        db.execute("INSERT INTO attempts VALUES(?)", ("upload:" + "e" * 64,))


def test_paging(scan):
    p, _, calls, call = scan
    populate(p)
    pages = [call()]
    cost = len(calls)
    while pages[-1]["nextCursor"]:
        cursor = pages[-1]["nextCursor"]
        assert not pages[-1]["complete"]
        pages.append(call(cursor))
        with pytest.raises(Refused):
            call(cursor)
    assert pages[-1]["complete"] and pages[-1]["reasons"] == []
    assert [x["page"] for x in pages] == [0, 1, 2, 3]
    assert len({x["scan"] for x in pages}) == 1
    assert len(calls) == cost == 10 and all(m == "GET" for m, _ in calls)
    assert "never return" not in str(pages)
    assert len({v["id"] for x in pages for v in x["videos"]}) == 165
    assert pages[0]["videos"][0]["schedule"]["state"] == "scheduled"
    assert pages[0]["videos"][1]["schedule"]["state"] == "unknown"
    assert sum(len(x["receipts"]) for x in pages) == 65
    attempts = [a for x in pages for a in x["attempts"]]
    assert len(attempts) == 68
    assert sum(a["state"] == "historical_unknown" for a in attempts) == 3
    assert sum(a["state"] == "check_studio" for a in attempts) == 1
    assert "f" * 64 not in str(pages)
    with pytest.raises(Refused):
        call()


@pytest.mark.parametrize(
    "fault",
    [
        "count",
        "other",
        "missing",
        "loop",
        "duplicate",
        "drift",
        "quota",
        "local_limit",
        "playlist_limit",
    ],
)
def test_no_false_complete(scan, fault, monkeypatch):
    p, control, _, call = scan
    control["fault"] = fault
    if fault == "local_limit":
        populate(p)
        monkeypatch.setattr(census, "LOCAL_LIMIT", 10)
    if fault == "playlist_limit":
        monkeypatch.setattr(census, "PLAYLIST_PAGES", 1)
    page = call()
    while page["nextCursor"]:
        page = call(page["nextCursor"])
    assert not page["complete"] and page["reasons"]


def test_changes(scan):
    p, _, _, call = scan
    page = call()
    populate(p)
    with pytest.raises(ValueError):
        call(page["nextCursor"])


def test_deadline(scan, monkeypatch):
    _, _, _, call = scan
    page = call()
    monkeypatch.setattr(time, "time", lambda: page["checked"] + 30)
    with pytest.raises(Refused):
        call(page["nextCursor"])


def test_wire(scan, monkeypatch):
    p, control, calls, _ = scan
    control["n"] = 0
    token = secrets.token_hex(32)
    path = p.secrets / "mcp.token"
    path.touch(mode=0o600)
    path.write_text(token)
    with TestClient(server.PrivateHTTP(p, 8000), base_url="http://localhost:8000") as client:
        rpc = dict(
            jsonrpc="2.0",
            id=1,
            method="tools/call",
            params=dict(name="channel_census", arguments=dict(channel=p.channel)),
        )
        assert client.post("/mcp", json=rpc).status_code == 401
        with pytest.raises(Refused):
            server.dispatch(p, "channel_census", dict(channel="other"))
        assert not calls
        response = client.post(
            "/mcp",
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json, text/event-stream",
            },
            json=rpc,
        )
        data = response.json()["result"]["structuredContent"]
        assert data["complete"] and data["videos"] == []
    monkeypatch.delenv("YT_CENSUS_CHANNEL")
    assert "channel_census" not in server.catalog(p)


def test_expired_unsubmitted(scan):
    p, _, _, _ = scan
    slot = "2030-01-01T00:00:00Z"
    past = int(time.time()) - 60
    with database(p) as db:
        for i in range(5):
            plan = dict(channel=p.channel, action="stage", video_sha256=f"{i:064x}")
            if i in (1, 2):
                plan.update(action="fresh", publish_at=slot)
            raw = jobs.canonical(plan)
            db.execute(
                "INSERT INTO jobs VALUES(?,?,'approved',?,?,0)",
                (
                    hashlib.sha256(raw.encode()).hexdigest(),
                    raw,
                    past + 600 if i == 3 else past,
                    "abcdefghijk" if i == 4 else None,
                ),
            )
        db.execute("INSERT INTO attempts VALUES(?)", (f"upload:{2:064x}",))

    def expired():
        receipts, attempts, reasons = census.local(p)
        assert not reasons and all(a["state"] == "historical_unknown" for a in attempts)
        return {r["media"] for r in receipts if r["state"] == "expired_unsubmitted"}

    assert expired() == {f"{0:064x}", f"{1:064x}"}
    with database(p) as db:
        db.execute("INSERT INTO attempts VALUES(?)", ("fresh-slot:" + slot,))
    assert expired() == {f"{0:064x}"}
    with database(p) as db:
        assert db.execute("SELECT count(*) FROM jobs WHERE state='approved'").fetchone()[0] == 5
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 2
