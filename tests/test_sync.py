import time
from dataclasses import replace

import httpx
import pytest

from youtube_mcp import jobs, server
from youtube_mcp.api import YouTube
from youtube_mcp.tools import sync
from youtube_mcp.utils.quota import database, quota


def fake(monkeypatch, profile, error=0, foreign=False):
    monkeypatch.setattr(sync, "bounded", sync.run)
    calls = []
    monkeypatch.setattr("youtube_mcp.api.access", lambda *_: ("fixture", time.time() + 3600))

    def read(self, method, url, **kwargs):
        assert method == "GET"
        args = kwargs["params"]
        endpoint = url.split("/")[-1]
        calls.append(endpoint)
        if endpoint == "channels":
            item = dict(
                id=profile.channel,
                snippet=dict(title="Fixture"),
                statistics=dict(hiddenSubscriberCount=True, subscriberCount="1", viewCount="0"),
                contentDetails=dict(relatedPlaylists=dict(uploads="uploads")),
            )
            if foreign and calls.count("channels") == 3:
                item["id"] = "UC" + "b" * 22
            return httpx.Response(200, json=dict(items=[item]))
        if endpoint == "playlistItems":
            return httpx.Response(200, json=dict(items=[], nextPageToken="more"))
        if endpoint == "videos":
            return httpx.Response(
                200,
                json=dict(
                    items=[
                        dict(
                            id=args["id"],
                            snippet=dict(
                                channelId=profile.channel,
                                title="Fixture",
                                publishedAt="2025-01-01T00:00:00Z",
                            ),
                            status=dict(privacyStatus="private"),
                            contentDetails=dict(duration="PT12S"),
                        )
                    ]
                ),
            )
        assert endpoint == "reports" and args["ids"] == "channel==MINE"
        assert args["maxResults"] == ("28" if args["dimensions"] == "day" else "51")
        assert args["sort"] == ("day" if args["dimensions"] == "day" else "-views")
        assert "Revenue" not in args["metrics"]
        if error == -1:
            raise httpx.ConnectError("secret")
        if error:
            return httpx.Response(error, text="secret")
        return httpx.Response(
            200,
            json=dict(
                columnHeaders=[
                    dict(name=x) for x in [args["dimensions"], *args["metrics"].split(",")]
                ]
            ),
        )

    monkeypatch.setattr(YouTube, "request", read)
    return calls


def test_sync_entry(profile, monkeypatch):
    calls = fake(monkeypatch, profile)
    jobs.purge(profile)
    with database(profile) as db:
        db.execute(
            "INSERT INTO jobs VALUES ('j','{}','staged',NULL,?,?)", ("z" * 11, int(time.time()))
        )
    result = server.dispatch(profile, "channel_sync", {})
    assert result["state"] == "verified"
    assert result["daily"] == {"state": "empty", "rows": []}
    assert result["metadata"]["subscribers"] is None and result["metadata"]["views"] == 0
    assert result["inventory"]["state"] == "incomplete"
    assert result["inventory"]["videos"][0]["source"] == "receipt"
    assert server.dispatch(profile, "channel_sync", {}) == {"state": "quota"}
    assert calls.count("playlistItems") == 2 and calls.count("reports") == 7
    assert quota(profile)["units_reserved"] == 6
    assert "channel_sync" not in server.catalog(replace(profile, analytics=False))
    assert "channel_sync" not in server.catalog(replace(profile, mode="offline"))


@pytest.mark.parametrize(
    ("code", "state"),
    [(401, "auth"), (400, "unsupported"), (403, "forbidden"), (429, "quota"), (-1, "transport")],
)
def test_sync_errors(profile, monkeypatch, code, state):
    fake(monkeypatch, profile, code)
    result = server.dispatch(profile, "channel_sync", {})
    assert result["daily"]["state"] == state and "secret" not in str(result)


def test_sync_fail_closed(profile, monkeypatch):
    calls = fake(monkeypatch, profile, foreign=True)
    assert server.dispatch(replace(profile, units=100), "channel_sync", {}) == {"state": "quota"}
    assert not calls
    assert server.dispatch(profile, "channel_sync", {}) == {"state": "identity"}


def test_report_schema_and_cutoff(profile, monkeypatch):
    from youtube_mcp.tools.sync import METRICS, report

    headers = [{"name": key} for key in ["day", *METRICS.split(",")]]
    row = ["2025-01-02", 0, 2.5, 3, 4, 1, 0, 0, 0, 0]
    data = dict(columnHeaders=headers, rows=[row])
    monkeypatch.setattr(YouTube, "read", lambda *a, **kw: data)
    with httpx.Client(trust_env=False) as http:
        api = YouTube(profile, http)

        def run():
            return report(api, "day", "2025-01-01", "2025-01-28")

        assert run() == dict(state="ok", rows=[row])
        row[0] = "2025-01-29"
        assert run() == dict(state="incomplete", rows=[])
        row[0] = "2025-01-02"
        headers.reverse()
        assert run() == dict(state="incomplete", rows=[])


def test_late_identity_discards_snapshot_and_releases_lock(profile, monkeypatch):
    calls = fake(monkeypatch, profile)
    start = time.monotonic()
    monkeypatch.setattr(
        sync.time, "monotonic", lambda: start + (31 if calls.count("channels") == 3 else 0)
    )
    assert server.dispatch(profile, "channel_sync", {}) == {"state": "transport"}
    with profile.exclusive():
        assert calls[-1] == "channels"


