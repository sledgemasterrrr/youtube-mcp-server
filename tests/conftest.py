import socket
from pathlib import Path

import pytest

from youtube_mcp.config import Profile


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject(*args, **kwargs):
        raise AssertionError("No external sockets permitted")

    monkeypatch.setattr(socket, "create_connection", reject)
    monkeypatch.setattr(socket, "getaddrinfo", reject)


@pytest.fixture
def profile(tmp_path: Path) -> Profile:
    folders = [tmp_path / k for k in ("state", "media", "secrets")]
    for path in folders:
        path.mkdir(mode=0o700)
    return Profile("UC" + "a" * 22, *folders, mode="schedule", analytics=True)
