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


@pytest.mark.parametrize(
    "failure", ["none", "wrong_channel", "extra_scope", "missing_scope", "wrong_client"]
)
def test_isolated_candidate(tmp_path, profile, monkeypatch, failure, capsys):
    from unittest.mock import MagicMock

    for key, value in (
        ("YT_MODE", "schedule"),
        ("YT_ANALYTICS", "0"),
        ("YT_MANAGEMENT_CONSENT", "force-ssl"),
    ):
        monkeypatch.setenv(key, value)
    mock = MagicMock()
    mock.socket.return_value.__enter__.return_value.accept.side_effect = OSError()
    monkeypatch.setattr(consent, "socket", mock)
    scopes = [auth.PREFIX + "youtube.force-ssl"]

    def local(flow, **kwargs):
        assert kwargs["host"] == "127.0.0.1" and kwargs["port"] == 8765
        assert flow.autogenerate_code_verifier and not kwargs["open_browser"]
        assert list(flow.oauth2session.scope) == scopes
        granted = (
            None
            if failure == "missing_scope"
            else scopes + (["other"] if failure == "extra_scope" else [])
        )
        return SimpleNamespace(
            token=object(),
            refresh_token="refresh-" + "fixture",
            granted_scopes=granted,
            scopes=scopes,
        )

    monkeypatch.setattr(InstalledAppFlow, "run_local_server", local)

    def read(self, endpoint, **kw):
        assert endpoint == "channels" and kw["mine"] == "true"
        return {"items": [{"id": "other" if failure == "wrong_channel" else profile.channel}]}

    monkeypatch.setattr(YouTube, "read", read)
    for path in (
        profile.state / "oauth.json",
        profile.secrets / "mcp.token",
        profile.state / "publisher.sqlite",
    ):
        path.write_bytes(b"unchanged")
    root = tmp_path / "isolated"
    root.mkdir(mode=0o700)
    callback = tmp_path / "callback"

    def attempt():
        raw = (
            RAW.replace(b"accounts.google.com", b"example.invalid")
            if failure == "wrong_client"
            else RAW
        )
        consent.candidate(root, profile.channel, raw, callback)

    if failure == "none":
        attempt()
        target = replace(
            profile,
            state=root / "state",
            secrets=root / "secrets",
            media=root / "media",
            analytics=False,
        )
        grant = target.state / "management-grant.json"
        assert json.loads(grant.read_text())["scopes"] == scopes
        assert grant.stat().st_mode & 0o777 == 0o600
        assert not (target.state / "oauth.json").exists()
        monkeypatch.setenv("YT_STATE", str(target.state))
        with pytest.raises(Refused, match="Management candidates"):
            type(target).load()
        assert not (target.secrets / "mcp.token").exists()
        with pytest.raises(FileNotFoundError):
            auth.load(target)
        with pytest.raises(Refused):
            attempt()
    else:
        with pytest.raises(Refused):
            attempt()
        assert not (root / "state/oauth.json").exists()
        assert not (root / "state/management-grant.json").exists()
        assert not (root / "secrets/desktop.json").exists()
    assert all(
        p.read_bytes() == b"unchanged"
        for d in (profile.state, profile.secrets)
        for p in d.iterdir()
    )
    assert "fixture" not in str(capsys.readouterr())


def test_management_guards(tmp_path, profile, monkeypatch):
    root = tmp_path / "isolated"
    root.mkdir(mode=0o700)
    callback = tmp_path / "callback"
    with pytest.raises(Refused):
        consent.onboard(replace(profile, analytics=False), RAW, callback)
    monkeypatch.delenv("YT_MANAGEMENT_CONSENT", raising=False)
    for key, val in [
        ("YT_MODE", "stage"),
        ("YT_MANAGEMENT_CONSENT", "force-ssl"),
        ("YT_ANALYTICS", "1"),
        ("YT_MODE", "schedule"),
    ]:
        monkeypatch.setenv(key, val)
        with pytest.raises(Refused):
            consent.candidate(root, profile.channel, RAW, callback)
    assert not list(root.iterdir())
    monkeypatch.setenv("YT_ANALYTICS", "0")
    alias = tmp_path / "alias"
    alias.symlink_to(root)
    (profile.state / "oauth.json").write_bytes(b"unchanged")
    for bad in (alias, profile.state):
        with pytest.raises(Refused):
            consent.candidate(bad, profile.channel, RAW, callback)
    assert not list(root.iterdir())
