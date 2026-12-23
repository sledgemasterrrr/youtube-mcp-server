import time
from dataclasses import replace

import httpx
import pytest

from youtube_mcp import jobs, server
from youtube_mcp.api import YouTube
from youtube_mcp.utils.quota import database, quota


def fake(monkeypatch, profile, error=0, foreign=False):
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
