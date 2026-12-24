"""Trusted per-process configuration. No request selects a profile or filesystem root."""

import fcntl
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

CHANNEL = r"UC[A-Za-z0-9_-]{22}"
VIDEO = r"[A-Za-z0-9_-]{11}"


class Refused(Exception):
    """Only constant, operator-safe messages may cross the MCP boundary."""


def require(condition: object, reason: str = "Operation refused") -> None:
    if not condition:
        raise Refused(reason)


def secret(path: Path) -> str:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)
        require(0 < info.st_size <= 32768)
        return stream.read(32769).decode().strip()


@dataclass(frozen=True)
class Profile:
    channel: str
    state: Path
    media: Path
    secrets: Path
    mode: str = "offline"
    analytics: bool = False
    units: int = 3000
    uploads: int = 30
    searches: int = 30
    fresh_channel: str = ""

    def __post_init__(self) -> None:
        require(re.fullmatch(CHANNEL, self.channel), "Invalid channel configuration")
        require(self.mode in {"offline", "read", "stage", "schedule"})
        require(0 < self.units and 0 < self.uploads and 0 < self.searches)
        roots = (self.state, self.secrets, self.media)
        for root in roots:
            require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir())
            require(roots.count(root) == 1 and not any(p in root.parents for p in roots))
        for folder in (self.state, self.secrets):
            info = folder.stat()
            require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)

    @classmethod
    def load(cls) -> "Profile":
        env = os.environ
        require(env.get("YT_ANALYTICS", "0") in {"0", "1"})
        return cls(
            env["YT_CHANNEL_ID"],
            Path(env.get("YT_STATE", "/state")),
            Path(env.get("YT_MEDIA", "/media")),
            Path(env.get("YT_SECRETS", "/secrets")),
            env.get("YT_MODE", "offline"),
            env.get("YT_ANALYTICS") == "1",
            int(env.get("YT_UNITS", 3000)),
            int(env.get("YT_UPLOADS", 30)),
            int(env.get("YT_SEARCHES", 30)),
            env.get("YT_FRESH_CHANNEL", ""),
        )

    def hold(self) -> str | None:
        path = self.state / "maintenance.hold"
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        marker = secret(path)
        require(re.fullmatch(self.channel + r":[0-9a-f]{32}", marker), "Invalid maintenance hold")
        return marker

    def require_active(self) -> None:
        require(self.hold() is None, "Profile held for maintenance")

    @contextmanager
    def exclusive(self, *, identity_only: bool = False) -> Iterator[None]:
        with self._lock():
            if not identity_only:
                self.require_active()
            else:
                self.hold()  # Reject corrupt or foreign markers even for qualification.
            yield

    @contextmanager
    def _lock(self) -> Iterator[None]:
        """Serialize provisioning, refresh, approval and writes, including across processes."""
        path = self.state / "publisher.lock"
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags, 0o600), "a") as lock:
            info = os.fstat(lock.fileno())
            require(
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
            )
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refused("Profile busy, check job status before retrying") from None
            require(os.path.samestat(info, path.lstat()))
            yield

    def bearer(self) -> bytes:
        value = secret(self.secrets / "mcp.token")
        require(re.fullmatch(r"[0-9a-f]{64}", value), "Invalid bearer configuration")
        return b"Bearer " + value.encode()

    @property
    def fresh_enabled(self) -> bool:
        return self.mode == "stage" and self.channel == self.fresh_channel
