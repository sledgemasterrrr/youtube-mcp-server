"""Small authenticated REST surface. Profile lock held throughout each operation."""

import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from youtube_mcp.auth import access
from youtube_mcp.config import VIDEO, Profile, Refused, require
from youtube_mcp.media import Media
from youtube_mcp.utils.quota import quota

DATA = "https://youtube.googleapis.com/youtube/v3/"
UPLOAD = "https://youtube.googleapis.com/upload/youtube/v3/"
REPORTS = "https://youtubeanalytics.googleapis.com/v2/reports"
Json = dict[str, Any]


class ReadFailure(Refused):
    def __init__(self, status: int):
        super().__init__("Google read failed")
        self.status = status


class YouTube:
    def __init__(self, profile: Profile, http: httpx.Client):
        self.profile = profile
        self.http = http
        self.token = ""
        self.expiry: float = 0

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = "Bearer " + self.token
        return self.http.request(method, url, headers=headers, follow_redirects=False, **kwargs)

    def read(self, endpoint: str, **params: str) -> Json:
        if endpoint == "reports":
            require(self.profile.analytics)
            url = REPORTS
        else:
            require(endpoint in {"channels", "videos", "search", "playlistItems"})
            quota(self.profile, endpoint + ".list")
            url = DATA + endpoint
        response = self.request("GET", url, params=params)
        if response.status_code != 200:
            raise ReadFailure(response.status_code)
        data: Json = response.json()
        require(isinstance(data, dict))
        return data

    def verify(self) -> None:
        if self.expiry < time.time() + 300:
            self.token, self.expiry = access(self.profile, self.http)
        result = self.read("channels", part="id", mine="true", maxResults="2")
        items = result["items"]
        require(
            len(items) == 1
            and items[0]["id"] == self.profile.channel
            and not result.get("nextPageToken"),
            "Channel identity mismatch",
        )

    def owned(self, video_id: str, *, processing_details: bool = False) -> Json:
        require(re.fullmatch(VIDEO, video_id))
        self.verify()
        part = "snippet,status,processingDetails" if processing_details else "snippet,status"
        items = self.read("videos", part=part, id=video_id)["items"]
        require(
            len(items) == 1
            and items[0]["id"] == video_id
            and items[0]["snippet"]["channelId"] == self.profile.channel,
            "Video ownership mismatch",
        )
        resource: Json = items[0]
        return resource

    def upload(
        self,
        video: Media,
        metadata: Json,
        *,
        notify_subscribers: bool = False,
        guard: Callable[[], None] | None = None,
        chunk_guard: Callable[[], None] | None = None,
    ) -> Json:
        if guard:
            guard()
        start = self.request(
            "POST",
            UPLOAD + "videos",
            params={
                "part": "snippet,status",
                "uploadType": "resumable",
                "notifySubscribers": "true" if notify_subscribers is True else "false",
            },
            headers={
                "X-Upload-Content-Type": video.mime,
                "X-Upload-Content-Length": str(video.size),
            },
            json=metadata,
        )
        require(start.status_code in (200, 201))
        location = start.headers["location"]
        require(
            re.fullmatch(
                r"https://(?:www|youtube)\.googleapis\.com/upload/youtube/v3/videos\?[^#\s]+",
                location,
            )
        )
        offset = 0
        for block in video.blocks():
            if self.expiry < time.time() + 300:
                self.verify()
            if chunk_guard:
                chunk_guard()
            elif guard:
                guard()
            end = offset + len(block)
            response = self.request(
                "PUT",
                location,
                content=block,
                headers={
                    "Content-Range": f"bytes {offset}-{end - 1}/{video.size}",
                    "Content-Type": video.mime,
                },
            )
            if end < video.size:
                require(
                    response.status_code == 308
                    and response.headers.get("range") == f"bytes=0-{end - 1}"
                )
            else:
                require(response.status_code in (200, 201))
                resource: Json = response.json()
                video_id: str = resource["id"]
                require(re.fullmatch(VIDEO, video_id))
                return resource
            offset = end
        raise ValueError

    def thumbnail(self, video_id: str, image: Media) -> None:
        quota(self.profile, "thumbnails.set")
        response = self.request(
            "POST",
            UPLOAD + "thumbnails/set",
            params={"videoId": video_id, "uploadType": "media"},
            headers={"Content-Type": image.mime},
            content=next(image.blocks()),
        )
        require(response.status_code == 200 and response.json().get("items"))

    def schedule(self, video_id: str, etag: str, status: Json) -> None:
        response = self.request(
            "PUT",
            DATA + "videos",
            params={"part": "status"},
            headers={"If-Match": etag},
            json={"id": video_id, "status": status},
        )
        require(response.status_code == 200 and response.json()["id"] == video_id)
