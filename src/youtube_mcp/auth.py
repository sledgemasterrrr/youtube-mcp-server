"""Desktop-only consent. Runtime refresh uses a fixed Google endpoint and a per-profile lock."""

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from youtube_mcp.config import Profile, require, secret

OAUTH_ENDPOINT = "https://oauth2.googleapis.com/token"
PREFIX = "https://www.googleapis.com/auth/"


def scopes(p: Profile) -> list[str]:
    require(p.mode != "offline")
    names = {"youtube.readonly"}
    if p.mode == "stage":
        names.add("youtube.upload")
    if p.mode == "schedule":
        names.add("youtube.force-ssl")
        if not p.analytics:
            names.remove("youtube.readonly")
    if p.analytics:
        names.add("yt-analytics.readonly")
    return sorted(PREFIX + name for name in names)


def save(path: Path, record: dict[str, Any]) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(record, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        parent = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def desktop(p: Profile) -> dict[str, str]:
    config: dict[str, str] = json.loads(secret(p.secrets / "desktop.json"))["installed"]
    require(
        config["token_uri"] == OAUTH_ENDPOINT
        and config["auth_uri"]
        in {
            "https://accounts.google.com/o/oauth2/auth",
            "https://accounts.google.com/o/oauth2/v2/auth",
        }
    )
    require(config["client_id"] and config["client_secret"])
    return config


def load(p: Profile) -> dict[str, Any]:
    record: dict[str, Any] = json.loads(secret(p.state / "oauth.json"))
    require(
        record["channel"] == p.channel
        and record["client_id"] == desktop(p)["client_id"]
        and record["scopes"] == scopes(p)
        and record["refresh_token"],
        "Reprovision profile",
    )
    return record


def access(p: Profile, http: httpx.Client) -> tuple[str, float]:
    """Caller holds p.exclusive(). Never follow redirects or retry ambiguous requests."""
    record = load(p)
    if record.get("expires", 0) < time.time() + 300:
        response = http.post(
            OAUTH_ENDPOINT,
            data={
                "client_id": record["client_id"],
                "client_secret": desktop(p)["client_secret"],
                "refresh_token": record["refresh_token"],
                "grant_type": "refresh_token",
            },
        )
        require(response.status_code == 200, "Google refresh failed, check consent")
        result = response.json()
        if "scope" in result:
            require(sorted(result["scope"].split()) == scopes(p), "Unexpected scope grant")
        require(result["access_token"] and result["expires_in"] > 300)
        record.update(
            access_token=result["access_token"],
            expires=time.time() + result["expires_in"],
            refresh_token=result.get("refresh_token", record["refresh_token"]),
        )
        save(p.state / "oauth.json", record)
    return record["access_token"], record["expires"]


def provision(p: Profile, *, forwarded: bool = False) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore[import-untyped]

    from youtube_mcp.api import YouTube

    with p.exclusive(), httpx.Client(trust_env=False, timeout=30) as client:
        config = desktop(p)
        flow = InstalledAppFlow.from_client_config(
            {"installed": config}, scopes(p), autogenerate_code_verifier=True
        )
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=8765 if forwarded else 0,
            open_browser=not forwarded,
            prompt="consent",
            timeout_seconds=180,
            authorization_prompt_message="Open privately on this Mac: {url}" if forwarded else None,
        )
        require(credentials.refresh_token and credentials.token)
        if forwarded and p.mode == "schedule":
            # Isolated management consent needs affirmative server evidence.
            require(not p.analytics and sorted(credentials.granted_scopes or []) == scopes(p))
        else:
            require(sorted(credentials.granted_scopes or credentials.scopes or []) == scopes(p))
        api = YouTube(p, client)
        api.token, api.expiry = credentials.token, time.time() + 600
        api.verify()
        save(
            p.state / "oauth.json",
            {
                "channel": p.channel,
                "client_id": config["client_id"],
                "scopes": scopes(p),
                "refresh_token": credentials.refresh_token,
            },
        )
