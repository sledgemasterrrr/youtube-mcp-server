import json
import socket
import threading
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from google_auth_oauthlib.flow import InstalledAppFlow

from deploy import consent
from youtube_mcp import auth
from youtube_mcp.api import YouTube
from youtube_mcp.config import Refused
from youtube_mcp.utils.quota import database

RAW = json.dumps(
    {
        "installed": {
            "client_id": "fixture",
            "client_secret": "fixture",
            "token_uri": auth.OAUTH_ENDPOINT,
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
        }
    }
).encode()


@pytest.mark.parametrize("failure", ["channel", "scope", "none"])
def test_first_consent(profile, monkeypatch, failure, capsys):
    from unittest.mock import MagicMock

    mock = MagicMock()
    monkeypatch.setattr(consent, "socket", mock)
    mock.socket.return_value.__enter__.return_value.accept.side_effect = OSError()
    profile = replace(profile, mode="stage")
    with database(profile):
        pass
    db = profile.state / "publisher.sqlite"
    before = db.read_bytes()
    bearer = profile.secrets / "mcp.token"
    bearer.write_text("unchanged")

    def run_local(flow, **kwargs):
        assert kwargs["host"] == "127.0.0.1" and kwargs["port"] == 8765
        assert not kwargs["open_browser"] and flow.autogenerate_code_verifier
        url, _ = flow.authorization_url()
        assert parse_qs(urlsplit(url).query)["code_challenge_method"] == ["S256"]
        return SimpleNamespace(
            token=object(),
            refresh_token="refresh-" + "fixture",
            granted_scopes=["other"] if failure == "scope" else auth.scopes(profile),
        )

    monkeypatch.setattr(InstalledAppFlow, "run_local_server", run_local)
    monkeypatch.setattr(
        YouTube,
        "read",
        lambda *a, **kw: {"items": [{"id": "other" if failure == "channel" else profile.channel}]},
    )
    path = profile.state / "callback"
    if failure == "none":
        consent.onboard(profile, RAW, path)
        assert auth.load(profile)["channel"] == profile.channel
        assert (profile.state / "oauth.json").stat().st_mode & 0o777 == 0o600
        with pytest.raises(Refused):
            consent.onboard(profile, RAW, path)
    else:
        with pytest.raises(Refused):
            consent.onboard(profile, RAW, path)
        assert not (profile.state / "oauth.json").exists()
        assert not (profile.secrets / "desktop.json").exists()
    assert db.read_bytes() == before and bearer.read_text() == "unchanged"
    assert not path.exists() and "fixture" not in str(capsys.readouterr())


def test_relay_only_loopback(tmp_path, monkeypatch):
    path = str(tmp_path / "test.sock")
    with (
        socket.socket(socket.AF_UNIX) as listener,
        socket.socket() as web,
        socket.socket(socket.AF_UNIX) as browser,
    ):
        listener.bind(path)
        listener.listen()
        web.bind(("127.0.0.1", 0))
        web.listen()
        web.settimeout(2)
        monkeypatch.setattr(consent, "PORT", web.getsockname()[1])
        worker = threading.Thread(target=consent.relay, args=(listener,), daemon=True)
        worker.start()
        browser.settimeout(2)
        browser.connect(path)
        browser.sendall(
            b"GET /?state=x&code=fake HTTP/1.1\r\nHost: 127.0.0.1:8765\r\nCookie: discard\r\n\r\n"
        )
        with web.accept()[0] as remote:
            received = remote.recv(2048)
            assert b"code=fake" in received and b"Cookie" not in received
            remote.sendall(b"HTTP/1.0 200 OK\r\n\r\n")
        assert b"200 OK" in browser.recv(100)
        worker.join(2)
        assert not worker.is_alive()
