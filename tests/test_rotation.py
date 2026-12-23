import json
from dataclasses import replace

import httpx
import pytest

from deploy import consent
from tests.test_consent import RAW
from youtube_mcp import auth, jobs
from youtube_mcp.config import Refused


@pytest.mark.parametrize("action", ["upgrade", "renew", "wrong-channel", "wrong-scope", "busy"])
def test_replace(profile, monkeypatch, tmp_path, action):
    current = replace(profile, mode="stage")
    jobs.purge(current)
    auth.save(current.secrets / "desktop.json", json.loads(RAW))
    bearer = current.secrets / "mcp.token"
    bearer.write_text("fixture")

    def write(p, value):
        auth.save(
            p.state / "oauth.json",
            dict(
                channel=p.channel, client_id="fixture", refresh_token=value, scopes=auth.scopes(p)
            ),
        )

    write(current, "old")
    if action == "busy":
        j = jobs.preview(current, "stage", {})
        jobs.approve(current, j["job_id"])
    original = (current.state / "oauth.json").read_bytes()
    database = (current.state / "publisher.sqlite").read_bytes()
    vault = tmp_path / "rollback"
    vault.mkdir(mode=0o700)

    def fake(candidate, callback):
        assert candidate.state != current.state
        write(candidate, "fresh")

    def send(client, request, **kwargs):
        if request.method == "POST":
            assert str(request.url) == auth.OAUTH_ENDPOINT
            scope = auth.scopes(
                current if action == "renew" or b"refresh_token=old" in request.content else profile
            )
            return httpx.Response(
                200,
                json={
                    "access_token": "fixture",
                    "expires_in": 3600,
                    "scope": "bad" if action == "wrong-scope" else " ".join(scope),
                },
            )
        assert request.method == "GET" and request.url.path.endswith("channels")
        return httpx.Response(
            200, json={"items": [{"id": "other" if action == "wrong-channel" else current.channel}]}
        )

    monkeypatch.setattr(consent, "grant", fake)
    monkeypatch.setattr(httpx.Client, "send", send)
    callback = tmp_path / "socket"
    if action in ("renew", "upgrade"):
        consent.rotate(current, action, callback, vault)
        assert auth.load(current if action == "renew" else profile)["refresh_token"] == "fresh"  # noqa: S105 - disposable test values
        assert (vault / "oauth.json").read_bytes() == original
        with pytest.raises(Refused):
            consent.rotate(current, action, callback, vault)
        consent.rotate(current, "restore", callback, vault)
        assert auth.load(current)["refresh_token"] == "old"  # noqa: S105 - disposable test values
        assert (vault / "before-restore.json").is_file()
    else:
        with pytest.raises(Refused):
            consent.rotate(current, "upgrade", callback, vault)
        assert (current.state / "oauth.json").read_bytes() == original
        assert not (vault / "oauth.json").exists()
    assert (current.state / "publisher.sqlite").read_bytes() == database
    assert bearer.read_text() == "fixture"