def test_remaining_timeout_covers_refresh_and_final_check(profile, monkeypatch):
    clock = [100.0]
    seen = []
    monkeypatch.setattr(sync.time, "monotonic", lambda: clock[0])

    def send(self, request):
        seen.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={}, request=request)

    monkeypatch.setattr(httpx.Client, "_send_single_request", send)

    def probe(api):
        api.http.post("https://example.invalid/refresh")
        clock[0] += 29
        api.http.get("https://example.invalid/verify")
        clock[0] += 1
        with pytest.raises(httpx.ReadTimeout):
            api.http.get("https://example.invalid/late")
        return {"state": "verified"}

    monkeypatch.setattr(sync, "snapshot", probe)
    assert sync.run(profile) == {"state": "transport"}
    assert seen == [5, 1]


def test_hard_stop_reaps_worker_and_releases_lock(profile, monkeypatch):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    from youtube_mcp.config import Refused

    for key, val in {
        "CHANNEL_ID": profile.channel,
        "MODE": profile.mode,
        "STATE": profile.state,
        "MEDIA": profile.media,
        "SECRETS": profile.secrets,
        "ANALYTICS": 1,
    }.items():
        monkeypatch.setenv("YT_" + key, str(val))
    # Stop the real worker inside its first quota reservation, before auth.
    # Observe its lock, then verify the timeout released it before returning.
    monkeypatch.setattr(sync, "HARD_SECONDS", 2.5)
    db = sqlite3.connect(profile.state / "publisher.sqlite")
    try:
        db.execute("BEGIN IMMEDIATE")
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(server.dispatch, profile, "channel_sync", {})
            until = time.monotonic() + 2
            while time.monotonic() < until:
                if (profile.state / "publisher.lock").exists():
                    with pytest.raises(Refused), profile.exclusive():
                        pytest.fail("worker did not hold the profile lock")
                    break
                time.sleep(0.02)
            else:
                pytest.fail("worker did not start")
            assert result.result(timeout=4) == {"state": "transport"}
            with profile.exclusive():
                assert result.done()
    finally:
        db.close()
    # A real worker can be started again. No grant exists and the quota
    # guard must return before attempting any external request.
    monkeypatch.setenv("YT_UNITS", "100")
    assert server.dispatch(replace(profile, units=100), "channel_sync", {}) == {"state": "quota"}


@pytest.mark.parametrize(
    "change",
    [
        {"privacyStatus": "public"},
        {"privacyStatus": "unlisted"},
        {"uploadStatus": "uploaded"},
        {"uploadStatus": None},
        {"publishAt": None},
        {"publishAt": []},
        {"publishAt": False},
        {"publishAt": "2030-01-01T00:00:00.123Z"},
        {"publishAt": "2029-12-01T00:00:00Z"},
        {"publishAt": "2030-01-01T02:00:00"},
        {"publishAt": "2030-01-01T02:00:00-00:00"},
        {"publishAt": "2030-01-01T02:00:00+01:60"},
        {"publishAt": "2030-02-30T02:00:00Z"},
        {"publishAt": "2030-01-01T02:00:00.1234Z"},
        {"publishAt": "9999-12-31T23:59:59-05:00"},
    ],
)
def test_unknown_schedule(change):
    checked = sync.datetime.fromisoformat("2030-01-01T00:00:00.123456Z")
    status = dict(
        privacyStatus="private", uploadStatus="processed", publishAt="2031-01-01T00:00:00Z"
    )
    assert sync.schedule_evidence(status | change, checked) == dict(
        state="unknown", checkedAt="2030-01-01T00:00:00.123Z"
    )


def test_inventory_schedule_contract(profile, monkeypatch):
    import json
    from pathlib import Path

    calls = []
    ids = ["a" * 11, "b" * 11, "c" * 11]
    valid = dict(privacyStatus="private", uploadStatus="processed")
    items = [
        dict(
            id=vid,
            snippet=dict(
                channelId=profile.channel, title="Synthetic", publishedAt="2029-01-01T00:00:00Z"
            ),
            contentDetails=dict(duration="PT1S"),
            status=status,
        )
        for vid, status in zip(
            ids, [valid | dict(publishAt="2030-01-01T03:00:00.25+02:00"), valid, []], strict=True
        )
    ]

    class Clock(sync.datetime):
        @classmethod
        def now(cls, tz=None):
            calls.append("clock")
            return cls.fromisoformat("2030-01-01T00:00:00.123456Z")

    def read(self, endpoint, **kwargs):
        calls.append(endpoint)
        if endpoint == "playlistItems":
            return dict(items=[dict(contentDetails=dict(videoId=i)) for i in ids])
        assert kwargs == dict(part="snippet,statistics,status,contentDetails", id=",".join(ids))
        return dict(items=items)

    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(YouTube, "read", read)
    with httpx.Client(trust_env=False) as http:
        api = YouTube(profile, http)
        result = sync.inventory(api, "uploads")
        assert calls == ["playlistItems", "videos", "clock"]
        assert result["state"] == "incomplete"
        fixture = Path(__file__).parent / "fixtures" / "sync_schedule.json"
        assert [v["schedule"] for v in result["videos"]] == json.loads(fixture.read_text())
        items[0]["snippet"]["channelId"] = "UC" + "b" * 22
        with pytest.raises(sync.Refused, match="identity"):
            sync.inventory(api, "uploads")
