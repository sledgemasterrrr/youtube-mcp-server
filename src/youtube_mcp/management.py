"""Unregistered management admission. Real transport and mutations remain closed."""

import re
from dataclasses import dataclass

import httpx

from youtube_mcp.api import DATA, Json
from youtube_mcp.auth import PREFIX, scopes
from youtube_mcp.config import CHANNEL, VIDEO, Profile, require
from youtube_mcp.tools.queue_review import preserved


@dataclass(frozen=True)
class PrivateFixture:
    channel: str
    video: str
    etag: str
    preserved_digest: str


def candidate_only(profile: Profile, channel: str) -> None:
    require(re.fullmatch(CHANNEL, channel) and profile.channel == channel)
    require(profile.mode == "schedule" and not profile.analytics and not profile.fresh_channel)
    require(scopes(profile) == [PREFIX + "youtube.force-ssl"])


def preflight(
    profile: Profile, pin: PrivateFixture, transport: httpx.BaseTransport, *, enabled: bool = False
) -> str:
    _owned_fixture(profile, pin, transport, enabled=enabled)
    return "blocked_missing_independent_owner_proof"


def _owned_fixture(
    profile: Profile, pin: PrivateFixture, transport: httpx.BaseTransport, *, enabled: bool
) -> Json:
    """Exercise fixed reads only. Never load grant bytes or accept a decision as proof."""
    require(enabled is True and type(transport) is httpx.MockTransport)
    candidate_only(profile, pin.channel)
    require(
        re.fullmatch(VIDEO, pin.video) and re.fullmatch(r'"[a-zA-Z0-9_./+=-]{1,256}"', pin.etag)
    )
    root = profile.state.parent
    require(
        (profile.state, profile.media, profile.secrets)
        == (root / "state", root / "media", root / "secrets")
    )
    require(
        {p.name for p in profile.state.iterdir()}
        == {"publisher.sqlite", "publisher.lock", "management-grant.json"}
    )
    require({p.name for p in profile.secrets.iterdir()} == {"desktop.json"})
    for path in (profile.state / "management-grant.json", profile.secrets / "desktop.json"):
        stat = path.lstat()
        require(
            not path.is_symlink()
            and path.is_file()
            and stat.st_nlink == 1
            and stat.st_mode & 0o777 == 0o600
            and stat.st_uid == root.stat().st_uid
        )
    with httpx.Client(
        transport=transport, trust_env=False, follow_redirects=False, timeout=5
    ) as client:
        identity = client.get(
            DATA + "channels", params={"part": "id", "mine": "true", "maxResults": "2"}
        )
        require(identity.status_code == 200)
        result = identity.json()
        require(
            not result.get("nextPageToken")
            and isinstance(result["items"], list)
            and len(result["items"]) == 1
            and result["items"][0]["id"] == pin.channel
        )
        response = client.get(DATA + "videos", params={"part": "snippet,status", "id": pin.video})
        require(response.status_code == 200)
        result = response.json()
        require(
            not result.get("nextPageToken")
            and isinstance(result["items"], list)
            and len(result["items"]) == 1
        )
        row: Json = result["items"][0]
        require(
            row["etag"] == pin.etag
            and preserved(row, pin.channel, pin.video) == pin.preserved_digest
        )
        require(row["status"]["privacyStatus"] == "private" and "publishAt" not in row["status"])
    return row
