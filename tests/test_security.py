import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient

from youtube_mcp import auth
from youtube_mcp.config import Refused
from youtube_mcp.server import PrivateHTTP, catalog
from youtube_mcp.utils import quota as usage


def test_quota_concurrency_buckets_and_binding(profile):
    p = replace(profile, units=8, uploads=1, searches=1)

    def reserve(_):
        try:
            usage.quota(p, "videos.list")
            return 1
        except Refused:
            return 0

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(reserve, range(24))) == 8
    for op in ("search.list", "videos.insert"):
        usage.quota(p, op)
        with pytest.raises(Refused):
            usage.quota(p, op)
    assert usage.quota(replace(p))["units_reserved"] == 8
    with pytest.raises(Refused):
        usage.quota(replace(p, channel="UC" + "z" * 22))
    with p.exclusive(), pytest.raises(Refused), p.exclusive():
        pytest.fail()


@pytest.mark.parametrize(("date", "hour"), [("2026-01-12", 8), ("2026-07-12", 7)])
def test_pacific_midnight(profile, date, hour):
    with patch.object(usage, "datetime") as clock:
        clock.now.return_value = datetime.fromisoformat(f"{date}T0{hour - 1}:59:59Z")
        usage.quota(profile, "videos.update")
        clock.now.return_value = datetime.fromisoformat(f"{date}T0{hour}:00:00Z")
        assert usage.quota(profile)["units_reserved"] == 0


def test_atomic_scoped_refresh(profile):
    original, rotated = secrets.token_hex(16), secrets.token_hex(16)
    auth.save(
        profile.secrets / "desktop.json",
        {
            "installed": {
                "token_uri": auth.OAUTH_ENDPOINT,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "client_id": "demo",
                "client_secret": "x",
            }
        },
    )
    path = profile.state / "oauth.json"
    auth.save(
        path,
        {
            "channel": profile.channel,
            "client_id": "demo",
            "scopes": auth.scopes(profile),
            "refresh_token": original,
        },
    )
    with pytest.raises(Refused):
        auth.load(replace(profile, mode="read"))
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400))) as client:
        with pytest.raises(Refused):
            auth.access(profile, client)
        assert auth.load(profile)["refresh_token"] == original
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200, json={"access_token": "new", "refresh_token": rotated, "expires_in": 3600}
            )
        )
    ) as client:
        assert auth.access(profile, client)[0] == "new"
    assert path.stat().st_mode & 0o777 == 0o600
    assert auth.load(profile)["refresh_token"] == rotated
    path.chmod(0o644)
    with pytest.raises(Refused):
        auth.load(profile)


def test_guard_and_redaction(profile, monkeypatch):
    with pytest.raises(FileNotFoundError):
        PrivateHTTP(profile, 8000)
    bearer = secrets.token_hex(32)
    path = profile.secrets / "mcp.token"
    path.write_text(bearer)
    path.chmod(0o600)
    with TestClient(PrivateHTTP(profile, 8000), base_url="http://localhost:8000") as client:
        assert client.post("/mcp").status_code == 401
        assert client.get("/health").status_code == 401
        valid = "Bearer " + bearer
        assert client.post("/mcp", headers=[("authorization", valid)] * 2).status_code == 401
        client.headers.update(
            {"Authorization": valid, "Accept": "application/json, text/event-stream"}
        )
        assert client.get("/health").status_code == 204
        assert client.post("/mcp", headers={"Host": "wrong.example"}).status_code == 421
        for origin in ("", "null", "https://wrong.example"):
            assert client.post("/mcp", headers={"Origin": origin}).status_code == 403
        assert client.post("/mcp", json={"text": "x" * 70000}).status_code == 413
        invalid = client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": [bearer]}
        )
        assert invalid.status_code == 400 and bearer[:8] not in invalid.text

        def broken(*a):
            raise ValueError(bearer)

        monkeypatch.setattr("youtube_mcp.server.dispatch", broken)
        r = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "profile_status", "arguments": {}},
            },
        )
        assert r.json()["result"]["isError"] and bearer not in r.text


def test_modes(profile):
    assert not any(
        "delete" in name or "auth" in name or name == "approve" for name in catalog(profile)
    )
    assert "execute_approved" not in catalog(replace(profile, mode="read"))
    assert "preview_schedule" not in catalog(replace(profile, mode="stage"))
    path = profile.secrets / "mcp.token"
    path.write_text("wrong")
    path.chmod(0o600)
    with pytest.raises(Refused):
        PrivateHTTP(profile, 8000)
